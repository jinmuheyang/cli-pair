"""Claude `stream-json` event extraction, terminal formatting, and delegated `watch` helpers."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pair_core import watch as core_watch
from pair_core.common import _one_line
from pair_core.log_format import format_log_line, redact_preview_text, redact_structured_data

from .config import DEFAULT_BACKEND


def _default_entrypoint() -> Path:
    argv0 = sys.argv[0] if sys.argv else ""
    if argv0:
        cand = Path(argv0)
        if cand.is_file() and cand.suffix == ".py":
            return cand.resolve()
    return (Path(__file__).resolve().parent / "adapter.py").resolve()


def extract_session_id(obj: Any) -> str | None:
    """Extract Claude `session_id` (or compatible alias) from an event dict."""
    if not isinstance(obj, dict):
        return None
    for key in ("session_id", "sessionId", "thread_id", "threadId", "conversation_id"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for nested_key in ("session", "payload", "data", "params", "result", "response", "message"):
        nested = obj.get(nested_key)
        if isinstance(nested, dict):
            found = extract_session_id(nested)
            if found:
                return found
    return None


def extract_init_metadata(obj: Any) -> dict[str, Any] | None:
    """Extract key session metadata from a Claude `system:init` stream-json event."""
    if not isinstance(obj, dict):
        return None
    if obj.get("type") != "system" or obj.get("subtype") != "init":
        return None
    tools = obj.get("tools")
    mcp_servers = obj.get("mcp_servers")
    sandbox_enabled = obj.get("sandbox_enabled")
    return {
        "session_id": obj.get("session_id") if isinstance(obj.get("session_id"), str) else None,
        "model": obj.get("model") if isinstance(obj.get("model"), str) else None,
        "permissionMode": obj.get("permissionMode") if isinstance(obj.get("permissionMode"), str) else None,
        "claude_code_version": (
            obj.get("claude_code_version") if isinstance(obj.get("claude_code_version"), str) else None
        ),
        "sandbox_enabled": sandbox_enabled if isinstance(sandbox_enabled, bool) else None,
        "mcp_servers": list(mcp_servers) if isinstance(mcp_servers, list) else [],
        "tools_count": len(tools) if isinstance(tools, list) else 0,
        "cwd": obj.get("cwd") if isinstance(obj.get("cwd"), str) else None,
    }


def _extract_text_from_content(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, str) and block.strip():
            parts.append(block.strip())
        elif isinstance(block, dict) and block.get("type") == "text":
            txt = block.get("text")
            if isinstance(txt, str) and txt.strip():
                parts.append(txt.strip())
    return "\n".join(parts).strip()


def extract_result_payload(events_path: Path) -> tuple[str, Any | None]:
    """Extract `(report_text, structured_output)` from the final turn of a Claude `events.jsonl` stream.

    Tracks the final `result` event authoritatively so a later error or empty/null result never
    resurrects stale text or structured output from an earlier turn. Falls back to the current
    turn's last `assistant` text block / `StructuredOutput` tool_use when a non-error result omits
    text or when no `result` event was emitted before exit.
    """
    saw_result_event = False
    final_result_is_error = False
    last_result_text = ""
    last_structured_output: Any = None
    turn_assistant_text = ""
    turn_structured_output: Any = None
    final_turn_assistant_text = ""
    final_turn_structured_output: Any = None

    if not events_path.exists():
        return "", None

    with events_path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue

            etype = obj.get("type")
            if etype == "worker.steered":
                # New steered turn begins: reset per-turn buffers so pre-steer output never leaks
                saw_result_event = False
                final_result_is_error = False
                last_result_text = ""
                last_structured_output = None
                turn_assistant_text = ""
                turn_structured_output = None
                final_turn_assistant_text = ""
                final_turn_structured_output = None
            elif etype == "assistant":
                msg = obj.get("message")
                if isinstance(msg, dict):
                    content = msg.get("content")
                    txt = _extract_text_from_content(content)
                    if txt:
                        turn_assistant_text = txt
                    if isinstance(content, list):
                        for block in content:
                            if (
                                isinstance(block, dict)
                                and block.get("type") == "tool_use"
                                and block.get("name") == "StructuredOutput"
                            ):
                                inp = block.get("input")
                                if isinstance(inp, (dict, list)):
                                    turn_structured_output = inp
            elif etype == "result":
                saw_result_event = True
                final_result_is_error = bool(obj.get("is_error"))
                res_text = obj.get("result")
                last_result_text = res_text.strip() if isinstance(res_text, str) else ""
                last_structured_output = obj.get("structured_output")
                final_turn_assistant_text = turn_assistant_text
                final_turn_structured_output = turn_structured_output
                turn_assistant_text = ""
                turn_structured_output = None

    if saw_result_event:
        if final_result_is_error:
            return last_result_text, last_structured_output
        structured = (
            last_structured_output
            if last_structured_output is not None
            else final_turn_structured_output
        )
        report_text = last_result_text or final_turn_assistant_text
        return report_text, structured

    return turn_assistant_text, turn_structured_output


def extract_last_message_from_events(events_path: Path) -> str:
    """Return the final report text (or pretty-printed structured output) from `events.jsonl`."""
    report_text, structured = extract_result_payload(events_path)
    if report_text:
        return report_text
    if structured is not None:
        return json.dumps(structured, ensure_ascii=False, indent=2)
    return ""


def normalize_usage_totals(usage: Any, total_cost_usd: Any = None) -> dict[str, Any] | None:
    """Normalize Claude usage & cost payloads into `{input, cached, cache_write, output, cost_usd}`."""
    result: dict[str, Any] = {}
    if isinstance(usage, dict):
        src = usage.get("total") if isinstance(usage.get("total"), dict) else usage

        in_t = src.get("input_tokens") if "input_tokens" in src else src.get("inputTokens")
        cached_t = (
            src.get("cache_read_input_tokens")
            if "cache_read_input_tokens" in src
            else src.get("cached_input_tokens")
        )
        cache_write_t = src.get("cache_creation_input_tokens")
        out_t = src.get("output_tokens") if "output_tokens" in src else src.get("outputTokens")

        if isinstance(in_t, int) and not isinstance(in_t, bool):
            result["input"] = in_t
        if isinstance(cached_t, int) and not isinstance(cached_t, bool):
            result["cached"] = cached_t
        if isinstance(cache_write_t, int) and not isinstance(cache_write_t, bool):
            result["cache_write"] = cache_write_t
        if isinstance(out_t, int) and not isinstance(out_t, bool):
            result["output"] = out_t

        if total_cost_usd is None:
            for ck in ("cost_usd", "total_cost_usd"):
                cand = src.get(ck)
                if isinstance(cand, (int, float)) and not isinstance(cand, bool):
                    total_cost_usd = cand
                    break

    if isinstance(total_cost_usd, (int, float)) and not isinstance(total_cost_usd, bool):
        result["cost_usd"] = round(float(total_cost_usd), 6)

    return result or None


def _format_tool_use_block(block: dict[str, Any], ts_label: str) -> tuple[str, str]:
    name = str(block.get("name") or "tool")
    inp = block.get("input") if isinstance(block.get("input"), dict) else {}

    if name == "Bash":
        cmd = redact_preview_text(str(inp.get("command") or ""))
        return (
            format_log_line(ts_label, "cmd", _one_line(cmd, 140)),
            f"running: {_one_line(cmd, 60)}",
        )
    if name in ("Edit", "Write", "NotebookEdit", "MultiEdit"):
        target = redact_preview_text(str(inp.get("file_path") or inp.get("notebook_path") or inp.get("path") or ""))
        return (
            format_log_line(ts_label, "edit", f"{name}: {_one_line(target, 140)}"),
            f"{name}: {_one_line(target, 60)}",
        )
    if name in ("Read", "Glob", "Grep"):
        target = redact_preview_text(str(inp.get("file_path") or inp.get("pattern") or inp.get("path") or ""))
        return (
            format_log_line(ts_label, "read", f"{name}: {_one_line(target, 140)}"),
            f"{name}: {_one_line(target, 60)}",
        )
    if name == "StructuredOutput":
        return format_log_line(ts_label, "tool", "StructuredOutput"), "generating structured output"

    if inp:
        safe_inp = redact_structured_data(inp)
        summary = _one_line(json.dumps(safe_inp, ensure_ascii=False), 120)
        return format_log_line(ts_label, "tool", f"{name}: {summary}"), f"running {name}"
    return format_log_line(ts_label, "tool", name), f"running {name}"


def _format_tool_result_preview(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str) and item.strip():
                parts.append(item.strip())
            elif isinstance(item, dict):
                txt = item.get("text") or item.get("content")
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
        return " ".join(parts).strip()
    if isinstance(content, dict):
        return json.dumps(redact_structured_data(content), ensure_ascii=False)
    return ""


def format_event_line(obj: dict[str, Any], ts_label: str) -> tuple[str | None, str | None]:
    """Translate a Claude `stream-json` event or wrapper synthetic event into a terminal line."""
    etype = obj.get("type")

    # Wrapper synthetic events
    if etype == "worker.steered":
        msg = redact_preview_text(str(obj.get("message") or ""))
        return format_log_line(ts_label, "steer", _one_line(msg, 180)), "steered"
    if etype == "worker.interrupt_requested":
        return format_log_line(ts_label, "stop", "interrupt requested"), "interrupting"
    if etype == "worker.idle_timeout":
        secs = obj.get("idle_timeout_seconds", "?")
        return format_log_line(ts_label, "stop", f"idle timeout ({secs}s without events), aborting"), "idle timeout"

    # Claude system events
    if etype == "system":
        subtype = str(obj.get("subtype") or "")
        if subtype == "init":
            sid = obj.get("session_id") or extract_session_id(obj) or "unknown"
            model = obj.get("model") or "unknown"
            pmode = obj.get("permissionMode") or "unknown"
            sb = obj.get("sandbox_enabled")
            sb_part = f", sandbox={sb}" if isinstance(sb, bool) else ""
            return (
                format_log_line(ts_label, "init", f"session={sid} (model={model}, perm={pmode}{sb_part})"),
                "planning",
            )
        if subtype == "thinking_tokens":
            tok = obj.get("thinking_tokens")
            if tok is None:
                tok = obj.get("tokens")
            if isinstance(tok, int) and not isinstance(tok, bool):
                return format_log_line(ts_label, "think", f"{tok} thinking tokens"), "thinking"
            return format_log_line(ts_label, "think", "thinking..."), "thinking"
        if subtype == "status":
            status_val = obj.get("status")
            if status_val:
                s_str = _one_line(str(status_val), 120)
                return format_log_line(ts_label, "state", s_str), s_str
            return None, None
        if subtype in ("hook_started", "hook_response"):
            if obj.get("outcome") == "error" or obj.get("is_error"):
                detail = _one_line(redact_preview_text(str(obj.get("stderr") or obj.get("error") or obj)), 160)
                return format_log_line(ts_label, "warn", f"hook error: {detail}"), None
            return None, None
        return None, None

    # Assistant content blocks (text, tool_use, thinking)
    if etype == "assistant":
        msg = obj.get("message")
        if not isinstance(msg, dict):
            return None, None
        content = msg.get("content")
        if isinstance(content, str) and content.strip():
            return format_log_line(ts_label, "msg", f"claude: {_one_line(content, 220)}"), None
        if not isinstance(content, list):
            return None, None

        lines: list[str] = []
        step_hint: str | None = None
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                txt = str(block.get("text") or "").strip()
                if txt:
                    lines.append(format_log_line(ts_label, "msg", f"claude: {_one_line(txt, 220)}"))
            elif btype == "tool_use":
                tline, thint = _format_tool_use_block(block, ts_label)
                lines.append(tline)
                step_hint = thint
            elif btype == "thinking":
                ttext = str(block.get("thinking") or block.get("text") or "").strip()
                if ttext:
                    lines.append(format_log_line(ts_label, "think", _one_line(ttext, 140)))
                    if step_hint is None:
                        step_hint = "thinking"
        if lines:
            return "\n".join(lines), step_hint
        return None, step_hint

    # User events (tool_result blocks)
    if etype == "user":
        msg = obj.get("message")
        if not isinstance(msg, dict):
            return None, None
        content = msg.get("content")
        if not isinstance(content, list):
            return None, None
        lines = []
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            is_err = bool(block.get("is_error"))
            tag = "fail" if is_err else "ok"
            label = "tool error" if is_err else "tool ok"
            preview = redact_preview_text(_format_tool_result_preview(block.get("content")))
            if preview:
                lines.append(format_log_line(ts_label, tag, f"{label}: {_one_line(preview, 160)}"))
            else:
                lines.append(format_log_line(ts_label, tag, label))
        if lines:
            return "\n".join(lines), "planning"
        return None, None

    # Control responses in stream mode
    if etype == "control_response":
        resp = obj.get("response") if isinstance(obj.get("response"), dict) else {}
        sub = str(resp.get("subtype") or "unknown")
        if sub == "error":
            err = resp.get("error") or resp
            return format_log_line(ts_label, "warn", f"control error: {_one_line(redact_preview_text(str(err)), 160)}"), None
        return format_log_line(ts_label, "ctrl", f"ack ({sub})"), None

    # Partial token streaming deltas (high frequency — keep watch quiet)
    if etype == "stream_event":
        return None, None

    # Generic error event
    if etype == "error":
        err = obj.get("error") or obj.get("message") or obj
        return format_log_line(ts_label, "warn", _one_line(redact_preview_text(str(err)), 200)), None

    # Final turn result event
    if etype == "result":
        is_err = bool(obj.get("is_error"))
        subtype = str(obj.get("subtype") or ("error" if is_err else "success"))
        tag = "done" if (subtype == "success" and not is_err) else "fail"
        totals = normalize_usage_totals(obj.get("usage"), obj.get("total_cost_usd"))
        parts: list[str] = [f"subtype={subtype}"]
        if totals:
            if "input" in totals:
                parts.append(f"in={totals['input']}")
            if "cached" in totals:
                parts.append(f"cached={totals['cached']}")
            if "cache_write" in totals:
                parts.append(f"cache_write={totals['cache_write']}")
            if "output" in totals:
                parts.append(f"out={totals['output']}")
            if "cost_usd" in totals:
                parts.append(f"cost=${totals['cost_usd']:.4f}")
        step = "done" if not is_err else subtype
        return format_log_line(ts_label, tag, ", ".join(parts)), step

    return None, None


def launch_watch_terminal(
    run_dir: Path,
    cwd: Path,
    *,
    entrypoint: Path | None = None,
    prefix_args: tuple[str, ...] = (),
) -> Path | None:
    """Delegate macOS Terminal watch launcher to `pair_core.watch`."""
    ep = entrypoint if entrypoint is not None else _default_entrypoint()
    return core_watch.launch_watch_terminal(
        run_dir,
        cwd,
        display_name="Claude",
        entrypoint=ep,
        prefix_args=prefix_args,
    )


def run_watch(args: argparse.Namespace) -> int:
    """Delegate real-time zero-token NDJSON event watching to `pair_core.watch`."""
    return core_watch.run_watch(
        args,
        display_name="Claude",
        default_backend=DEFAULT_BACKEND,
        format_event_line=format_event_line,
        session_key="session_id",
    )
