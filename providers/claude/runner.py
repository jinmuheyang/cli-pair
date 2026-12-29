"""Top-level `start` / `resume` / `fork` run orchestration for Claude Code CLI."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from pair_core.common import (
    _format_command_for_display,
    _write_json_atomic,
    build_child_env,
    check_recursion_guard,
    load_prompt,
    resolve_images,
    resolve_provider_runs_root,
    resolve_provider_worktrees_root,
    tail_text,
    truncate_utf8_bytes,
)
from pair_core.contract import ExitCode, normalize_meta_fields, status_to_exit_code
from pair_core.git_ops import (
    GitNetDeltaTracker,
    create_managed_worktree,
    format_net_delta_summary,
    git_repo_root,
    git_rev_parse_head,
    remove_managed_worktree,
    should_print_net_delta_summary,
    summarize_git_diff,
)
from pair_core.progress import LiveProgressEmitter, resolve_progress_mode
from pair_core.receipts import (
    ground_review_findings,
    parse_json_payload,
    resolve_output_schema,
    validate_json_schema,
)

from .config import (
    PROVIDER,
    build_effective_settings,
    find_claude_bin,
    preflight_network_check,
)
from .events import format_event_line
from .print_backend import build_command, run_print_backend
from .stream_backend import run_stream_backend


def _validate_run_args(args: argparse.Namespace, cwd: Path) -> None:
    if args.action == "resume" and args.worktree:
        raise ValueError(
            "--worktree cannot be used with `resume`. "
            "To continue inside an existing worktree, omit --worktree and pass --cwd <existing_worktree_path>."
        )
    if args.timeout is not None and args.timeout < 0:
        raise ValueError("--timeout must be >= 0.")
    idle_timeout = float(getattr(args, "idle_timeout", 0.0) or 0.0)
    if idle_timeout < 0:
        raise ValueError("--idle-timeout must be >= 0.")
    max_budget = getattr(args, "max_budget_usd", None)
    if max_budget is not None and float(max_budget) <= 0:
        raise ValueError("--max-budget-usd must be > 0.")
    if args.worktree:
        repo_root = git_repo_root(cwd)
        if repo_root is None:
            raise ValueError(f"--worktree requires --cwd to be inside a Git repository: {cwd}")
        if not git_rev_parse_head(repo_root):
            raise ValueError(
                f"--worktree requires at least one commit (HEAD) in Git repository: {repo_root}"
            )


def _is_clean_git_summary(summary: dict[str, Any] | None) -> bool:
    """Return True only when Git summary positively proves the worktree is clean and unmoved."""
    return bool(
        isinstance(summary, dict)
        and summary.get("is_git_repo")
        and not summary.get("has_changes")
        and not summary.get("head_changed")
    )


def run_execution(
    args: argparse.Namespace,
    *,
    entrypoint: Path | None = None,
    prefix_args: tuple[str, ...] = (),
) -> int:
    """Orchestrate a `start`, `resume`, or `fork` Claude Code CLI delegation run."""
    allow_nested = bool(getattr(args, "allow_nested", False))
    new_stack = check_recursion_guard(PROVIDER, allow_nested=allow_nested)
    child_env = build_child_env(new_stack)
    guard_env: dict[str, str] = {"PAIR_CALL_STACK": child_env["PAIR_CALL_STACK"]}
    raw_max_depth = os.environ.get("PAIR_MAX_DEPTH", "").strip()
    if raw_max_depth:
        guard_env["PAIR_MAX_DEPTH"] = raw_max_depth
    if child_env.get("PAIR_ORIGIN_HOST"):
        guard_env["PAIR_ORIGIN_HOST"] = child_env["PAIR_ORIGIN_HOST"]

    claude_bin = find_claude_bin(args.claude_bin)
    cwd = Path(args.cwd).expanduser().resolve()
    if not cwd.is_dir():
        raise FileNotFoundError(f"Target working directory does not exist: {cwd}")

    _validate_run_args(args, cwd)

    schema_path, schema_obj = resolve_output_schema(args.receipt, args.output_schema)
    images = resolve_images(getattr(args, "image", None))
    extra_dirs = (
        [Path(d).expanduser().resolve() for d in (getattr(args, "add_dir", None) or [])]
        if args.action == "start"
        else []
    )
    trust = bool(getattr(args, "trust", False))
    allow_desktop = bool(getattr(args, "allow_desktop", False))
    no_sandbox = bool(getattr(args, "no_sandbox", False))
    no_native_json_schema = bool(getattr(args, "no_native_json_schema", False))
    user_settings_arg = getattr(args, "settings", None)
    idle_timeout = float(getattr(args, "idle_timeout", 0.0) or 0.0)
    progress_mode = resolve_progress_mode(getattr(args, "progress", None))
    runs_root = resolve_provider_runs_root(PROVIDER, getattr(args, "runs_root", None))
    worktrees_root = resolve_provider_worktrees_root(PROVIDER, getattr(args, "worktrees_root", None))

    prompt_text = load_prompt(
        args.prompt,
        args.prompt_file,
        allow_empty_dry_run=args.dry_run,
    ).strip()
    if not prompt_text and not args.dry_run:
        raise ValueError("Prompt text is empty.")

    model_label = args.model or "default (~/.claude/settings.json)"
    effort_label = args.effort or "default"
    err_prog = entrypoint.name if entrypoint is not None else "claude_run.py"

    if args.dry_run:
        planned_cwd = cwd
        planned_wt: str | None = None
        if args.worktree:
            repo_root = git_repo_root(cwd)
            repo_name = repo_root.name if repo_root else cwd.name
            planned_wt = str(worktrees_root / "<timestamp>-<job_id>" / repo_name)
            planned_cwd = Path(planned_wt)

        dry_settings = build_effective_settings(
            args.mode,
            planned_cwd,
            extra_dirs=extra_dirs,
            user_settings=user_settings_arg,
            disable_sandbox=no_sandbox,
            guard_env=guard_env,
        )
        dry_settings_arg = (
            json.dumps(dry_settings, ensure_ascii=False, separators=(",", ":"))
            if dry_settings is not None
            else None
        )
        cmd = build_command(
            args,
            claude_bin,
            planned_cwd,
            schema_obj=schema_obj,
            images=images,
            effective_settings_arg=dry_settings_arg,
        )
        print("=== CLAUDE DRY RUN ===")
        print(f"claude_bin: {claude_bin}")
        print(f"action: {args.action}")
        print(f"backend: {args.backend}")
        print(f"cwd: {cwd}")
        if args.action == "fork":
            print(f"source_session_id: {args.session_id}")
        elif args.action == "resume":
            print(f"session_id: {args.session_id}")
        print(f"mode: {args.mode}")
        print(f"model: {model_label}")
        print(f"effort: {effort_label}")
        if getattr(args, "fallback_model", None):
            print(f"fallback_model: {args.fallback_model}")
        if getattr(args, "max_budget_usd", None) is not None:
            print(f"max_budget_usd: ${float(args.max_budget_usd):g}")
        print(f"trust: {'enabled (user,project,local)' if trust else 'isolated (user only)'}")
        print(
            "desktop_isolation: "
            f"{'disabled (--allow-desktop)' if allow_desktop else 'enabled (--no-chrome --strict-mcp-config)'}"
        )
        if no_sandbox:
            print("os_sandbox: disabled (--no-sandbox)")
        elif sys.platform == "win32" and args.mode in ("workspace-write", "read-only"):
            print("os_sandbox: unavailable (win32; POSIX-only; permission-mode/tool restrictions active)")
        elif dry_settings and isinstance(dry_settings.get("sandbox"), dict) and dry_settings["sandbox"].get("enabled"):
            print("os_sandbox: enabled (wrapper settings)")
        else:
            print("os_sandbox: not forced")
        if images:
            print(f"images: {', '.join(str(p) for p in images)}")
        if args.worktree:
            print(f"worktree: enabled (wrapper-managed: {planned_wt})")
        if idle_timeout > 0:
            print(f"idle_timeout: {idle_timeout:g}s")
        if schema_path is not None:
            schema_mode = (
                "report-text-only (--no-native-json-schema)"
                if no_native_json_schema
                else "native --json-schema"
            )
            print(f"output_schema: {schema_path} ({schema_mode})")
        print(f"preflight: {'disabled' if args.no_preflight else 'enabled'}")
        print(f"progress: {progress_mode}")
        print(f"watch_terminal: {'enabled (auto-detect terminal)' if args.watch_terminal else 'disabled'}")
        print(f"command: {_format_command_for_display(cmd)}")
        return int(ExitCode.OK)

    # Validate `--settings` early before preflight or creating any directories/worktrees
    build_effective_settings(
        args.mode,
        cwd,
        extra_dirs=extra_dirs,
        user_settings=user_settings_arg,
        disable_sandbox=no_sandbox,
        guard_env=guard_env,
    )

    if not args.no_preflight:
        ok, detail = preflight_network_check(settings_arg=user_settings_arg)
        if not ok:
            print(
                f"{err_prog} preflight failed: {detail}. "
                "Aborting before launching claude to prevent orphan sessions or duplicate prompts. "
                "Use --no-preflight to bypass.",
                file=sys.stderr,
            )
            return int(ExitCode.NETWORK_ERROR)

    ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    job_id = uuid.uuid4().hex[:8]
    run_dir = (
        Path(args.run_dir).expanduser().resolve()
        if args.run_dir
        else (runs_root / f"{ts}-{job_id}")
    )
    run_dir.mkdir(parents=True, exist_ok=True)

    prompt_path = run_dir / "prompt.md"
    events_path = run_dir / "events.jsonl"
    stderr_path = run_dir / "stderr.log"
    report_path = run_dir / "report.md"
    receipt_path = run_dir / "receipt.json"
    meta_path = run_dir / "meta.json"
    live_path = run_dir / "live.json"

    prompt_path.write_text(prompt_text + "\n", encoding="utf-8")

    worktree_path: str | None = None
    worktree_repo_root: str | None = None
    worktree_head: str | None = None
    worktree_managed = False
    worktree_cleaned = False
    pre_head: str | None = None
    effective_cwd = cwd

    if args.worktree:
        wt_info = create_managed_worktree(cwd, worktrees_root, run_dir.name)
        worktree_path = wt_info["worktree_path"]
        worktree_repo_root = wt_info["repo_root"]
        worktree_head = wt_info["worktree_head"]
        pre_head = wt_info["base_head"]
        effective_cwd = Path(wt_info["effective_cwd"])
        worktree_managed = True
    else:
        pre_head = git_rev_parse_head(cwd)

    start_time = time.monotonic()
    display_cmd = ""
    effective_settings: dict[str, Any] | None = None
    effective_settings_path: Path | None = None
    net_delta_tracker: GitNetDeltaTracker | None = None
    try:
        effective_settings = build_effective_settings(
            args.mode,
            effective_cwd,
            extra_dirs=extra_dirs,
            user_settings=user_settings_arg,
            disable_sandbox=no_sandbox,
            guard_env=guard_env,
        )
        effective_settings_arg: str | None = None
        if effective_settings is not None:
            effective_settings_path = run_dir / "effective_settings.json"
            _write_json_atomic(effective_settings_path, effective_settings)
            effective_settings_arg = str(effective_settings_path)

        live_extra: dict[str, Any] = {
            "worktree": bool(args.worktree),
            "worktree_managed": worktree_managed,
            "worktree_path": worktree_path,
            "worktree_repo_root": worktree_repo_root,
            "base_head": pre_head,
        }

        if args.mode != "read-only" or args.worktree:
            net_delta_tracker = GitNetDeltaTracker(
                Path(worktree_path) if worktree_path else effective_cwd,
                run_dir=run_dir,
                pre_head=pre_head,
            )
            net_delta_tracker.capture_pre()

        cmd = build_command(
            args,
            claude_bin,
            effective_cwd,
            schema_obj=schema_obj,
            images=images,
            effective_settings_arg=effective_settings_arg,
        )
        display_cmd = _format_command_for_display(cmd)

        progress = LiveProgressEmitter(
            provider=PROVIDER,
            action=args.action,
            mode=args.mode,
            backend=args.backend,
            cwd=cwd,
            run_dir=run_dir,
            events_path=events_path,
            format_event_line=format_event_line,
            entrypoint=entrypoint,
            prefix_args=prefix_args,
            worktree_path=worktree_path,
            progress_mode=progress_mode,
        )
        progress.start()
        try:
            if args.backend == "stream":
                state = run_stream_backend(
                    args=args,
                    cmd=cmd,
                    cwd=effective_cwd,
                    prompt_text=prompt_text,
                    run_dir=run_dir,
                    job_id=job_id,
                    events_path=events_path,
                    stderr_path=stderr_path,
                    report_path=report_path,
                    live_path=live_path,
                    images=images,
                    child_env=child_env,
                    live_extra=live_extra,
                    entrypoint=entrypoint,
                    prefix_args=prefix_args,
                )
            else:
                state = run_print_backend(
                    args=args,
                    cmd=cmd,
                    cwd=effective_cwd,
                    prompt_text=prompt_text,
                    run_dir=run_dir,
                    events_path=events_path,
                    stderr_path=stderr_path,
                    report_path=report_path,
                    live_path=live_path,
                    images=images,
                    child_env=child_env,
                    live_extra=live_extra,
                    entrypoint=entrypoint,
                    prefix_args=prefix_args,
                )
        except BaseException:
            progress.stop(status="error", exit_code=1)
            raise
    except Exception as exc:
        elapsed = round(time.monotonic() - start_time, 2)
        setup_net_delta: dict[str, Any] | None = None
        try:
            if net_delta_tracker is not None:
                setup_net_delta = net_delta_tracker.finalize()
        finally:
            if net_delta_tracker is not None:
                net_delta_tracker.cleanup()
        setup_diff: dict[str, Any] | None = None
        if worktree_managed and worktree_repo_root and worktree_path:
            setup_diff = summarize_git_diff(Path(worktree_path), pre_head=pre_head)
            if _is_clean_git_summary(setup_diff):
                worktree_cleaned = remove_managed_worktree(worktree_repo_root, worktree_path)
        _write_json_atomic(
            meta_path,
            normalize_meta_fields(
                {
                    "provider": PROVIDER,
                    "action": args.action,
                    "backend": args.backend,
                    "status": "setup_error",
                    "exit_code": int(ExitCode.USAGE_OR_GUARD),
                    "error": str(exc),
                    "claude_bin": claude_bin,
                    "mode": args.mode,
                    "cwd": str(cwd),
                    "effective_cwd": str(effective_cwd),
                    "worktree": bool(args.worktree),
                    "worktree_managed": worktree_managed,
                    "worktree_cleaned": worktree_cleaned,
                    "worktree_repo_root": worktree_repo_root,
                    "worktree_path": worktree_path,
                    "worktree_head": worktree_head,
                    "base_head": pre_head,
                    "diff_summary": setup_diff,
                    "net_delta": setup_net_delta,
                    "command": display_cmd,
                    "elapsed_seconds": elapsed,
                    "run_dir": str(run_dir),
                    "prompt_path": str(prompt_path),
                    "report_path": str(report_path),
                    "events_path": str(events_path),
                    "stderr_path": str(stderr_path),
                },
                provider=PROVIDER,
            ),
        )
        raise
    except BaseException:
        if net_delta_tracker is not None:
            net_delta_tracker.cleanup()
        raise

    net_delta: dict[str, Any] | None = None
    try:
        elapsed = round(time.monotonic() - start_time, 2)
        status = str(state["status"])
        exit_code = status_to_exit_code(status)
        progress.stop(status=status, exit_code=exit_code)
        report_text = state["report_text"]
        err_tail = tail_text(stderr_path)

        if net_delta_tracker is not None:
            net_delta = net_delta_tracker.finalize()
    finally:
        if net_delta_tracker is not None:
            net_delta_tracker.cleanup()

    diff_summary: dict[str, Any] | None = None
    if args.mode != "read-only" or args.worktree:
        diff_target = Path(worktree_path) if worktree_path else effective_cwd
        diff_summary = summarize_git_diff(diff_target, pre_head=pre_head)

    # Auto-clean an unused, positively clean managed worktree on immediate startup network failure
    if (
        worktree_managed
        and worktree_repo_root
        and worktree_path
        and status == "network_error"
        and _is_clean_git_summary(diff_summary)
    ):
        worktree_cleaned = remove_managed_worktree(worktree_repo_root, worktree_path)

    receipt_valid: bool | None = None
    receipt_errors: list[str] = []
    saved_receipt_path: str | None = None
    grounding: dict[str, Any] | None = None
    if schema_path is not None and schema_obj is not None:
        parsed = state.get("structured_output")
        if parsed is None:
            parsed, _ = parse_json_payload(report_text)
        if parsed is None:
            receipt_valid = False
            receipt_errors = ["Could not parse JSON from structured_output or final report."]
        else:
            receipt_errors = validate_json_schema(parsed, schema_obj)
            if not receipt_errors:
                receipt_path.write_text(
                    json.dumps(parsed, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                receipt_valid = True
                saved_receipt_path = str(receipt_path)
                if isinstance(parsed, dict) and isinstance(parsed.get("findings"), list):
                    raw_grounding = ground_review_findings(parsed, effective_cwd)
                    g_warnings = list(raw_grounding.get("warnings") or [])
                    grounding = {
                        "checked_findings": int(raw_grounding.get("checked_findings", 0)),
                        "deleted_in_tree": int(raw_grounding.get("deleted_in_tree", 0)),
                        "passed": len(g_warnings) == 0,
                        "warnings": g_warnings,
                    }
            else:
                receipt_valid = False

    init_meta = state.get("init_meta") if isinstance(state.get("init_meta"), dict) else {}
    effective_model = init_meta.get("model")
    effective_permission_mode = init_meta.get("permissionMode")
    claude_code_version = init_meta.get("claude_code_version")
    sandbox_enabled = init_meta.get("sandbox_enabled")
    mcp_servers = init_meta.get("mcp_servers")
    tools_count = init_meta.get("tools_count")
    raw_denials = state.get("permission_denials")
    permission_denials: list[Any] = list(raw_denials) if isinstance(raw_denials, list) else []
    session_id = state.get("session_id")

    sandbox_requested = bool(
        effective_settings
        and isinstance(effective_settings.get("sandbox"), dict)
        and effective_settings["sandbox"].get("enabled")
    )
    sandbox_degraded = bool(
        args.mode in ("workspace-write", "read-only")
        and not no_sandbox
        and (sys.platform == "win32" or (sandbox_requested and sandbox_enabled is False))
    )

    meta: dict[str, Any] = normalize_meta_fields(
        {
            "provider": PROVIDER,
            "action": args.action,
            "backend": args.backend,
            "status": status,
            "exit_code": exit_code,
            "timed_out": state["timed_out"],
            "idle_timed_out": state.get("idle_timed_out", False),
            "idle_timeout_seconds": idle_timeout if idle_timeout > 0 else None,
            "interrupted": state["interrupted"],
            "network_aborted": state["network_aborted"],
            "claude_bin": claude_bin,
            "claude_code_version": claude_code_version,
            "mode": args.mode,
            "model": args.model,
            "effective_model": effective_model,
            "effort": args.effort,
            "fallback_model": getattr(args, "fallback_model", None),
            "max_budget_usd": getattr(args, "max_budget_usd", None),
            "effective_permission_mode": effective_permission_mode,
            "sandbox_enabled": sandbox_enabled,
            "sandbox_degraded": sandbox_degraded,
            "no_sandbox": no_sandbox,
            "trust": trust,
            "allow_desktop": allow_desktop,
            "allow_nested": allow_nested,
            "ephemeral": bool(getattr(args, "ephemeral", False)),
            "ephemeral_cleanup_ok": None,
            "no_native_json_schema": no_native_json_schema,
            "mcp_config": list(getattr(args, "mcp_config", None) or []),
            "mcp_servers": mcp_servers,
            "tools_count": tools_count,
            "allowed_tools": list(getattr(args, "allowed_tools", None) or []),
            "disallowed_tools": list(getattr(args, "disallowed_tools", None) or []),
            "effective_settings_path": str(effective_settings_path) if effective_settings_path else None,
            "images": [str(p) for p in images],
            "cwd": str(cwd),
            "effective_cwd": str(effective_cwd),
            "worktree": bool(args.worktree),
            "worktree_managed": worktree_managed,
            "worktree_cleaned": worktree_cleaned,
            "worktree_repo_root": worktree_repo_root,
            "worktree_path": worktree_path,
            "worktree_head": worktree_head,
            "base_head": pre_head,
            "source_session_id": state.get("source_session_id"),
            "session_id": session_id,
            "thread_id": session_id,
            "steers_sent": state.get("steers_sent", 0),
            "num_turns": state.get("num_turns"),
            "total_cost_usd": state.get("total_cost_usd"),
            "permission_denials": permission_denials,
            "watch_script": str(state["watch_script"]) if state.get("watch_script") else None,
            "elapsed_seconds": elapsed,
            "events_count": state["events_count"],
            "usage": state["usage"],
            "output_schema": str(schema_path) if schema_path else None,
            "receipt_valid": receipt_valid,
            "receipt_errors": receipt_errors,
            "receipt_path": saved_receipt_path,
            "grounding": grounding,
            "diff_summary": diff_summary,
            "net_delta": net_delta,
            "command": display_cmd,
            "run_dir": str(run_dir),
            "prompt_path": str(prompt_path),
            "report_path": str(report_path),
            "events_path": str(events_path),
            "stderr_path": str(stderr_path),
            "report_bytes": len(report_text.encode("utf-8")),
        },
        provider=PROVIDER,
    )
    _write_json_atomic(meta_path, meta)

    print("=== CLAUDE RUN COMPLETE ===")
    print(f"status: {status} (exit_code={exit_code})")
    if state.get("idle_timed_out"):
        print(
            f"hint: No events or stderr output received for {idle_timeout:g}s (idle timeout). "
            "Session and logs are preserved; inspect stderr/events or resume if needed."
        )
    print(f"action: {args.action}")
    print(f"backend: {args.backend}")
    print(f"claude_bin: {claude_bin}")
    if claude_code_version:
        print(f"claude_code_version: {claude_code_version}")
    print(f"mode: {args.mode}")
    effective_model_suffix = f" [effective={effective_model}]" if effective_model else ""
    print(f"model: {model_label}{effective_model_suffix} (effort={effort_label})")
    if effective_permission_mode:
        print(f"effective_permission_mode: {effective_permission_mode}")
    if isinstance(sandbox_enabled, bool):
        print(f"sandbox_enabled: {sandbox_enabled}")
    if sandbox_degraded:
        print("sandbox_degraded: True")
    if trust:
        print("trust: enabled")
    if allow_desktop:
        print("desktop_isolation: disabled (--allow-desktop)")
    if images:
        print(f"images: {', '.join(str(p) for p in images)}")
    print(f"cwd: {cwd}")
    if worktree_path:
        wt_suffix = " (cleaned: startup failure with no changes)" if worktree_cleaned else ""
        print(f"worktree_path: {worktree_path}{wt_suffix}")
    if pre_head:
        print(f"base_head: {pre_head}")
    if state.get("source_session_id"):
        print(f"source_session_id: {state['source_session_id']}")
    print(f"session_id: {session_id or 'unknown'}")
    if state.get("steers_sent"):
        print(f"steers_sent: {state['steers_sent']}")
    if state.get("num_turns") is not None:
        print(f"num_turns: {state['num_turns']}")
    print(f"elapsed_seconds: {elapsed}")
    print(f"events_count: {state['events_count']}")
    if state.get("total_cost_usd") is not None:
        print(f"total_cost_usd: ${float(state['total_cost_usd']):.6f}")
    if state["usage"]:
        print(f"usage: {json.dumps(state['usage'], ensure_ascii=False)}")
    if permission_denials:
        print(f"permission_denials: {len(permission_denials)}")
        denied_names = [
            str(d.get("tool_name") or d.get("tool") or d.get("name"))
            for d in permission_denials
            if isinstance(d, dict) and (d.get("tool_name") or d.get("tool") or d.get("name"))
        ]
        if denied_names:
            unique_names = list(dict.fromkeys(denied_names))
            print(f"permission_denial_tools: {', '.join(unique_names[:10])}")
    if schema_path is not None:
        print(f"output_schema: {schema_path} (receipt_valid={receipt_valid})")
    if receipt_errors:
        preview_errs = "; ".join(receipt_errors[:5])
        suffix = f" (+{len(receipt_errors) - 5} more)" if len(receipt_errors) > 5 else ""
        print(f"receipt_errors: {preview_errs}{suffix}")
    if saved_receipt_path:
        print(f"receipt_path: {saved_receipt_path}")
    if grounding is not None:
        g_warns = grounding["warnings"]
        if g_warns:
            preview_g = "; ".join(g_warns[:5])
            suffix = f" (+{len(g_warns) - 5} more)" if len(g_warns) > 5 else ""
            print(f"grounding_warnings ({len(g_warns)}): {preview_g}{suffix}")
        else:
            del_note = f", {grounding['deleted_in_tree']} deleted-at-HEAD" if grounding["deleted_in_tree"] else ""
            print(f"grounding_check: passed ({grounding['checked_findings']} finding(s){del_note})")
    if getattr(args, "watch_terminal", False) and not state.get("watch_script"):
        print("watch_terminal: unavailable on this environment (use `watch --run-dir` manually)")
    print(f"command: {display_cmd}")
    print(f"run_dir: {run_dir}")
    print(f"prompt_path: {prompt_path}")
    print(f"report_path: {report_path}")
    print(f"events_path: {events_path}")
    print(f"stderr_path: {stderr_path}")
    if isinstance(net_delta, dict) and net_delta.get("patch_path"):
        print(f"net_delta_patch: {net_delta['patch_path']}")

    if should_print_net_delta_summary(net_delta, diff_summary, worktree=bool(args.worktree)):
        formatted_diff = format_net_delta_summary(net_delta, diff_summary)
        if formatted_diff:
            print("")
            print(formatted_diff)

    print("")
    print("=== CLAUDE REPORT ===")
    if report_text:
        report_bytes = len(report_text.encode("utf-8"))
        if args.max_inline_bytes > 0 and report_bytes > args.max_inline_bytes:
            preview = truncate_utf8_bytes(report_text, args.max_inline_bytes)
            print(preview)
            print(
                f"\n...[report exceeded {args.max_inline_bytes} bytes ({report_bytes} bytes total); "
                f"read full report at {report_path}]..."
            )
        else:
            print(report_text)
    else:
        print("(No final report text was captured.)")

    if status != "ok":
        if err_tail:
            print("")
            print("=== STDERR TAIL ===")
            print(err_tail)
        if state["error_events"]:
            print("")
            print("=== ERROR EVENTS ===")
            print(json.dumps(state["error_events"][-3:], ensure_ascii=False, indent=2))

    return exit_code


run_claude = run_execution
