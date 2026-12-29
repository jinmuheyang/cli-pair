"""Claude CLI command builder and single-turn `print` backend."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from pair_core.common import (
    _popen_process_group_kwargs,
    _prepare_popen_command,
    _terminate_process_group,
    _write_json_atomic,
)
from pair_core.contract import ExitCode

from .config import (
    HEADLESS_BLOCKED_TOOLS,
    PROVIDER,
    READ_ONLY_ALLOWED_TOOLS,
    READ_ONLY_DISALLOWED_TOOLS,
)
from .events import (
    extract_init_metadata,
    extract_result_payload,
    extract_session_id,
    launch_watch_terminal,
)
from .media import build_user_message_payload

_STARTUP_NETWORK_ERROR_TOKENS: tuple[str, ...] = (
    "econnrefused",
    "econnreset",
    "etimedout",
    "enotfound",
    "network error",
    "connection error",
    "connection failed",
    "fetch failed",
    "reconnecting",
    "waiting for network",
    "socket hang up",
    "unable to connect",
)


def _expand_tool_rules(raw_items: list[str] | None) -> list[str]:
    """Normalize repeatable tool rule arguments while preserving parenthesized patterns."""
    rules: list[str] = []
    for raw in raw_items or []:
        text = str(raw).strip()
        if not text:
            continue
        if "(" not in text and "," in text:
            parts = [p.strip() for p in text.split(",") if p.strip()]
        else:
            parts = [text]
        for part in parts:
            if part not in rules:
                rules.append(part)
    return rules


def _merge_tool_lists(base: list[str], extra: list[str]) -> list[str]:
    merged = list(base)
    for item in extra:
        if item not in merged:
            merged.append(item)
    return merged


def _is_startup_network_error(obj: dict[str, Any]) -> bool:
    etype = obj.get("type")
    if etype not in ("error", "result"):
        return False
    if etype == "result" and not obj.get("is_error"):
        return False
    haystack = " ".join(
        str(v)
        for v in (obj.get("error"), obj.get("message"), obj.get("result"), obj.get("subtype"))
        if v
    ).lower()
    return any(tok in haystack for tok in _STARTUP_NETWORK_ERROR_TOKENS)


def build_command(
    args: argparse.Namespace,
    claude_bin: str,
    cwd: Path,
    *,
    schema_obj: dict[str, Any] | None = None,
    images: list[Path] | None = None,
    effective_settings_arg: str | None = None,
) -> list[str]:
    """Construct the `claude -p` command line for both `print` and `stream` backends.

    Note: `cwd` is passed to `subprocess.Popen(cwd=str(cwd))` (including for wrapper-managed
    worktrees), so no extra directory flag is required for the primary workspace.
    """
    del cwd
    backend = getattr(args, "backend", "print") or "print"
    action = getattr(args, "action", "start")
    img_list = list(images or [])

    cmd: list[str] = [claude_bin, "-p", "--output-format", "stream-json", "--verbose"]

    if backend == "stream":
        cmd += ["--input-format", "stream-json", "--include-partial-messages"]
    elif backend == "print":
        if img_list:
            cmd += ["--input-format", "stream-json"]
    else:
        raise ValueError(f"Unsupported backend: {backend}")

    session_id = getattr(args, "session_id", None)
    if action == "start":
        pass
    elif action == "resume":
        if not session_id:
            raise ValueError("resume requires --session-id.")
        cmd += ["--resume", str(session_id)]
    elif action == "fork":
        if not session_id:
            raise ValueError("fork requires --session-id.")
        cmd += ["--resume", str(session_id), "--fork-session"]
    else:
        raise ValueError(f"Unsupported action: {action}")

    # Mode & tool permission flags
    user_allowed = _expand_tool_rules(getattr(args, "allowed_tools", None))
    user_disallowed = _expand_tool_rules(getattr(args, "disallowed_tools", None))

    if args.mode == "read-only":
        cmd += ["--permission-mode", "dontAsk", "--permission-prompts", "none"]
        merged_disallowed = _merge_tool_lists(list(READ_ONLY_DISALLOWED_TOOLS), user_disallowed)
        merged_allowed = _merge_tool_lists(list(READ_ONLY_ALLOWED_TOOLS), user_allowed)
    elif args.mode == "workspace-write":
        cmd += ["--permission-mode", "acceptEdits", "--permission-prompts", "none"]
        merged_disallowed = _merge_tool_lists(list(HEADLESS_BLOCKED_TOOLS), user_disallowed)
        merged_allowed = list(user_allowed)
    elif args.mode == "full-access":
        cmd += ["--permission-mode", "bypassPermissions", "--dangerously-skip-permissions"]
        merged_disallowed = _merge_tool_lists(list(HEADLESS_BLOCKED_TOOLS), user_disallowed)
        merged_allowed = list(user_allowed)
    else:
        raise ValueError(f"Unsupported mode: {args.mode}")

    if merged_disallowed:
        cmd += ["--disallowedTools", ",".join(merged_disallowed)]
    if merged_allowed:
        cmd += ["--allowedTools", ",".join(merged_allowed)]

    # Headless isolation & explicit MCP configs
    allow_desktop = bool(getattr(args, "allow_desktop", False))
    if not allow_desktop:
        cmd += ["--no-chrome", "--strict-mcp-config"]
    for mcp_cfg in getattr(args, "mcp_config", None) or []:
        cfg_str = str(mcp_cfg).strip()
        if cfg_str:
            cmd += ["--mcp-config", cfg_str]

    # Trust isolation (default: user settings only; --trust loads user,project,local)
    if not bool(getattr(args, "trust", False)):
        cmd += ["--setting-sources", "user"]

    # Optional model / effort / budget / session / directory / prompt / settings / schema flags
    if getattr(args, "model", None):
        cmd += ["--model", str(args.model)]
    if getattr(args, "effort", None):
        cmd += ["--effort", str(args.effort)]
    if getattr(args, "fallback_model", None):
        cmd += ["--fallback-model", str(args.fallback_model)]
    if getattr(args, "max_budget_usd", None) is not None:
        cmd += ["--max-budget-usd", f"{float(args.max_budget_usd):g}"]
    if bool(getattr(args, "ephemeral", False)):
        cmd += ["--no-session-persistence"]
    if action == "start":
        for extra_dir in getattr(args, "add_dir", None) or []:
            cmd += ["--add-dir", str(Path(extra_dir).expanduser().resolve())]
    if getattr(args, "append_system_prompt", None):
        cmd += ["--append-system-prompt", str(args.append_system_prompt)]
    if effective_settings_arg:
        cmd += ["--settings", str(effective_settings_arg)]
    if schema_obj is not None and not bool(getattr(args, "no_native_json_schema", False)):
        cmd += ["--json-schema", json.dumps(schema_obj, ensure_ascii=False, separators=(",", ":"))]

    return cmd


def run_print_backend(
    args: argparse.Namespace,
    cmd: list[str],
    cwd: Path,
    prompt_text: str,
    run_dir: Path,
    events_path: Path,
    stderr_path: Path,
    report_path: Path,
    live_path: Path,
    *,
    images: list[Path] | None = None,
    child_env: dict[str, str] | None = None,
    live_extra: dict[str, Any] | None = None,
    entrypoint: Path | None = None,
    prefix_args: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Execute a single-turn `claude -p --output-format stream-json --verbose` run."""
    img_list = list(images or [])
    state: dict[str, Any] = {
        "session_id": args.session_id if args.action == "resume" else None,
        "source_session_id": args.session_id if args.action == "fork" else None,
        "events_count": 0,
        "usage": None,
        "total_cost_usd": None,
        "num_turns": None,
        "init_meta": None,
        "permission_denials": [],
        "error_events": [],
        "network_aborted": False,
        "steers_sent": 0,
        "interrupted": False,
        "watch_script": None,
        "exit_code": None,
        "timed_out": False,
        "idle_timed_out": False,
        "status": "error",
        "report_text": "",
        "structured_output": None,
    }

    result_seen = False
    result_is_error = False
    got_meaningful_event = False
    startup_network_errors = 0
    activity_lock = threading.Lock()
    events_lock = threading.Lock()
    start_mono = time.monotonic()
    last_activity = [start_mono]

    def touch_activity() -> None:
        with activity_lock:
            last_activity[0] = time.monotonic()

    def get_last_activity() -> float:
        with activity_lock:
            return last_activity[0]

    # Build stdin bytes up front so image encoding errors fail cleanly before spawning
    if img_list:
        user_payload = build_user_message_payload(prompt_text, img_list)
        stdin_bytes = (json.dumps(user_payload, ensure_ascii=False) + "\n").encode("utf-8")
    else:
        stdin_bytes = prompt_text.encode("utf-8")

    with stderr_path.open("wb") as stderr_f:
        proc = subprocess.Popen(
            _prepare_popen_command(cmd),
            cwd=str(cwd),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr_f,
            env=child_env,
            **_popen_process_group_kwargs(),
        )
        assert proc.stdin is not None
        assert proc.stdout is not None

        live_payload: dict[str, Any] = {
            "provider": PROVIDER,
            "pid": proc.pid,
            "wrapper_pid": os.getpid(),
            "action": args.action,
            "backend": "print",
            "steerable": False,
            "interruptible": False,
            "control_dir": None,
            "mode": args.mode,
            "cwd": str(cwd),
            "session_id": state["session_id"],
            "thread_id": state["session_id"],
            "started_at": time.time(),
            "started_at_iso": dt.datetime.now().isoformat(timespec="seconds"),
        }
        if live_extra:
            live_payload.update(live_extra)
        _write_json_atomic(live_path, live_payload)

        if args.watch_terminal:
            state["watch_script"] = launch_watch_terminal(
                run_dir,
                cwd,
                entrypoint=entrypoint,
                prefix_args=prefix_args,
            )

        def consume_stdout() -> None:
            nonlocal result_seen, result_is_error, got_meaningful_event, startup_network_errors
            with events_path.open("wb") as events_f:
                for raw_line in proc.stdout:  # type: ignore[union-attr]
                    touch_activity()
                    with events_lock:
                        events_f.write(raw_line)
                        events_f.flush()
                    state["events_count"] += 1
                    try:
                        obj = json.loads(raw_line.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue

                    live_dirty = False
                    if not state["session_id"]:
                        sid = extract_session_id(obj)
                        if sid:
                            state["session_id"] = sid
                            live_payload["session_id"] = sid
                            live_payload["thread_id"] = sid
                            live_dirty = True

                    init_meta = extract_init_metadata(obj)
                    if init_meta is not None:
                        state["init_meta"] = init_meta
                        if init_meta.get("session_id"):
                            state["session_id"] = init_meta["session_id"]
                            live_payload["session_id"] = init_meta["session_id"]
                            live_payload["thread_id"] = init_meta["session_id"]
                        live_payload["effective_model"] = init_meta.get("model")
                        live_payload["effective_permission_mode"] = init_meta.get("permissionMode")
                        live_payload["sandbox_enabled"] = init_meta.get("sandbox_enabled")
                        live_dirty = True

                    if live_dirty:
                        _write_json_atomic(live_path, live_payload)

                    etype = obj.get("type")
                    if etype == "assistant" or (
                        etype == "system" and obj.get("subtype") == "thinking_tokens"
                    ):
                        got_meaningful_event = True
                    elif etype == "result":
                        result_seen = True
                        if not obj.get("is_error"):
                            got_meaningful_event = True
                        result_is_error = bool(obj.get("is_error"))
                        if isinstance(obj.get("usage"), dict):
                            state["usage"] = obj["usage"]
                        cost = obj.get("total_cost_usd")
                        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                            state["total_cost_usd"] = float(cost)
                        turns = obj.get("num_turns")
                        if isinstance(turns, int) and not isinstance(turns, bool):
                            state["num_turns"] = turns
                        denials = obj.get("permission_denials")
                        if isinstance(denials, list):
                            state["permission_denials"] = denials
                        state["structured_output"] = obj.get("structured_output")
                        if result_is_error:
                            state["error_events"].append(obj)
                    elif etype == "error":
                        state["error_events"].append(obj)

                    if not got_meaningful_event and _is_startup_network_error(obj):
                        startup_network_errors += 1
                        if startup_network_errors >= 3 and not state["network_aborted"]:
                            state["network_aborted"] = True
                            _terminate_process_group(proc, grace_seconds=2.0)

        reader = threading.Thread(target=consume_stdout, daemon=True)
        reader.start()

        def write_stdin_payload() -> None:
            try:
                proc.stdin.write(stdin_bytes)  # type: ignore[union-attr]
                proc.stdin.flush()  # type: ignore[union-attr]
            except (BrokenPipeError, OSError):
                pass
            finally:
                try:
                    proc.stdin.close()  # type: ignore[union-attr]
                except OSError:
                    pass

        writer = threading.Thread(target=write_stdin_payload, daemon=True)
        writer.start()

        timeout = float(args.timeout) if args.timeout and args.timeout > 0 else None
        idle_timeout = float(getattr(args, "idle_timeout", 0.0) or 0.0)
        last_stderr_size = 0

        if idle_timeout <= 0:
            try:
                exit_code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                state["timed_out"] = True
                exit_code = _terminate_process_group(proc, grace_seconds=10.0)
        else:
            exit_code = None
            while True:
                now = time.monotonic()
                try:
                    stderr_size = stderr_path.stat().st_size
                except OSError:
                    stderr_size = last_stderr_size
                if stderr_size > last_stderr_size:
                    last_stderr_size = stderr_size
                    touch_activity()

                remaining_wall: float | None = None
                if timeout is not None:
                    remaining_wall = timeout - (now - start_mono)
                    if remaining_wall <= 0:
                        state["timed_out"] = True
                        exit_code = _terminate_process_group(proc, grace_seconds=10.0)
                        break

                remaining_idle = idle_timeout - (now - get_last_activity())
                if remaining_idle <= 0:
                    state["idle_timed_out"] = True
                    state["timed_out"] = True
                    exit_code = _terminate_process_group(proc, grace_seconds=10.0)
                    break

                slice_sec = min(0.2, remaining_idle)
                if remaining_wall is not None:
                    slice_sec = min(slice_sec, remaining_wall)
                try:
                    exit_code = proc.wait(timeout=max(0.02, slice_sec))
                    break
                except subprocess.TimeoutExpired:
                    continue

        reader.join(timeout=5)
        if reader.is_alive():
            # A descendant may still hold stdout open after parent exited
            _terminate_process_group(proc, grace_seconds=2.0)
            reader.join(timeout=3)
        writer.join(timeout=2)
        if state["idle_timed_out"]:
            try:
                with events_path.open("ab") as ef:
                    ev = {
                        "type": "worker.idle_timeout",
                        "idle_timeout_seconds": idle_timeout,
                        "session_id": state["session_id"],
                    }
                    ef.write((json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8"))
            except OSError:
                pass
        state["exit_code"] = exit_code

    startup_net_failure = (
        not got_meaningful_event
        and startup_network_errors >= 1
        and (state["exit_code"] != 0 or result_is_error or not result_seen)
    )
    if state["network_aborted"] or startup_net_failure:
        state["network_aborted"] = True
        state["status"] = "network_error"
        state["exit_code"] = int(ExitCode.NETWORK_ERROR)
    elif state["idle_timed_out"]:
        state["status"] = "idle_timeout"
        state["exit_code"] = int(ExitCode.ERROR)
    elif state["timed_out"]:
        state["status"] = "timeout"
        state["exit_code"] = int(ExitCode.ERROR)
    elif state["exit_code"] == 0 and result_seen and not result_is_error:
        state["status"] = "ok"
        state["exit_code"] = int(ExitCode.OK)
    else:
        state["status"] = "error"
        state["exit_code"] = int(ExitCode.ERROR)

    report_text, ev_structured = extract_result_payload(events_path)
    if state["structured_output"] is None and ev_structured is not None:
        state["structured_output"] = ev_structured
    if not report_text and state["structured_output"] is not None:
        report_text = json.dumps(state["structured_output"], ensure_ascii=False, indent=2)
    if report_text:
        report_path.write_text(report_text + "\n", encoding="utf-8")
    state["report_text"] = report_text
    return state
