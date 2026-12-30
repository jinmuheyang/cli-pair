"""Antigravity CLI (`agy`) command builder and single-turn `print` backend with live `status`/`interrupt`."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from pair_core.common import (
    _force_kill_process_group,
    _one_line,
    _popen_process_group_kwargs,
    _prepare_popen_command,
    _read_json_safe,
    _replace_with_retry,
    _signal_process_group_interrupt,
    _terminate_process_group,
    _write_json_atomic,
)

from .config import PROVIDER
from .events import (
    extract_conversation_id,
    extract_init_metadata,
    extract_result_payload,
    extract_stderr_permission_denials,
    format_event_line,
    launch_watch_terminal,
)

_VALID_REQ_ID_RE = re.compile(r"^[0-9A-Za-z_-]{6,64}$")

_STARTUP_NETWORK_ERROR_TOKENS: tuple[str, ...] = (
    "econnrefused",
    "econnreset",
    "etimedout",
    "enotfound",
    "network error",
    "connection error",
    "connection failed",
    "fetch failed",
    "socket hang up",
    "unable to connect",
    "dial tcp",
    "no such host",
    "tls handshake timeout",
    "authentication required",
)

# Threshold above which print backend automatically uses stdin NDJSON to avoid OS argv limits
_MAX_INLINE_ARGV_PROMPT_CHARS = 8000


def _is_startup_network_error(obj: dict[str, Any]) -> bool:
    ev = obj.get("event")
    if ev != "result":
        return False
    res = obj.get("result")
    if not isinstance(res, dict) or res.get("status") == "SUCCESS":
        return False
    haystack = " ".join(
        str(v) for v in (res.get("error"), res.get("response"), res.get("status")) if v
    ).lower()
    return any(tok in haystack for tok in _STARTUP_NETWORK_ERROR_TOKENS)


def _stderr_indicates_startup_network_error(stderr_text: str) -> bool:
    low = stderr_text.lower()
    return any(tok in low for tok in _STARTUP_NETWORK_ERROR_TOKENS)


def _stderr_indicates_sandbox_unavailable(stderr_text: str) -> bool:
    low = stderr_text.lower()
    return "sandbox is not available" in low or "sandbox isn't available" in low or "sandbox unavailable" in low


def build_command(
    args: argparse.Namespace,
    agy_bin: str,
    cwd: Path,
    *,
    prompt_text: str | None = None,
    effective_settings_path: Path | None = None,
    schema_path: Path | None = None,
    use_stream_stdin: bool = False,
) -> list[str]:
    """Construct the headless `agy` CLI command line for `print` or `stream` backends."""
    del cwd
    action = getattr(args, "action", "start")
    if action == "fork":
        raise ValueError(
            "Antigravity CLI (`agy`) does not support headless fork (`/fork` is TUI-only). "
            "Start a fresh conversation (`start`) or continue with `resume --conversation-id <id>`."
        )
    if action not in ("start", "resume"):
        raise ValueError(f"Unsupported action: {action}")

    cmd: list[str] = [agy_bin, "--no-server", "--disable-slash-commands"]

    no_sandbox = bool(getattr(args, "no_sandbox", False))
    if args.mode == "read-only":
        if not no_sandbox:
            cmd.append("--sandbox")
        # NOTE: Do NOT pass --mode here; effective_settings.json pins `"agentMode": ""`
        # so `agy -p` cannot silently fall back to `auto` mode.
    elif args.mode == "workspace-write":
        cmd += ["--mode", "accept-edits"]
        if not no_sandbox:
            cmd.append("--sandbox")
    elif args.mode == "full-access":
        cmd.append("--dangerously-skip-permissions")
    else:
        raise ValueError(f"Unsupported mode: {args.mode}")

    if effective_settings_path is not None:
        cmd += ["--settings", str(effective_settings_path)]

    if action == "resume":
        cid = getattr(args, "conversation_id", None)
        if not cid:
            raise ValueError("resume requires --conversation-id (or --conversation / --session-id).")
        cmd += ["--conversation", str(cid)]

    if getattr(args, "model", None):
        cmd += ["--model", str(args.model)]
    if getattr(args, "effort", None):
        cmd += ["--effort", str(args.effort)]
    if getattr(args, "agent", None):
        cmd += ["--agent", str(args.agent)]

    for extra_dir in getattr(args, "add_dir", None) or []:
        cmd += ["--add-dir", str(Path(extra_dir).expanduser().resolve())]

    if schema_path is not None:
        cmd += ["--json-schema", str(schema_path)]

    if use_stream_stdin:
        cmd += ["--input-format", "stream-json", "--output-format", "stream-json"]
    else:
        cmd += ["-p", prompt_text if prompt_text is not None else "<prompt>", "--output-format", "stream-json"]

    return cmd


def _should_use_stream_stdin(prompt_text: str, backend: str) -> bool:
    if backend == "stream":
        return True
    if sys.platform == "win32" and ("\n" in prompt_text or "\r" in prompt_text):
        return True
    return len(prompt_text) > _MAX_INLINE_ARGV_PROMPT_CHARS


def run_agy_process(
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
    use_stream_stdin: bool,
    child_env: dict[str, str] | None = None,
    live_extra: dict[str, Any] | None = None,
    entrypoint: Path | None = None,
    prefix_args: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Execute headless `agy` with live NDJSON tailing, idle-timeout guard, and wrapper-side `SIGINT` control."""
    start_wall = time.time()
    start_mono = time.monotonic()
    control_dir = run_dir / "control"
    control_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(control_dir, 0o700)
    except OSError:
        pass

    state_lock = threading.Lock()
    events_lock = threading.Lock()
    stop_control_event = threading.Event()
    last_activity = [time.monotonic()]

    state: dict[str, Any] = {
        "conversation_id": getattr(args, "conversation_id", None) if args.action == "resume" else None,
        "events_count": 0,
        "usage": None,
        "num_turns": None,
        "effective_model": getattr(args, "model", None),
        "effective_permission_mode": None,
        "current_step": "starting agy",
        "recent_items": [],
        "error_events": [],
        "network_aborted": False,
        "interrupt_requested": False,
        "interrupted": False,
        "timed_out": False,
        "idle_timed_out": False,
        "exit_code": 0,
        "watch_script": None,
    }

    live_payload: dict[str, Any] = {
        "provider": PROVIDER,
        "wrapper_pid": os.getpid(),
        "action": args.action,
        "backend": args.backend,
        "steerable": False,
        "interruptible": True,
        "control_dir": str(control_dir),
        "mode": args.mode,
        "cwd": str(cwd),
        "model": getattr(args, "model", None),
        "conversation_id": state["conversation_id"],
        "session_id": state["conversation_id"],
        "started_at": start_wall,
        "started_at_iso": dt.datetime.fromtimestamp(start_wall).isoformat(timespec="seconds"),
    }
    if live_extra:
        live_payload.update(live_extra)
    _write_json_atomic(live_path, live_payload)

    if getattr(args, "watch_terminal", False) and entrypoint is not None:
        ws = launch_watch_terminal(run_dir, cwd, entrypoint=entrypoint, prefix_args=prefix_args)
        state["watch_script"] = str(ws) if ws else None

    proc = subprocess.Popen(
        _prepare_popen_command(cmd),
        cwd=str(cwd),
        stdin=subprocess.PIPE if use_stream_stdin else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=child_env,
        **_popen_process_group_kwargs(),
    )
    live_payload["child_pid"] = proc.pid
    _write_json_atomic(live_path, live_payload)

    def append_event_line(raw_line: str) -> None:
        with events_lock:
            with events_path.open("a", encoding="utf-8") as ef:
                ef.write(raw_line if raw_line.endswith("\n") else raw_line + "\n")
                ef.flush()

    def write_synthetic_event(payload: dict[str, Any]) -> None:
        append_event_line(json.dumps(payload, ensure_ascii=False))
        with state_lock:
            state["events_count"] += 1

    # Feed single turn via stdin NDJSON and close stdin cleanly when using stream-json input
    if use_stream_stdin and proc.stdin is not None:
        try:
            user_msg = json.dumps(
                {"event": "user", "message": {"content": prompt_text}},
                ensure_ascii=False,
            ) + "\n"
            proc.stdin.write(user_msg.encode("utf-8"))
            proc.stdin.flush()
            proc.stdin.close()
        except OSError:
            pass

    def stdout_reader() -> None:
        assert proc.stdout is not None
        saw_substantive = False
        for raw_bytes in iter(proc.stdout.readline, b""):
            last_activity[0] = time.monotonic()
            line = raw_bytes.decode("utf-8", errors="replace")
            append_event_line(line)
            text = line.strip()
            if not text:
                continue
            try:
                obj = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue

            cid = extract_conversation_id(obj)
            init_meta = extract_init_metadata(obj)
            formatted, step_hint = format_event_line(obj, dt.datetime.now().strftime("%H:%M:%S"))

            with state_lock:
                state["events_count"] += 1
                if cid and not state["conversation_id"]:
                    state["conversation_id"] = cid
                    live_payload["conversation_id"] = cid
                    live_payload["session_id"] = cid
                    _write_json_atomic(live_path, live_payload)
                if init_meta:
                    if init_meta.get("model"):
                        state["effective_model"] = init_meta["model"]
                    if init_meta.get("permission_mode"):
                        state["effective_permission_mode"] = init_meta["permission_mode"]
                if step_hint:
                    state["current_step"] = step_hint
                if formatted:
                    state["recent_items"].append(formatted)
                    if len(state["recent_items"]) > 20:
                        state["recent_items"] = state["recent_items"][-20:]

                ev_type = obj.get("event")
                if ev_type == "step_update":
                    su = obj.get("step_update")
                    if isinstance(su, dict) and su.get("step_type") in ("tool", "agent_response"):
                        saw_substantive = True
                elif ev_type == "result":
                    res = obj.get("result")
                    if isinstance(res, dict):
                        if isinstance(res.get("usage"), dict):
                            state["usage"] = res["usage"]
                        if isinstance(res.get("num_turns"), int):
                            state["num_turns"] = res["num_turns"]
                        if res.get("status") != "SUCCESS":
                            err_msg = str(res.get("error") or res.get("status") or "error")
                            state["error_events"].append(_one_line(err_msg, 240))
                            if not saw_substantive and _is_startup_network_error(obj):
                                state["network_aborted"] = True

    def stderr_reader() -> None:
        assert proc.stderr is not None
        with stderr_path.open("wb") as sf:
            for chunk in iter(lambda: proc.stderr.readline(), b""):
                if not chunk:
                    break
                last_activity[0] = time.monotonic()
                sf.write(chunk)
                sf.flush()

    def control_loop() -> None:
        while not stop_control_event.is_set():
            try:
                reqs = sorted(control_dir.glob("req-*.json"))
            except OSError:
                reqs = []
            for req_path in reqs:
                proc_path = req_path.with_suffix(".processing")
                try:
                    _replace_with_retry(req_path, proc_path)
                except OSError:
                    continue
                req = _read_json_safe(proc_path)
                try:
                    proc_path.unlink()
                except OSError:
                    pass
                if not isinstance(req, dict):
                    continue
                req_id = str(req.get("id") or "")
                if not _VALID_REQ_ID_RE.match(req_id):
                    continue
                if "expires_at" in req:
                    expires_at = req.get("expires_at")
                    if (
                        not isinstance(expires_at, (int, float))
                        or isinstance(expires_at, bool)
                        or time.time() > float(expires_at)
                    ):
                        continue
                cmd_name = str(req.get("cmd") or "")
                resp_path = control_dir / f"resp-{req_id}.json"

                if cmd_name == "status":
                    with state_lock:
                        resp: dict[str, Any] = {
                            "ok": True,
                            "provider": PROVIDER,
                            "running": proc.poll() is None,
                            "run_dir": str(run_dir),
                            "backend": args.backend,
                            "steerable": False,
                            "interruptible": True,
                            "mode": args.mode,
                            "cwd": str(cwd),
                            "worktree_path": live_payload.get("worktree_path"),
                            "effective_model": state["effective_model"],
                            "conversation_id": state["conversation_id"],
                            "session_id": state["conversation_id"],
                            "current_step": state["current_step"],
                            "elapsed_seconds": round(time.monotonic() - start_mono, 2),
                            "events_count": state["events_count"],
                            "recent_items": list(state["recent_items"]),
                        }
                    _write_json_atomic(resp_path, resp)
                elif cmd_name == "interrupt":
                    with state_lock:
                        state["interrupt_requested"] = True
                        state["interrupt_sent_mono"] = time.monotonic()
                        cid_now = state["conversation_id"]
                    write_synthetic_event(
                        {"type": "worker.interrupt_requested", "ts": time.time()}
                    )
                    _signal_process_group_interrupt(proc)
                    _write_json_atomic(
                        resp_path,
                        {
                            "ok": True,
                            "conversation_id": cid_now,
                            "session_id": cid_now,
                        },
                    )
                elif cmd_name == "steer":
                    _write_json_atomic(
                        resp_path,
                        {
                            "ok": False,
                            "error": "Provider 'agy' does not support mid-turn steer; use `interrupt` + `resume`.",
                        },
                    )
                else:
                    _write_json_atomic(resp_path, {"ok": False, "error": f"Unknown command: {cmd_name}"})
            stop_control_event.wait(0.1)

    t_out = threading.Thread(target=stdout_reader, daemon=True)
    t_err = threading.Thread(target=stderr_reader, daemon=True)
    t_ctrl = threading.Thread(target=control_loop, daemon=True)
    t_out.start()
    t_err.start()
    t_ctrl.start()

    timeout = float(getattr(args, "timeout", 0) or 0)
    idle_timeout = float(getattr(args, "idle_timeout", 0) or 0)
    exit_code: int | None = None

    try:
        while True:
            now = time.monotonic()
            if timeout > 0 and (now - start_mono) >= timeout:
                state["timed_out"] = True
                exit_code = _terminate_process_group(proc, grace_seconds=10.0)
                break
            if idle_timeout > 0 and (now - last_activity[0]) >= idle_timeout:
                state["idle_timed_out"] = True
                write_synthetic_event(
                    {"type": "worker.idle_timeout", "idle_timeout_seconds": idle_timeout}
                )
                exit_code = _terminate_process_group(proc, grace_seconds=10.0)
                break
            with state_lock:
                int_sent_mono = state.get("interrupt_sent_mono")
            if int_sent_mono is not None and (now - float(int_sent_mono)) >= 3.0:
                _force_kill_process_group(proc)
                exit_code = proc.wait()
                break
            slice_sec = 0.25
            if timeout > 0:
                slice_sec = min(slice_sec, max(0.02, timeout - (now - start_mono)))
            if idle_timeout > 0:
                slice_sec = min(slice_sec, max(0.02, idle_timeout - (now - last_activity[0])))
            try:
                exit_code = proc.wait(timeout=slice_sec)
                break
            except subprocess.TimeoutExpired:
                continue
    except KeyboardInterrupt:
        with state_lock:
            state["interrupt_requested"] = True
        _signal_process_group_interrupt(proc)
        try:
            exit_code = proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            exit_code = _terminate_process_group(proc, grace_seconds=5.0)
    finally:
        stop_control_event.set()
        t_out.join(timeout=5.0)
        t_err.join(timeout=5.0)
        t_ctrl.join(timeout=2.0)

    state["exit_code"] = exit_code if exit_code is not None else -1
    state["elapsed_seconds"] = round(time.monotonic() - start_mono, 2)

    parsed = extract_result_payload(events_path)
    if parsed["conversation_id"] and not state["conversation_id"]:
        state["conversation_id"] = parsed["conversation_id"]
    if parsed["usage"] is not None:
        state["usage"] = parsed["usage"]
    if parsed["num_turns"] is not None:
        state["num_turns"] = parsed["num_turns"]

    stderr_text = stderr_path.read_text(encoding="utf-8", errors="replace") if stderr_path.is_file() else ""
    stderr_denials = extract_stderr_permission_denials(stderr_text)
    all_denials = [*parsed["permission_denials"], *stderr_denials]

    state["report_text"] = parsed["report_text"]
    state["structured_output"] = parsed["structured_output"]
    state["saw_result"] = parsed["saw_result"]
    state["terminal_status"] = parsed["terminal_status"]
    state["terminal_error"] = parsed["terminal_error"]
    state["permission_denials"] = all_denials
    state["sandbox_degraded"] = bool(
        _stderr_indicates_sandbox_unavailable(stderr_text)
        or (
            args.mode == "workspace-write"
            and not bool(getattr(args, "no_sandbox", False))
            and any(d.get("permission") == "command" for d in stderr_denials)
        )
    )

    if not state["network_aborted"] and state["exit_code"] != 0 and not parsed["saw_result"]:
        if _stderr_indicates_startup_network_error(stderr_text):
            state["network_aborted"] = True

    # Contract §3.3 strict SIGINT -> exit 5 classification rule:
    # ONLY classify as `interrupted` when wrapper-owned `interrupt_requested == True`.
    if state["interrupt_requested"] and not state["timed_out"] and not state["idle_timed_out"]:
        t_stat = (parsed["terminal_status"] or "").upper()
        if (
            t_stat in ("INTERRUPTED", "CANCELED", "ERROR")
            or (not parsed["saw_result"] and state["exit_code"] != 0)
        ):
            state["interrupted"] = True

    report_path.write_text(
        (state["report_text"] + "\n") if state["report_text"] else "",
        encoding="utf-8",
    )
    return state


def run_print_backend(
    args: argparse.Namespace,
    agy_bin: str,
    cwd: Path,
    prompt_text: str,
    run_dir: Path,
    events_path: Path,
    stderr_path: Path,
    report_path: Path,
    live_path: Path,
    *,
    effective_settings_path: Path | None = None,
    schema_path: Path | None = None,
    child_env: dict[str, str] | None = None,
    live_extra: dict[str, Any] | None = None,
    entrypoint: Path | None = None,
    prefix_args: tuple[str, ...] = (),
) -> tuple[list[str], dict[str, Any]]:
    use_stream_stdin = _should_use_stream_stdin(prompt_text, "print")
    cmd = build_command(
        args,
        agy_bin,
        cwd,
        prompt_text=prompt_text,
        effective_settings_path=effective_settings_path,
        schema_path=schema_path,
        use_stream_stdin=use_stream_stdin,
    )
    state = run_agy_process(
        args,
        cmd,
        cwd,
        prompt_text,
        run_dir,
        events_path,
        stderr_path,
        report_path,
        live_path,
        use_stream_stdin=use_stream_stdin,
        child_env=child_env,
        live_extra=live_extra,
        entrypoint=entrypoint,
        prefix_args=prefix_args,
    )
    return cmd, state
