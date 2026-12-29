"""Persistent bidirectional Claude `stream-json` backend with local atomic control channel."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import queue
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from pair_core.common import (
    _one_line,
    _popen_process_group_kwargs,
    _prepare_popen_command,
    _read_json_safe,
    _replace_with_retry,
    _signal_process_group_graceful,
    _terminate_process_group,
    _write_json_atomic,
    send_control_command,
)
from pair_core.contract import ExitCode

from .config import PROVIDER
from .events import (
    extract_init_metadata,
    extract_result_payload,
    extract_session_id,
    launch_watch_terminal,
)
from .media import build_user_message_payload
from .print_backend import _is_startup_network_error

__all__ = ["ControlError", "run_stream_backend", "send_control_command"]


class ControlError(RuntimeError):
    """Raised when a Claude `control_request` fails or times out."""


def run_stream_backend(
    args: argparse.Namespace,
    cmd: list[str],
    cwd: Path,
    prompt_text: str,
    run_dir: Path,
    job_id: str,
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
    """Run a persistent bidirectional Claude `stream-json` session with live `status`/`steer`/`interrupt`."""
    del job_id
    img_list = list(images or [])
    initial_payload = build_user_message_payload(prompt_text, img_list)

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
    pending_ctrl_lock = threading.Lock()
    control_op_lock = threading.Lock()

    pending_controls: dict[str, tuple[threading.Event, dict[str, Any]]] = {}
    run_done_event = threading.Event()
    steer_interrupt_done = threading.Event()
    stop_control_event = threading.Event()
    stdin_queue: queue.Queue[tuple[bytes, threading.Event, threading.Event, float, dict[str, Any]] | None] = (
        queue.Queue()
    )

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
        "startup_network_errors": 0,
        "got_meaningful_event": False,
        "steers_sent": 0,
        "interrupted": False,
        "watch_script": None,
        "exit_code": int(ExitCode.OK),
        "timed_out": False,
        "idle_timed_out": False,
        "status": "error",
        "report_text": "",
        "structured_output": None,
        # Internal live-tracking fields
        "current_step": "initializing stream session",
        "ready_for_control": False,
        "turn_active": False,
        "steering_in_progress": False,
        "interrupt_requested": False,
        "interrupt_accepted": False,
        "terminal_cancel": False,
        "result_seen": False,
        "result_is_error": False,
        "result_subtype": None,
        "last_result_text": "",
        "last_assistant_text": "",
        "delta_text": "",
        "changed_files": [],
        "recent_items": [],
        "control_dir": str(control_dir),
        "last_activity_mono": start_mono,
    }

    events_f = events_path.open("wb")
    events_closed = [False]
    control_thread: threading.Thread | None = None
    control_workers_lock = threading.Lock()
    control_workers: set[threading.Thread] = set()

    def append_event_bytes(raw_line: bytes) -> None:
        with events_lock:
            if events_closed[0]:
                return
            events_f.write(raw_line)
            if not raw_line.endswith(b"\n"):
                events_f.write(b"\n")
            events_f.flush()
        with state_lock:
            state["events_count"] += 1

    def append_synthetic_event(obj: dict[str, Any]) -> None:
        append_event_bytes((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))

    def record_recent(text: str) -> None:
        items: list[str] = state["recent_items"]
        items.append(_one_line(text, 160))
        if len(items) > 12:
            del items[:-12]

    def write_live(pid: int) -> None:
        with state_lock:
            init_meta = state["init_meta"] or {}
            is_steerable = bool(state["ready_for_control"] and not run_done_event.is_set())
            payload: dict[str, Any] = {
                "provider": PROVIDER,
                "pid": pid,
                "wrapper_pid": os.getpid(),
                "action": args.action,
                "backend": "stream",
                "steerable": is_steerable,
                "interruptible": is_steerable,
                "control_dir": str(control_dir),
                "mode": args.mode,
                "cwd": str(cwd),
                "session_id": state["session_id"],
                "thread_id": state["session_id"],
                "steers_sent": state["steers_sent"],
                "effective_model": init_meta.get("model"),
                "effective_permission_mode": init_meta.get("permissionMode"),
                "sandbox_enabled": init_meta.get("sandbox_enabled"),
                "started_at": start_wall,
                "started_at_iso": dt.datetime.fromtimestamp(start_wall).isoformat(timespec="seconds"),
            }
        if live_extra:
            payload.update(live_extra)
        _write_json_atomic(live_path, payload)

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

        def stdin_writer_loop() -> None:
            while True:
                item = stdin_queue.get()
                if item is None:
                    break
                raw, done_ev, cancelled_ev, deadline_mono, err_box = item
                if cancelled_ev.is_set() or time.monotonic() > deadline_mono:
                    done_ev.set()
                    continue
                with state_lock:
                    is_cancelled = state["terminal_cancel"] and not state["ready_for_control"]
                if is_cancelled:
                    done_ev.set()
                    continue
                try:
                    proc.stdin.write(raw)  # type: ignore[union-attr]
                    proc.stdin.flush()  # type: ignore[union-attr]
                except (BrokenPipeError, OSError, ValueError) as exc:
                    err_box["error"] = exc
                finally:
                    done_ev.set()

        stdin_writer = threading.Thread(target=stdin_writer_loop, daemon=True)
        stdin_writer.start()

        def send_json(obj: dict[str, Any], timeout: float = 10.0) -> None:
            raw = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
            done_ev = threading.Event()
            cancelled_ev = threading.Event()
            deadline_mono = time.monotonic() + timeout
            err_box: dict[str, Any] = {}
            stdin_queue.put((raw, done_ev, cancelled_ev, deadline_mono, err_box))
            if not done_ev.wait(timeout=timeout):
                cancelled_ev.set()
                raise OSError(f"Timed out writing to Claude stdin after {timeout:g}s")
            if "error" in err_box:
                exc = err_box["error"]
                if isinstance(exc, OSError):
                    raise exc
                raise OSError(str(exc))

        def send_control_request(subtype: str, timeout: float = 15.0) -> dict[str, Any]:
            req_id = f"ctrl_{uuid.uuid4().hex[:12]}"
            ev = threading.Event()
            box: dict[str, Any] = {}
            with pending_ctrl_lock:
                pending_controls[req_id] = (ev, box)
            try:
                send_json(
                    {
                        "type": "control_request",
                        "request_id": req_id,
                        "request": {"subtype": subtype},
                    }
                )
            except OSError as exc:
                with pending_ctrl_lock:
                    pending_controls.pop(req_id, None)
                raise ControlError(f"Failed sending control_request({subtype}): {exc}") from exc

            if not ev.wait(timeout=timeout):
                with pending_ctrl_lock:
                    pending_controls.pop(req_id, None)
                raise ControlError(f"Timed out waiting for control_response({subtype})")

            resp = box.get("response")
            if not isinstance(resp, dict):
                raise ControlError(f"Malformed control_response for {subtype}: {box}")
            if resp.get("subtype") == "error":
                raise ControlError(str(resp.get("error") or resp))
            return resp

        def consume_stdout() -> None:
            got_meaningful_event = False
            startup_network_errors = 0
            try:
                for raw_line in proc.stdout:  # type: ignore[union-attr]
                    with state_lock:
                        state["last_activity_mono"] = time.monotonic()
                    append_event_bytes(raw_line)
                    text = raw_line.decode("utf-8", errors="replace").strip()
                    if not text:
                        continue
                    try:
                        obj = json.loads(text)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue

                    etype = obj.get("type")

                    # Resolve pending control_request responses
                    if etype == "control_response":
                        resp_body = obj.get("response") if isinstance(obj.get("response"), dict) else {}
                        req_id = resp_body.get("request_id") or obj.get("request_id")
                        if isinstance(req_id, str) and req_id:
                            with pending_ctrl_lock:
                                entry = pending_controls.pop(req_id, None)
                            if entry is not None:
                                ev, box = entry
                                box["response"] = resp_body
                                ev.set()
                        continue

                    live_dirty = False
                    with state_lock:
                        if not state["session_id"]:
                            sid = extract_session_id(obj)
                            if sid:
                                state["session_id"] = sid
                                live_dirty = True

                    if etype == "system":
                        init_meta = extract_init_metadata(obj)
                        if init_meta is not None:
                            with state_lock:
                                state["init_meta"] = init_meta
                                if init_meta.get("session_id"):
                                    state["session_id"] = init_meta["session_id"]
                                state["current_step"] = "session initialized"
                            live_dirty = True
                        elif obj.get("subtype") == "thinking_tokens":
                            got_meaningful_event = True
                            with state_lock:
                                state["current_step"] = "thinking"
                        elif obj.get("subtype") == "status" and obj.get("status"):
                            with state_lock:
                                state["current_step"] = _one_line(str(obj["status"]), 80)

                    elif etype == "stream_event":
                        got_meaningful_event = True
                        ev_inner = obj.get("event")
                        if isinstance(ev_inner, dict) and ev_inner.get("type") == "content_block_delta":
                            delta = ev_inner.get("delta")
                            if isinstance(delta, dict) and delta.get("type") == "text_delta":
                                piece = delta.get("text")
                                if isinstance(piece, str) and piece:
                                    with state_lock:
                                        state["delta_text"] += piece

                    elif etype == "assistant":
                        msg = obj.get("message")
                        content = msg.get("content") if isinstance(msg, dict) else None
                        if isinstance(content, list):
                            text_parts: list[str] = []
                            for block in content:
                                if not isinstance(block, dict):
                                    continue
                                btype = block.get("type")
                                if btype == "text":
                                    txt = str(block.get("text") or "").strip()
                                    if txt:
                                        got_meaningful_event = True
                                        text_parts.append(txt)
                                elif btype == "thinking":
                                    got_meaningful_event = True
                                    with state_lock:
                                        state["current_step"] = "thinking"
                                elif btype == "tool_use":
                                    got_meaningful_event = True
                                    tname = str(block.get("name") or "tool")
                                    tinp = block.get("input") if isinstance(block.get("input"), dict) else {}
                                    with state_lock:
                                        if tname in ("Edit", "Write", "NotebookEdit", "MultiEdit"):
                                            fpath = (
                                                tinp.get("file_path")
                                                or tinp.get("notebook_path")
                                                or tinp.get("path")
                                            )
                                            if isinstance(fpath, str) and fpath.strip():
                                                if fpath not in state["changed_files"]:
                                                    state["changed_files"].append(fpath)
                                            state["current_step"] = f"{tname}: {_one_line(str(fpath or ''), 60)}"
                                            record_recent(f"{tname}: {fpath or ''}")
                                        elif tname == "Bash":
                                            bcmd = str(tinp.get("command") or "")
                                            state["current_step"] = f"running: {_one_line(bcmd, 60)}"
                                            record_recent(f"Bash: {bcmd}")
                                        elif tname == "StructuredOutput":
                                            if isinstance(tinp, (dict, list)) and state["structured_output"] is None:
                                                state["structured_output"] = tinp
                                            state["current_step"] = "generating structured output"
                                            record_recent("StructuredOutput")
                                        else:
                                            state["current_step"] = f"running {tname}"
                                            record_recent(f"tool_use: {tname}")
                            if text_parts:
                                joined = "\n".join(text_parts)
                                with state_lock:
                                    state["last_assistant_text"] = joined
                                    record_recent(f"assistant: {joined}")

                    elif etype == "user":
                        msg = obj.get("message")
                        content = msg.get("content") if isinstance(msg, dict) else None
                        if isinstance(content, list) and any(
                            isinstance(b, dict) and b.get("type") == "tool_result" for b in content
                        ):
                            with state_lock:
                                state["current_step"] = "planning"

                    elif etype == "error":
                        with state_lock:
                            state["error_events"].append(obj)

                    elif etype == "result":
                        if not obj.get("is_error"):
                            got_meaningful_event = True
                        finish_run = False
                        with state_lock:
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

                            if state["steering_in_progress"]:
                                # Soft-interrupt result before follow-up steered turn: do NOT end the run.
                                state["turn_active"] = False
                                state["current_step"] = "preparing steer message"
                                steer_interrupt_done.set()
                            else:
                                state["turn_active"] = False
                                state["result_seen"] = True
                                state["result_is_error"] = bool(obj.get("is_error"))
                                state["result_subtype"] = obj.get("subtype")
                                res_text = obj.get("result")
                                state["last_result_text"] = res_text.strip() if isinstance(res_text, str) else ""
                                state["structured_output"] = obj.get("structured_output")
                                if state["result_is_error"] and (
                                    state["interrupt_accepted"] or state["interrupt_requested"]
                                ):
                                    state["interrupted"] = True
                                    state["current_step"] = "interrupted"
                                elif state["result_is_error"]:
                                    state["error_events"].append(obj)
                                    state["current_step"] = str(obj.get("subtype") or "error")
                                else:
                                    # Natural successful completion must never be overwritten as interrupted
                                    state["current_step"] = "completed"
                                finish_run = True

                        if finish_run:
                            run_done_event.set()

                    if live_dirty:
                        write_live(proc.pid)

                    if got_meaningful_event:
                        with state_lock:
                            state["got_meaningful_event"] = True

                    if not got_meaningful_event and _is_startup_network_error(obj):
                        startup_network_errors += 1
                        with state_lock:
                            state["startup_network_errors"] = startup_network_errors
                        if startup_network_errors >= 3:
                            with state_lock:
                                state["network_aborted"] = True
                            run_done_event.set()
                            _signal_process_group_graceful(proc)
            finally:
                with pending_ctrl_lock:
                    for _, (ev, box) in list(pending_controls.items()):
                        box["response"] = {
                            "subtype": "error",
                            "error": "claude stream stdout closed unexpectedly",
                        }
                        ev.set()
                    pending_controls.clear()
                steer_interrupt_done.set()
                run_done_event.set()

        def handle_control_request(proc_req_path: Path) -> None:
            req_id = ""
            try:
                req = _read_json_safe(proc_req_path) or {}
                req_id = str(req.get("id") or proc_req_path.stem.replace("proc-", ""))
                cmd_name = req.get("cmd")
                expires_at = req.get("expires_at")
                if isinstance(expires_at, (int, float)) and time.time() > float(expires_at):
                    return

                if cmd_name == "status":
                    with state_lock:
                        init_meta = state["init_meta"] or {}
                        running_now = not run_done_event.is_set()
                        resp: dict[str, Any] = {
                            "ok": True,
                            "provider": PROVIDER,
                            "running": running_now,
                            "backend": "stream",
                            "steerable": bool(running_now and state["ready_for_control"]),
                            "run_dir": str(run_dir),
                            "cwd": str(cwd),
                            "worktree_path": (live_extra or {}).get("worktree_path"),
                            "mode": args.mode,
                            "model": init_meta.get("model"),
                            "effective_model": init_meta.get("model"),
                            "session_id": state["session_id"],
                            "thread_id": state["session_id"],
                            "current_step": state["current_step"],
                            "elapsed_seconds": round(time.monotonic() - start_mono, 2),
                            "events_count": state["events_count"],
                            "num_turns": state["num_turns"],
                            "steers_sent": state["steers_sent"],
                            "changed_files": list(state["changed_files"]),
                            "recent_items": list(state["recent_items"][-5:]),
                            "usage": state["usage"],
                            "total_cost_usd": state["total_cost_usd"],
                        }

                elif cmd_name == "steer":
                    message = str(req.get("message") or "").strip()
                    steer_image_paths = [
                        Path(str(p)) for p in (req.get("images") or []) if isinstance(p, str) and p.strip()
                    ]
                    if not message:
                        resp = {"ok": False, "error": "Steer message cannot be empty."}
                    else:
                        # Validate & encode any steer images before interrupting the live turn
                        try:
                            steer_payload = build_user_message_payload(message, steer_image_paths)
                        except (FileNotFoundError, ValueError, OSError) as exc:
                            resp = {"ok": False, "error": str(exc)}
                        else:
                            with control_op_lock:
                                op_deadline = time.monotonic() + 13.0
                                with state_lock:
                                    not_ready = not state["ready_for_control"]
                                    cannot_steer = (
                                        run_done_event.is_set()
                                        or state["terminal_cancel"]
                                        or state["interrupt_requested"]
                                        or state["timed_out"]
                                    )
                                    if not not_ready and not cannot_steer:
                                        was_active = bool(state["turn_active"])
                                        state["steering_in_progress"] = True
                                        steer_interrupt_done.clear()
                                        if not was_active:
                                            steer_interrupt_done.set()
                                    else:
                                        was_active = False

                                if not_ready:
                                    resp = {"ok": False, "error": "Session is still initializing; retry shortly."}
                                elif cannot_steer:
                                    resp = {"ok": False, "error": "No active turn available to steer."}
                                else:
                                    steer_err: str | None = None
                                    if was_active:
                                        rem = max(1.0, op_deadline - time.monotonic())
                                        try:
                                            send_control_request("interrupt", timeout=min(10.0, rem))
                                        except ControlError as exc:
                                            # If the turn completed naturally right as interrupt fired,
                                            # steer_interrupt_done is already set and we can proceed.
                                            if not steer_interrupt_done.is_set():
                                                steer_err = str(exc)

                                    if steer_err is None:
                                        rem_wait = max(0.5, op_deadline - time.monotonic())
                                        if not steer_interrupt_done.wait(timeout=rem_wait):
                                            steer_err = (
                                                "Timed out waiting for interrupted turn result before steering."
                                            )

                                    with state_lock:
                                        cancelled_now = (
                                            state["terminal_cancel"]
                                            or state["timed_out"]
                                            or state["interrupt_requested"]
                                            or run_done_event.is_set()
                                        )
                                    if steer_err is not None or cancelled_now or proc.poll() is not None:
                                        with state_lock:
                                            state["steering_in_progress"] = False
                                            if not state["turn_active"]:
                                                run_done_event.set()
                                        resp = {
                                            "ok": False,
                                            "error": (
                                                steer_err
                                                or (
                                                    "Run was cancelled or timed out before steer could be sent."
                                                    if cancelled_now
                                                    else None
                                                )
                                                or "Claude process exited before steer could be sent."
                                            ),
                                        }
                                    else:
                                        # Clear steering_in_progress BEFORE writing the follow-up turn
                                        # so an immediate result event properly completes the run.
                                        with state_lock:
                                            state["turn_active"] = True
                                            state["steering_in_progress"] = False
                                            state["result_seen"] = False
                                            state["result_is_error"] = False
                                            state["result_subtype"] = None
                                            state["last_result_text"] = ""
                                            state["last_assistant_text"] = ""
                                            state["delta_text"] = ""
                                            state["structured_output"] = None
                                            state["steers_sent"] += 1
                                            state["last_activity_mono"] = time.monotonic()
                                            state["current_step"] = "steered"
                                            steers_sent = state["steers_sent"]
                                            sid = state["session_id"]
                                            num_turns = state["num_turns"]
                                            record_recent(f"steer: {message}")
                                        try:
                                            rem_write = max(1.0, op_deadline - time.monotonic())
                                            send_json(steer_payload, timeout=rem_write)
                                        except OSError as exc:
                                            with state_lock:
                                                state["turn_active"] = False
                                            run_done_event.set()
                                            resp = {
                                                "ok": False,
                                                "error": f"Failed sending steered user message: {exc}",
                                            }
                                        else:
                                            append_synthetic_event(
                                                {
                                                    "type": "worker.steered",
                                                    "session_id": sid,
                                                    "message": message,
                                                    "steers_sent": steers_sent,
                                                }
                                            )
                                            write_live(proc.pid)
                                            resp = {
                                                "ok": True,
                                                "session_id": sid,
                                                "thread_id": sid,
                                                "steers_sent": steers_sent,
                                                "num_turns": num_turns,
                                            }

                elif cmd_name == "interrupt":
                    with control_op_lock:
                        with state_lock:
                            not_ready = not state["ready_for_control"]
                            done = run_done_event.is_set() or state["terminal_cancel"]
                            sid = state["session_id"]
                        if not_ready:
                            resp = {"ok": False, "error": "Session is still initializing; retry shortly."}
                        elif done:
                            resp = {"ok": False, "error": "No active turn available to interrupt."}
                        else:
                            with state_lock:
                                state["interrupt_requested"] = True
                                state["current_step"] = "interrupting"
                                record_recent("interrupt requested")
                            append_synthetic_event(
                                {
                                    "type": "worker.interrupt_requested",
                                    "session_id": sid,
                                }
                            )
                            try:
                                send_control_request("interrupt", timeout=13.0)
                                with state_lock:
                                    state["interrupt_accepted"] = True
                                resp = {"ok": True, "session_id": sid, "thread_id": sid}
                            except ControlError as exc:
                                with state_lock:
                                    state["interrupt_requested"] = False
                                    state["interrupt_accepted"] = False
                                    if state["result_seen"] and not state["result_is_error"]:
                                        state["interrupted"] = False
                                resp = {"ok": False, "error": str(exc)}

                else:
                    resp = {"ok": False, "error": f"Unknown control command: {cmd_name}"}

                if req_id:
                    _write_json_atomic(control_dir / f"resp-{req_id}.json", resp)
            except Exception as exc:
                if req_id:
                    try:
                        _write_json_atomic(control_dir / f"resp-{req_id}.json", {"ok": False, "error": str(exc)})
                    except OSError:
                        pass
            finally:
                try:
                    if proc_req_path.exists():
                        proc_req_path.unlink()
                except OSError:
                    pass

        def control_server_loop() -> None:
            while not stop_control_event.is_set():
                try:
                    req_files = sorted(control_dir.glob("req-*.json"))
                except OSError:
                    req_files = []
                for req_path in req_files:
                    proc_req_path = req_path.with_name(req_path.name.replace("req-", "proc-", 1))
                    try:
                        _replace_with_retry(req_path, proc_req_path)
                    except OSError:
                        continue

                    def _run_worker(p: Path) -> None:
                        try:
                            handle_control_request(p)
                        finally:
                            with control_workers_lock:
                                control_workers.discard(threading.current_thread())

                    t = threading.Thread(target=_run_worker, args=(proc_req_path,), daemon=True)
                    with control_workers_lock:
                        control_workers.add(t)
                    t.start()
                stop_control_event.wait(timeout=0.08)

        reader = threading.Thread(target=consume_stdout, daemon=True)
        reader.start()

        try:
            # Write initial live.json with steerable=False before flushing the initial prompt
            write_live(proc.pid)
            if args.watch_terminal:
                state["watch_script"] = launch_watch_terminal(
                    run_dir,
                    cwd,
                    entrypoint=entrypoint,
                    prefix_args=prefix_args,
                )

            timeout = float(args.timeout) if args.timeout and args.timeout > 0 else None
            idle_timeout = float(getattr(args, "idle_timeout", 0.0) or 0.0)
            init_write_timeout = min(15.0, timeout) if timeout is not None else 15.0
            if idle_timeout > 0:
                init_write_timeout = min(init_write_timeout, max(1.0, idle_timeout))

            # Send initial user turn over bounded stdin writer before publishing steerable=True
            try:
                with state_lock:
                    state["turn_active"] = True
                send_json(initial_payload, timeout=init_write_timeout)
            except OSError as exc:
                with state_lock:
                    state["turn_active"] = False
                    if "Timed out writing" in str(exc):
                        state["timed_out"] = True
                        state["terminal_cancel"] = True
                    state["error_events"].append(
                        {"type": "stream_error", "message": f"Failed writing initial prompt: {exc}"}
                    )
                _terminate_process_group(proc, grace_seconds=2.0)
                run_done_event.set()
            else:
                with state_lock:
                    state["ready_for_control"] = True
                    state["last_activity_mono"] = time.monotonic()
                write_live(proc.pid)
                control_thread = threading.Thread(target=control_server_loop, daemon=True)
                control_thread.start()

            def _graceful_timeout_interrupt() -> None:
                with state_lock:
                    state["terminal_cancel"] = True
                acquired = control_op_lock.acquire(timeout=3.0)
                try:
                    if not run_done_event.is_set():
                        try:
                            send_control_request("interrupt", timeout=5.0)
                            run_done_event.wait(timeout=5.0)
                        except ControlError:
                            pass
                finally:
                    if acquired:
                        control_op_lock.release()

            if idle_timeout <= 0:
                if not run_done_event.wait(timeout=timeout):
                    with state_lock:
                        state["timed_out"] = True
                    _graceful_timeout_interrupt()
            else:
                last_stderr_size = 0
                while not run_done_event.is_set():
                    now = time.monotonic()
                    try:
                        stderr_size = stderr_path.stat().st_size
                    except OSError:
                        stderr_size = last_stderr_size
                    if stderr_size > last_stderr_size:
                        last_stderr_size = stderr_size
                        with state_lock:
                            state["last_activity_mono"] = now

                    remaining_wall: float | None = None
                    if timeout is not None:
                        remaining_wall = timeout - (now - start_mono)
                        if remaining_wall <= 0:
                            with state_lock:
                                state["timed_out"] = True
                            _graceful_timeout_interrupt()
                            break

                    with state_lock:
                        last_act = float(state["last_activity_mono"])
                        active_sid = state["session_id"]
                    remaining_idle = idle_timeout - (now - last_act)
                    if remaining_idle <= 0:
                        with state_lock:
                            state["idle_timed_out"] = True
                            state["timed_out"] = True
                        append_synthetic_event(
                            {
                                "type": "worker.idle_timeout",
                                "idle_timeout_seconds": idle_timeout,
                                "session_id": active_sid,
                            }
                        )
                        _graceful_timeout_interrupt()
                        break

                    slice_sec = min(0.2, remaining_idle)
                    if remaining_wall is not None:
                        slice_sec = min(slice_sec, remaining_wall)
                    run_done_event.wait(timeout=max(0.02, slice_sec))
        finally:
            with state_lock:
                state["terminal_cancel"] = True
                state["ready_for_control"] = False
            stop_control_event.set()
            if control_thread is not None:
                control_thread.join(timeout=2)
            with control_workers_lock:
                in_flight = list(control_workers)
            for worker in in_flight:
                worker.join(timeout=2)
            for pattern in ("req-*.json", "proc-*.json"):
                for leftover in control_dir.glob(pattern):
                    try:
                        leftover.unlink()
                    except OSError:
                        pass
            stale_cutoff = time.time() - 30.0
            for resp_leftover in control_dir.glob("resp-*.json"):
                try:
                    if resp_leftover.stat().st_mtime < stale_cutoff:
                        resp_leftover.unlink()
                except OSError:
                    pass

            stdin_queue.put(None)
            stdin_writer.join(timeout=1.5)
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _terminate_process_group(proc, grace_seconds=3.0)
            reader.join(timeout=3)
            if reader.is_alive():
                # Ensure lingering descendants holding stdout open are terminated cleanly
                _terminate_process_group(proc, grace_seconds=2.0)
                reader.join(timeout=3)
            with events_lock:
                events_closed[0] = True
                events_f.close()

    with state_lock:
        startup_net_failure = (
            not state["got_meaningful_event"]
            and state["startup_network_errors"] >= 1
            and not (state["result_seen"] and not state["result_is_error"])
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
        elif state["interrupted"] or state["interrupt_accepted"]:
            state["interrupted"] = True
            state["status"] = "interrupted"
            state["exit_code"] = int(ExitCode.INTERRUPTED)
        elif state["result_seen"] and not state["result_is_error"]:
            state["status"] = "ok"
            state["exit_code"] = int(ExitCode.OK)
        else:
            state["status"] = "error"
            state["exit_code"] = int(ExitCode.ERROR)

        report_text = (
            state["last_result_text"].strip()
            or state["last_assistant_text"].strip()
            or state["delta_text"].strip()
        )
        structured_out = state["structured_output"]

    if not report_text and structured_out is None and not (state["steers_sent"] > 0 and state["result_seen"]):
        ev_text, ev_structured = extract_result_payload(events_path)
        if ev_text:
            report_text = ev_text
        if ev_structured is not None:
            structured_out = ev_structured
            state["structured_output"] = structured_out
    elif structured_out is None and state["steers_sent"] == 0:
        _, ev_structured = extract_result_payload(events_path)
        if ev_structured is not None:
            structured_out = ev_structured
            state["structured_output"] = structured_out

    if not report_text and structured_out is not None:
        report_text = json.dumps(structured_out, ensure_ascii=False, indent=2)
    if report_text:
        report_path.write_text(report_text + "\n", encoding="utf-8")

    return {
        "session_id": state["session_id"],
        "source_session_id": state["source_session_id"],
        "events_count": state["events_count"],
        "usage": state["usage"],
        "total_cost_usd": state["total_cost_usd"],
        "num_turns": state["num_turns"],
        "init_meta": state["init_meta"],
        "permission_denials": state["permission_denials"],
        "error_events": state["error_events"],
        "network_aborted": state["network_aborted"],
        "steers_sent": state["steers_sent"],
        "interrupted": state["interrupted"],
        "watch_script": state["watch_script"],
        "exit_code": state["exit_code"],
        "timed_out": state["timed_out"],
        "idle_timed_out": state["idle_timed_out"],
        "status": state["status"],
        "report_text": report_text,
        "structured_output": state["structured_output"],
    }
