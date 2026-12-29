"""End-to-end execution orchestration for `agy` (`start`, `resume`, `--worktree`, `--ephemeral`, receipts)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from pair_core.common import (
    _format_command_for_display,
    _prepare_popen_command,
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
    git_rev_parse_head,
    git_worktree_is_clean,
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
    find_agy_bin,
    preflight_network_check,
    summarize_effective_settings,
)
from .events import format_event_line
from .print_backend import _should_use_stream_stdin, build_command, run_print_backend
from .stream_backend import run_stream_backend


def _augment_prompt_with_images(prompt_text: str, images: list[Path]) -> str:
    if not images:
        return prompt_text
    lines = [
        prompt_text.rstrip(),
        "",
        "Attached local visual reference files (inspect directly using `read_file` — explicit read permissions have been granted):",
    ]
    for img in images:
        lines.append(f"- `{img}`")
    return "\n".join(lines)


def _cleanup_ephemeral_conversation(agy_bin: str, conversation_id: str | None) -> tuple[bool | None, str | None]:
    """Emulate `--ephemeral` via `agy conversations clean --yes <id>` with `stdin=DEVNULL`."""
    if not conversation_id:
        return None, "skipped (no conversation_id emitted)"
    try:
        clean_cmd = _prepare_popen_command([agy_bin, "conversations", "clean", "--yes", conversation_id])
        res = subprocess.run(
            clean_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        if res.returncode == 0:
            return True, None
        detail = (res.stderr or res.stdout).strip() or f"exit_code={res.returncode}"
        return False, detail
    except Exception as exc:
        return False, str(exc)


def run_execution(
    args: argparse.Namespace,
    *,
    entrypoint: Path | None = None,
    prefix_args: tuple[str, ...] = (),
) -> int:
    if args.action == "fork":
        print(
            "agy_run.py error: Antigravity CLI (`agy`) does not support headless fork (`/fork` is TUI-only). "
            "Use `start` for a fresh conversation or `resume --conversation-id <id>`.",
            file=sys.stderr,
        )
        return int(ExitCode.USAGE_OR_GUARD)

    if args.timeout < 0:
        raise ValueError("--timeout must be >= 0.")
    idle_timeout = float(getattr(args, "idle_timeout", 0.0) or 0.0)
    progress_mode = resolve_progress_mode(getattr(args, "progress", None))
    if idle_timeout < 0:
        raise ValueError("--idle-timeout must be >= 0.")
    if args.max_inline_bytes < 0:
        raise ValueError("--max-inline-bytes must be >= 0.")
    if args.action == "resume" and getattr(args, "worktree", False):
        raise ValueError("`resume` cannot use `--worktree`. Resume inside an existing worktree via `--cwd <worktree_path>`.")

    cwd = Path(args.cwd).expanduser().resolve()
    if not cwd.is_dir():
        raise NotADirectoryError(f"--cwd is not a directory: {cwd}")

    extra_dirs: list[Path] = []
    for raw_dir in getattr(args, "add_dir", None) or []:
        p = Path(raw_dir).expanduser().resolve()
        if not p.is_dir():
            raise NotADirectoryError(f"--add-dir is not a directory: {p}")
        extra_dirs.append(p)

    # Fail-fast recursion & hop-1 self-detection guard before spawning or creating directories
    new_stack = check_recursion_guard(
        PROVIDER,
        allow_nested=bool(getattr(args, "allow_nested", False)),
    )
    child_env = build_child_env(new_stack)

    agy_bin = find_agy_bin(getattr(args, "agy_bin", None))
    raw_prompt = load_prompt(args.prompt, args.prompt_file, allow_empty_dry_run=args.dry_run)
    images = resolve_images(getattr(args, "image", None))
    prompt_text = _augment_prompt_with_images(raw_prompt, images)

    schema_path, schema_obj = resolve_output_schema(
        getattr(args, "receipt", None),
        getattr(args, "output_schema", None),
    )

    allow_desktop = bool(getattr(args, "allow_desktop", False))
    no_sandbox = bool(getattr(args, "no_sandbox", False))
    user_settings_arg = getattr(args, "settings", None)
    ephemeral = bool(getattr(args, "ephemeral", False))

    # Validate & build effective settings early before preflight or creating any directories/worktrees
    effective_settings = build_effective_settings(
        args.mode,
        cwd,
        images=images,
        extra_dirs=extra_dirs,
        allow_desktop=allow_desktop,
        no_sandbox=no_sandbox,
        user_settings=user_settings_arg,
    )
    settings_summary = summarize_effective_settings(effective_settings)

    runs_root = resolve_provider_runs_root(PROVIDER, getattr(args, "runs_root", None))
    worktrees_root = resolve_provider_worktrees_root(PROVIDER, getattr(args, "worktrees_root", None))

    if args.dry_run:
        placeholder_run = runs_root / "<timestamp>-<job_id>"
        placeholder_settings = placeholder_run / "effective_settings.json"
        use_stream_stdin = _should_use_stream_stdin(prompt_text, args.backend)
        cmd = build_command(
            args,
            agy_bin,
            cwd,
            prompt_text="<prompt>",
            effective_settings_path=placeholder_settings,
            schema_path=schema_path,
            use_stream_stdin=use_stream_stdin,
        )
        print("=== AGY DRY RUN ===")
        print(f"agy_bin: {agy_bin}")
        print(f"action: {args.action}")
        print(f"backend: {args.backend}")
        print(f"cwd: {cwd}")
        if args.action == "resume":
            print(f"conversation_id: {args.conversation_id}")
        print(f"mode: {args.mode}")
        print(f"model: {args.model or 'default (~/.gemini/antigravity-cli/settings.json)'}")
        print(f"effort: {args.effort or 'default'}")
        if getattr(args, "agent", None):
            print(f"agent: {args.agent}")
        print(f"effective_settings: {json.dumps(settings_summary, ensure_ascii=False)}")
        print(f"desktop_isolation: {'disabled (--allow-desktop)' if allow_desktop else 'enabled (mcp/execute_url/download_url denied)'}")
        print(f"os_sandbox: {'disabled (--no-sandbox)' if no_sandbox else 'enabled (--sandbox)'}")
        if ephemeral:
            print("ephemeral: enabled (post-run `agy conversations clean --yes <id>`)")
        if images:
            print(f"images: {', '.join(str(p) for p in images)}")
        if getattr(args, "worktree", False):
            print(f"worktree: enabled (wrapper-managed under {worktrees_root})")
        if idle_timeout > 0:
            print(f"idle_timeout: {idle_timeout:g}s")
        if schema_path is not None:
            print(f"output_schema: {schema_path} (native --json-schema)")
        print(f"preflight: {'disabled' if args.no_preflight else 'enabled'}")
        print(f"progress: {progress_mode}")
        print(f"watch_terminal: {'enabled (auto-detect terminal)' if getattr(args, 'watch_terminal', False) else 'disabled'}")
        print(f"command: {_format_command_for_display(cmd)}")
        return int(ExitCode.OK)

    if not args.no_preflight:
        ok, detail = preflight_network_check()
        if not ok:
            print(
                f"agy_run.py preflight failed: {detail}. "
                "Aborting before launching agy to prevent orphan conversations. "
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
    effective_settings_path = run_dir / "effective_settings.json"

    prompt_path.write_text(prompt_text + "\n", encoding="utf-8")
    _write_json_atomic(effective_settings_path, effective_settings)

    worktree_path: str | None = None
    worktree_repo_root: str | None = None
    worktree_head: str | None = None
    worktree_managed = False
    worktree_cleaned = False
    pre_head: str | None = None
    effective_cwd = cwd

    if getattr(args, "worktree", False):
        wt_info = create_managed_worktree(cwd, worktrees_root, run_dir.name)
        worktree_path = wt_info["worktree_path"]
        worktree_repo_root = wt_info["repo_root"]
        worktree_head = wt_info["worktree_head"]
        pre_head = wt_info["base_head"]
        effective_cwd = Path(wt_info["effective_cwd"])
        worktree_managed = True
    else:
        pre_head = git_rev_parse_head(cwd)

    live_extra: dict[str, Any] = {
        "worktree_path": worktree_path,
        "worktree_repo_root": worktree_repo_root,
        "worktree_managed": worktree_managed,
        "base_head": pre_head,
    }

    ephemeral_cleanup_ok: bool | None = None
    ephemeral_cleanup_note: str | None = None
    state: dict[str, Any] = {}
    cmd: list[str] = []

    net_delta_tracker: GitNetDeltaTracker | None = None
    try:
        if args.mode != "read-only" or bool(getattr(args, "worktree", False)):
            net_delta_tracker = GitNetDeltaTracker(
                Path(worktree_path) if worktree_path else effective_cwd,
                run_dir=run_dir,
                pre_head=pre_head,
            )
            net_delta_tracker.capture_pre()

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
                cmd, state = run_stream_backend(
                    args,
                    agy_bin,
                    effective_cwd,
                    prompt_text,
                    run_dir,
                    events_path,
                    stderr_path,
                    report_path,
                    live_path,
                    effective_settings_path=effective_settings_path,
                    schema_path=schema_path,
                    child_env=child_env,
                    live_extra=live_extra,
                    entrypoint=entrypoint,
                    prefix_args=prefix_args,
                )
            else:
                cmd, state = run_print_backend(
                    args,
                    agy_bin,
                    effective_cwd,
                    prompt_text,
                    run_dir,
                    events_path,
                    stderr_path,
                    report_path,
                    live_path,
                    effective_settings_path=effective_settings_path,
                    schema_path=schema_path,
                    child_env=child_env,
                    live_extra=live_extra,
                    entrypoint=entrypoint,
                    prefix_args=prefix_args,
                )
        except BaseException:
            progress.stop(status="error", exit_code=1)
            if worktree_managed and worktree_repo_root and worktree_path:
                if git_worktree_is_clean(Path(worktree_path), expected_head=worktree_head):
                    remove_managed_worktree(worktree_repo_root, worktree_path, force=False)
            raise
    except BaseException:
        if net_delta_tracker is not None:
            net_delta_tracker.cleanup()
        raise
    finally:
        if ephemeral:
            cid_for_clean = state.get("conversation_id")
            ephemeral_cleanup_ok, ephemeral_cleanup_note = _cleanup_ephemeral_conversation(
                agy_bin,
                cid_for_clean if isinstance(cid_for_clean, str) else None,
            )

    net_delta: dict[str, Any] | None = None
    try:
        exit_code = int(state.get("exit_code", -1))
        terminal_status = (state.get("terminal_status") or "").upper()
        if state.get("interrupted"):
            status = "interrupted"
        elif state.get("timed_out"):
            status = "timeout"
        elif state.get("idle_timed_out"):
            status = "idle_timeout"
        elif state.get("network_aborted"):
            status = "network_error"
        elif exit_code == 0 and (not state.get("saw_result") or terminal_status == "SUCCESS"):
            status = "ok"
        else:
            status = "error"

        progress.stop(status=status, exit_code=status_to_exit_code(status))

        if net_delta_tracker is not None:
            net_delta = net_delta_tracker.finalize()
    finally:
        if net_delta_tracker is not None:
            net_delta_tracker.cleanup()

    # Auto-clean clean managed worktree on startup network abort
    if status == "network_error" and worktree_managed and worktree_repo_root and worktree_path:
        if git_worktree_is_clean(Path(worktree_path), expected_head=worktree_head):
            worktree_cleaned = remove_managed_worktree(worktree_repo_root, worktree_path, force=False)

    git_diff_summary = (
        {"is_git_repo": False}
        if worktree_cleaned
        else summarize_git_diff(effective_cwd, pre_head=pre_head)
    )

    # Structured receipt validation & review grounding
    receipt_valid: bool | None = None
    receipt_errors: list[str] = []
    grounding_result: dict[str, Any] | None = None
    if schema_obj is not None:
        parsed_obj = state.get("structured_output")
        parse_err: str | None = None
        if parsed_obj is None:
            parsed_obj, parse_err = parse_json_payload(state.get("report_text") or "")
        if parse_err is not None or parsed_obj is None:
            receipt_valid = False
            receipt_errors = [parse_err or "empty structured output"]
        else:
            receipt_errors = validate_json_schema(parsed_obj, schema_obj)
            receipt_valid = len(receipt_errors) == 0
            if receipt_valid:
                _write_json_atomic(receipt_path, parsed_obj)
                if getattr(args, "receipt", None) == "review":
                    grounding_result = ground_review_findings(parsed_obj, effective_cwd)

    wrapper_exit = status_to_exit_code(status)
    raw_meta: dict[str, Any] = {
        "provider": PROVIDER,
        "status": status,
        "exit_code": wrapper_exit,
        "child_exit_code": exit_code,
        "action": args.action,
        "backend": args.backend,
        "agy_bin": agy_bin,
        "mode": args.mode,
        "model": args.model,
        "effective_model": state.get("effective_model"),
        "effort": args.effort,
        "agent": getattr(args, "agent", None),
        "cwd": str(cwd),
        "effective_cwd": str(effective_cwd),
        "base_head": pre_head,
        "worktree_path": None if worktree_cleaned else worktree_path,
        "worktree_repo_root": worktree_repo_root,
        "worktree_head": worktree_head,
        "worktree_managed": worktree_managed,
        "worktree_cleaned": worktree_cleaned,
        "conversation_id": state.get("conversation_id"),
        "session_id": state.get("conversation_id"),
        "num_turns": state.get("num_turns"),
        "elapsed_seconds": state.get("elapsed_seconds"),
        "events_count": state.get("events_count", 0),
        "usage": state.get("usage"),
        "permission_denials": state.get("permission_denials") or [],
        "sandbox_degraded": bool(state.get("sandbox_degraded", False)),
        "ephemeral": ephemeral,
        "ephemeral_cleanup_ok": ephemeral_cleanup_ok,
        "ephemeral_cleanup_note": ephemeral_cleanup_note,
        "effective_settings_summary": settings_summary,
        "output_schema": str(schema_path) if schema_path else None,
        "receipt_valid": receipt_valid,
        "receipt_errors": receipt_errors,
        "receipt_path": str(receipt_path) if receipt_valid else None,
        "grounding_result": grounding_result,
        "git_diff_summary": git_diff_summary,
        "net_delta": net_delta,
        "run_dir": str(run_dir),
        "prompt_path": str(prompt_path),
        "report_path": str(report_path),
        "events_path": str(events_path),
        "stderr_path": str(stderr_path),
        "effective_settings_path": str(effective_settings_path),
    }
    meta = normalize_meta_fields(raw_meta, provider=PROVIDER)
    _write_json_atomic(meta_path, meta)

    print("=== AGY RUN COMPLETE ===")
    print(f"status: {status} (exit_code={wrapper_exit})")
    print(f"action: {args.action}")
    print(f"backend: {args.backend}")
    print(f"agy_bin: {agy_bin}")
    print(f"mode: {args.mode}")
    print(f"model: {state.get('effective_model') or args.model or 'default'}")
    print(f"cwd: {cwd}")
    if worktree_path and not worktree_cleaned:
        print(f"worktree_path: {worktree_path}")
    if pre_head:
        print(f"base_head: {pre_head}")
    if state.get("conversation_id"):
        print(f"conversation_id: {state['conversation_id']}")
    print(f"elapsed_seconds: {state.get('elapsed_seconds')}")
    print(f"events_count: {state.get('events_count', 0)}")
    if state.get("usage"):
        print(f"usage: {json.dumps(state['usage'], ensure_ascii=False)}")
    denials = meta["permission_denials"]
    if denials:
        print(f"permission_denials: {len(denials)}")
        for d in denials[:5]:
            print(f"  - [{d.get('source')}] {d.get('tool_name') or d.get('permission')}: {d.get('message')}")
    if meta["sandbox_degraded"]:
        print("sandbox_degraded: True (terminal sandbox unavailable or commands auto-denied in workspace-write)")
    if ephemeral:
        print(f"ephemeral_cleanup_ok: {ephemeral_cleanup_ok}" + (f" ({ephemeral_cleanup_note})" if ephemeral_cleanup_note else ""))
    if schema_path is not None:
        print(f"output_schema: {schema_path} (receipt_valid={receipt_valid})")
        if receipt_valid:
            print(f"receipt_path: {receipt_path}")
        elif receipt_errors:
            print(f"receipt_errors: {'; '.join(receipt_errors[:5])}")
        if grounding_result is not None:
            gw = grounding_result.get("warnings") or []
            if gw:
                print(f"grounding_warnings ({len(gw)}): {'; '.join(gw[:5])}")
            else:
                print(f"grounding_check: passed ({grounding_result.get('checked_findings', 0)} finding(s))")
    if getattr(args, "watch_terminal", False) and not state.get("watch_script"):
        print("watch_terminal: unavailable on this environment (use `watch --run-dir` manually)")
    print(f"run_dir: {run_dir}")
    print(f"report_path: {report_path}")
    print(f"events_path: {events_path}")
    print(f"stderr_path: {stderr_path}")
    if isinstance(net_delta, dict) and net_delta.get("patch_path"):
        print(f"net_delta_patch: {net_delta['patch_path']}")

    if should_print_net_delta_summary(
        net_delta,
        git_diff_summary,
        worktree=bool(getattr(args, "worktree", False)),
    ):
        diff_block = format_net_delta_summary(net_delta, git_diff_summary)
        if diff_block:
            print("")
            print(diff_block)

    report_text = state.get("report_text") or ""
    if report_text:
        print("")
        print("=== AGY REPORT ===")
        if args.max_inline_bytes > 0:
            print(truncate_utf8_bytes(report_text, args.max_inline_bytes))
        else:
            print(report_text)

    if status != "ok":
        err_tail = tail_text(stderr_path)
        if err_tail:
            print("")
            print("=== STDERR TAIL ===")
            print(err_tail)

    return wrapper_exit
