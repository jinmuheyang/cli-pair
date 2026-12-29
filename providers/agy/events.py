"""Antigravity CLI (`agy`) stream-json event extraction, permission-denial parsing, and watch formatting."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from pair_core.common import _one_line
from pair_core.log_format import format_log_line, redact_preview_text, redact_structured_data
from pair_core.watch import launch_watch_terminal as _core_launch_watch_terminal
from pair_core.watch import run_watch as _core_run_watch

_STDERR_AUTO_DENY_RE = re.compile(
    r'a tool required the "([^"]+)" permission that headless mode cannot prompt for',
    re.IGNORECASE,
)


def extract_conversation_id(obj: Any) -> str | None:
    """Extract Antigravity `conversation_id` from `init`, `step_update`, or `result` events."""
    if not isinstance(obj, dict):
        return None
    for key in ("conversation_id", "conversationId", "session_id", "sessionId", "thread_id"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for nested_key in ("init", "step_update", "result", "payload", "data"):
        nested = obj.get(nested_key)
        if isinstance(nested, dict):
            found = extract_conversation_id(nested)
            if found:
                return found
    return None


def extract_init_metadata(obj: Any) -> dict[str, Any] | None:
    """Extract startup metadata from an `agy` `init` stream-json event."""
    if not isinstance(obj, dict) or obj.get("event") != "init":
        return None
    init_obj = obj.get("init")
    if not isinstance(init_obj, dict):
        return None
    tools = init_obj.get("tools")
    return {
        "conversation_id": extract_conversation_id(obj),
        "cwd": init_obj.get("cwd") if isinstance(init_obj.get("cwd"), str) else None,
        "model": init_obj.get("model") if isinstance(init_obj.get("model"), str) else None,
        "permission_mode": (
            init_obj.get("permission_mode") if isinstance(init_obj.get("permission_mode"), str) else None
        ),
        "agent": init_obj.get("agent") if isinstance(init_obj.get("agent"), str) else None,
        "tools_count": len(tools) if isinstance(tools, list) else 0,
    }


def _is_permission_denial_error(message: str) -> bool:
    low = message.lower()
    return (
        "permission denied" in low
        or "permission check failed" in low
        or "user denied permission" in low
        or "matches user-configured deny rule" in low
        or "cannot prompt for" in low
    )


def extract_stderr_permission_denials(stderr_text: str) -> list[dict[str, Any]]:
    """Extract headless auto-deny notices emitted by `agy` to stderr."""
    denials: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw_line in stderr_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = _STDERR_AUTO_DENY_RE.search(line)
        if m:
            perm = m.group(1)
            key = ("stderr", perm)
            if key not in seen:
                seen.add(key)
                denials.append(
                    {
                        "source": "stderr",
                        "permission": perm,
                        "message": _one_line(line, 240),
                    }
                )
    return denials


def extract_result_payload(events_path: Path) -> dict[str, Any]:
    """Parse final turn output, structured output, usage, and tool permission denials from `events.jsonl`."""
    report_text = ""
    structured_output: Any = None
    saw_result = False
    terminal_status: str | None = None
    terminal_error: str | None = None
    usage: dict[str, Any] | None = None
    num_turns: int | None = None
    conversation_id: str | None = None
    permission_denials: list[dict[str, Any]] = []
    seen_denial_keys: set[tuple[Any, Any, str]] = set()
    fallback_response_chunks: list[str] = []

    if not events_path.is_file():
        return {
            "report_text": "",
            "structured_output": None,
            "saw_result": False,
            "terminal_status": None,
            "terminal_error": None,
            "usage": None,
            "num_turns": None,
            "conversation_id": None,
            "permission_denials": [],
        }

    with events_path.open("r", encoding="utf-8", errors="replace") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue

            cid = extract_conversation_id(obj)
            if cid:
                conversation_id = cid

            ev_type = obj.get("event")
            if ev_type == "step_update":
                su = obj.get("step_update")
                if not isinstance(su, dict):
                    continue
                step_type = su.get("step_type")
                state = su.get("state")
                if step_type == "agent_response":
                    delta = su.get("text_delta")
                    if isinstance(delta, str) and delta:
                        fallback_response_chunks.append(delta)
                elif step_type == "tool" and state == "ERROR":
                    ti = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                    err_obj = ti.get("error") if isinstance(ti.get("error"), dict) else {}
                    msg = str(err_obj.get("message") or ti.get("output") or "").strip()
                    if msg and _is_permission_denial_error(msg):
                        step_idx = su.get("step_index")
                        tool_name = str(su.get("tool_name") or ti.get("name") or "unknown")
                        key = (step_idx, tool_name, msg[:120])
                        if key not in seen_denial_keys:
                            seen_denial_keys.add(key)
                            permission_denials.append(
                                {
                                    "source": "step_update",
                                    "step_index": step_idx,
                                    "tool_name": tool_name,
                                    "message": _one_line(msg, 240),
                                }
                            )
            elif ev_type == "result":
                res = obj.get("result")
                if not isinstance(res, dict):
                    continue
                saw_result = True
                terminal_status = str(res.get("status") or "").strip() or None
                err_val = res.get("error")
                terminal_error = str(err_val).strip() if isinstance(err_val, str) and err_val.strip() else None
                resp_val = res.get("response")
                report_text = resp_val.strip() if isinstance(resp_val, str) else ""
                structured_output = res.get("structured_output")
                if isinstance(res.get("usage"), dict):
                    usage = res["usage"]
                nt = res.get("num_turns")
                if isinstance(nt, int) and not isinstance(nt, bool):
                    num_turns = nt
                res_denials = res.get("permission_denials")
                if isinstance(res_denials, list):
                    for item in res_denials:
                        if isinstance(item, dict):
                            tname = str(item.get("tool_name") or item.get("permission") or "unknown")
                            msg = _one_line(str(item.get("message") or item.get("reason") or item), 240)
                        else:
                            tname = "unknown"
                            msg = _one_line(str(item), 240)
                        key = ("result", tname, msg[:120])
                        if key not in seen_denial_keys:
                            seen_denial_keys.add(key)
                            permission_denials.append(
                                {
                                    "source": "result",
                                    "tool_name": tname,
                                    "message": msg,
                                }
                            )
                fallback_response_chunks.clear()

    if not saw_result and fallback_response_chunks:
        report_text = "".join(fallback_response_chunks).strip()
    elif saw_result and not report_text and structured_output is not None:
        report_text = json.dumps(structured_output, ensure_ascii=False, indent=2)

    return {
        "report_text": report_text,
        "structured_output": structured_output,
        "saw_result": saw_result,
        "terminal_status": terminal_status,
        "terminal_error": terminal_error,
        "usage": usage,
        "num_turns": num_turns,
        "conversation_id": conversation_id,
        "permission_denials": permission_denials,
    }


def normalize_usage_totals(usage: Any, total_cost_usd: Any = None) -> dict[str, Any] | None:
    """Normalize Antigravity CLI usage metrics into `{input, cached, output, thinking}`."""
    result: dict[str, Any] = {}
    if isinstance(usage, dict):
        in_t = usage.get("input_tokens")
        cached_t = usage.get("cache_read_tokens")
        out_t = usage.get("output_tokens")
        think_t = usage.get("thinking_tokens")
        if isinstance(in_t, int) and not isinstance(in_t, bool):
            result["input"] = in_t
        if isinstance(cached_t, int) and not isinstance(cached_t, bool):
            result["cached"] = cached_t
        if isinstance(out_t, int) and not isinstance(out_t, bool):
            result["output"] = out_t
        if isinstance(think_t, int) and not isinstance(think_t, bool):
            result["thinking"] = think_t
    if isinstance(total_cost_usd, (int, float)) and not isinstance(total_cost_usd, bool):
        result["cost_usd"] = round(float(total_cost_usd), 6)
    return result or None


def format_event_line(obj: dict[str, Any], ts_label: str) -> tuple[str | None, str | None]:
    """Translate an `agy` `stream-json` event or wrapper synthetic event into a terminal line."""
    # Wrapper synthetic events
    etype = obj.get("type")
    if etype == "worker.interrupt_requested":
        return format_log_line(ts_label, "stop", "interrupt requested (SIGINT)"), "interrupting"
    if etype == "worker.idle_timeout":
        secs = obj.get("idle_timeout_seconds", "?")
        return format_log_line(ts_label, "stop", f"idle timeout ({secs}s without events), aborting"), "idle timeout"

    ev = obj.get("event")
    if ev == "init":
        meta = extract_init_metadata(obj) or {}
        cid = meta.get("conversation_id") or "unknown"
        model = meta.get("model") or "default"
        pmode = meta.get("permission_mode") or "unknown"
        return format_log_line(ts_label, "init", f"conversation={cid} (model={model}, perm={pmode})"), "planning"

    if ev == "step_update":
        su = obj.get("step_update")
        if not isinstance(su, dict):
            return None, None
        step_type = su.get("step_type")
        state = su.get("state")
        if step_type == "tool":
            tool_name = str(su.get("tool_name") or "tool")
            ti = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
            if state == "ACTIVE":
                params = ti.get("parameters")
                preview = (
                    _one_line(json.dumps(redact_structured_data(params), ensure_ascii=False), 100)
                    if params
                    else ""
                )
                detail = f"{tool_name}: {preview}" if preview else tool_name
                return format_log_line(ts_label, "tool", detail), f"running {tool_name}"
            if state == "ERROR":
                err_obj = ti.get("error") if isinstance(ti.get("error"), dict) else {}
                msg = _one_line(redact_preview_text(str(err_obj.get("message") or "tool error")), 140)
                return format_log_line(ts_label, "fail", f"{tool_name}: {msg}"), f"{tool_name} failed"
            return None, None
        if step_type == "agent_response" and state == "DONE":
            return format_log_line(ts_label, "msg", "response ready"), "drafting reply"
        if step_type == "checkpoint" and state == "DONE":
            return None, "checkpoint"
        return None, None

    if ev == "result":
        res = obj.get("result")
        if not isinstance(res, dict):
            return None, None
        status = str(res.get("status") or "UNKNOWN")
        tag = "done" if status == "SUCCESS" else "fail"
        totals = normalize_usage_totals(res.get("usage"))
        parts = [f"status={status}"]
        if totals:
            for k in ("input", "cached", "output", "thinking"):
                if k in totals:
                    parts.append(f"{k}={totals[k]}")
        return format_log_line(ts_label, tag, ", ".join(parts)), status

    return None, None


def launch_watch_terminal(
    run_dir: Path,
    cwd: Path,
    *,
    entrypoint: Path,
    prefix_args: tuple[str, ...] = (),
) -> Path | None:
    return _core_launch_watch_terminal(
        run_dir,
        cwd,
        display_name="Antigravity",
        entrypoint=entrypoint,
        prefix_args=prefix_args,
    )


def run_watch(args: argparse.Namespace) -> int:
    return _core_run_watch(
        args,
        display_name="Antigravity",
        default_backend="print",
        format_event_line=format_event_line,
        session_key="conversation_id",
    )
