"""Unit and integration tests for `pair_core.progress` (live progress stream) and cross-platform `pair_core.watch`."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import warnings
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (str(REPO_ROOT / "core"), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from pair_core import progress as core_progress  # noqa: E402
from pair_core import watch as core_watch  # noqa: E402
from providers.agy import adapter as agy_adapter  # noqa: E402
from providers.agy import events as agy_events  # noqa: E402
from providers.claude import events as claude_events  # noqa: E402
from providers.codex import adapter as codex_adapter  # noqa: E402
from providers.codex import events as codex_events  # noqa: E402


def _clean_env(home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    drop = {
        "PAIR_CALL_STACK",
        "PAIR_MAX_DEPTH",
        "PAIR_ORIGIN_HOST",
        "ANTIGRAVITY_AGENT",
        "CLAUDECODE",
        "CODEX_THREAD_ID",
        "CODEX_SHELL",
        "CLI_PAIR_PROGRESS",
        "CLI_PAIR_HOME",
        "CODEX_PAIR_RUNS_ROOT",
        "AGY_PAIR_RUNS_ROOT",
    }
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    if extra:
        env.update(extra)
    return env


class ProgressModeAndClassifierTests(unittest.TestCase):
    def test_resolve_progress_mode_precedence_and_validation(self) -> None:
        self.assertEqual(core_progress.resolve_progress_mode(None, env={}), "compact")
        self.assertEqual(core_progress.resolve_progress_mode(None, env={"CLI_PAIR_PROGRESS": "full"}), "full")
        self.assertEqual(core_progress.resolve_progress_mode(None, env={"CLI_PAIR_PROGRESS": "false"}), "off")
        self.assertEqual(core_progress.resolve_progress_mode(None, env={"CLI_PAIR_PROGRESS": "0"}), "off")
        self.assertEqual(core_progress.resolve_progress_mode(None, env={"CLI_PAIR_PROGRESS": "quiet"}), "off")
        self.assertEqual(core_progress.resolve_progress_mode("off", env={"CLI_PAIR_PROGRESS": "full"}), "off")
        with self.assertRaises(ValueError):
            core_progress.resolve_progress_mode("verbose", env={})
        with self.assertRaises(ValueError):
            core_progress.resolve_progress_mode(None, env={"CLI_PAIR_PROGRESS": "bogus"})

    def test_codex_compact_classification_strips_shell_wrapper_and_suppresses_noise(self) -> None:
        cwd = Path("/tmp/demo-repo")
        # Shell wrapper stripped cleanly
        kind, text, _ = core_progress.classify_compact_event(
            "codex",
            {"type": "item.started", "item": {"type": "command_execution", "command": "/bin/zsh -lc 'rg -n foo core/'"}},
            cwd=cwd,
        )
        self.assertEqual(kind, "activity")
        self.assertEqual(text, "⚙️ 命令: rg -n foo core/")

        # Successful command completion + stdout is suppressed (non-redundant)
        kind_ok, text_ok, _ = core_progress.classify_compact_event(
            "codex",
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": "/bin/zsh -lc 'rg -n foo core/'",
                    "exit_code": 0,
                    "aggregated_output": "lots of stdout",
                },
            },
            cwd=cwd,
        )
        self.assertEqual(kind_ok, "skip")
        self.assertIsNone(text_ok)

        # Failed command completion ALWAYS surfaces as milestone
        kind_fail, text_fail, _ = core_progress.classify_compact_event(
            "codex",
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": "/bin/zsh -lc 'pytest tests/'",
                    "exit_code": 1,
                },
            },
            cwd=cwd,
        )
        self.assertEqual(kind_fail, "milestone")
        self.assertIn("exit=1", text_fail or "")
        self.assertIn("pytest tests/", text_fail or "")

        # agent_message, turn.started, and app-server token updates are suppressed
        for noisy in (
            {"type": "turn.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "full final report"}},
            {"method": "thread/tokenUsage/updated", "params": {"tokenUsage": {"total": {"inputTokens": 100}}}},
        ):
            k, t, _ = core_progress.classify_compact_event("codex", noisy, cwd=cwd)
            self.assertEqual(k, "skip")
            self.assertIsNone(t)

        # file_change is always a milestone
        kind_edit, text_edit, _ = core_progress.classify_compact_event(
            "codex",
            {
                "type": "item.completed",
                "item": {
                    "type": "file_change",
                    "changes": [{"path": "/tmp/demo-repo/core/a.py"}, {"path": "/tmp/demo-repo/core/b.py"}],
                },
            },
            cwd=cwd,
        )
        self.assertEqual(kind_edit, "milestone")
        self.assertIn("📝 编辑:", text_edit or "")

    def test_claude_and_agy_compact_classification_are_concise_and_non_redundant(self) -> None:
        cwd = Path("/tmp/demo-repo")

        # Claude multi-Read collapses into a single concise line
        k_read, t_read, _ = core_progress.classify_compact_event(
            "claude",
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "Read", "input": {"file_path": "/tmp/demo-repo/a.py"}},
                        {"type": "tool_use", "name": "Read", "input": {"file_path": "/tmp/demo-repo/b.py"}},
                        {"type": "tool_use", "name": "Grep", "input": {"pattern": "TODO"}},
                    ]
                },
            },
            cwd=cwd,
        )
        self.assertEqual(k_read, "activity")
        self.assertIn("(+1)", t_read or "")

        # Claude successful tool_result is suppressed; error tool_result is milestone
        k_ok, _, _ = core_progress.classify_compact_event(
            "claude",
            {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": False, "content": "big file"}]}},
            cwd=cwd,
        )
        self.assertEqual(k_ok, "skip")
        k_err, t_err, _ = core_progress.classify_compact_event(
            "claude",
            {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "boom"}]}},
            cwd=cwd,
        )
        self.assertEqual(k_err, "milestone")
        self.assertIn("boom", t_err or "")

        # agy tool ACTIVE extracts target path instead of dumping raw JSON parameters
        k_agy, t_agy, _ = core_progress.classify_compact_event(
            "agy",
            {
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "state": "ACTIVE",
                    "tool_name": "write_to_file",
                    "tool_info": {
                        "parameters": {
                            "TargetFile": "/tmp/demo-repo/core/watch.py",
                            "CodeContent": "HUGE FILE CONTENT SHOULD NEVER APPEAR",
                        }
                    },
                },
            },
            cwd=cwd,
        )
        self.assertEqual(k_agy, "milestone")
        self.assertIn("📝 编辑:", t_agy or "")
        self.assertNotIn("HUGE FILE CONTENT", t_agy or "")


class LiveProgressEmitterTests(unittest.TestCase):
    def test_compact_budget_cap_dedupe_single_line_and_reserved_closing_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            run_dir = t / "20261229-190000-abcd1234"
            run_dir.mkdir()
            events_path = run_dir / "events.jsonl"
            fake_ep = t / "cli_pair.py"
            fake_ep.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

            # Write 120 distinct file edit milestones + duplicate lines + final turn.completed
            lines: list[str] = [json.dumps({"type": "thread.started", "thread_id": "thr-budget-1"})]
            # Duplicate consecutive commands should be collapsed
            lines.append(json.dumps({"type": "item.started", "item": {"type": "command_execution", "command": "git status"}}))
            lines.append(json.dumps({"type": "item.started", "item": {"type": "command_execution", "command": "git status"}}))
            for idx in range(120):
                lines.append(
                    json.dumps(
                        {
                            "type": "item.completed",
                            "item": {
                                "type": "file_change",
                                "changes": [{"path": f"/tmp/proj/module_{idx:03d}.py"}],
                            },
                        }
                    )
                )
            lines.append(
                json.dumps(
                    {
                        "type": "turn.completed",
                        "usage": {"input_tokens": 12400, "cached_input_tokens": 9800, "output_tokens": 1100},
                    }
                )
            )
            events_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            buf = io.StringIO()
            emitter = core_progress.LiveProgressEmitter(
                provider="codex",
                action="start",
                mode="workspace-write",
                backend="exec",
                cwd=t,
                run_dir=run_dir,
                events_path=events_path,
                format_event_line=codex_events.format_event_line,
                entrypoint=fake_ep,
                prefix_args=("codex",),
                progress_mode="compact",
                stream=buf,
                max_body_lines=12,
                max_bytes=2200,
                poll_interval=0.05,
            )
            emitter.start()
            emitter.stop(status="ok", exit_code=0)

            output = buf.getvalue()
            out_lines = output.splitlines()
            out_bytes = len(output.encode("utf-8"))

            self.assertIn("▶ codex start", out_lines[0])
            self.assertIn("watch:", out_lines[1])
            self.assertIn("🧵 thread=thr-budget-1", output)
            self.assertIn("精简进度已达上限", output)
            self.assertTrue(out_lines[-1].startswith("[") and "🏁 完成" in out_lines[-1])
            self.assertIn("in=12.4k", out_lines[-1])
            self.assertIn("cached=9.8k", out_lines[-1])
            self.assertIn("out=1.1k", out_lines[-1])
            # Strictly bounded lines & bytes (NEVER exceeds max_bytes!)
            self.assertLessEqual(len(out_lines), 16)
            self.assertLessEqual(out_bytes, 2200)
            # Every body line (excluding copyable watch command) stays <= 120 chars
            for body_line in out_lines[2:-1]:
                self.assertLessEqual(len(body_line), 120)

    def test_compact_strict_hard_byte_cap_even_for_tiny_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            run_dir = t / ("20261229-191000-" + "a" * 32)
            run_dir.mkdir()
            events_path = run_dir / "events.jsonl"
            events_path.write_text(
                json.dumps({"type": "thread.started", "thread_id": "t-tiny-1"}) + "\n"
                + json.dumps({"type": "turn.completed", "usage": {"input_tokens": 99999, "output_tokens": 1234}}) + "\n",
                encoding="utf-8",
            )
            fake_ep = t / "cli_pair.py"
            fake_ep.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

            for budget in (100, 260, 600):
                buf = io.StringIO()
                em = core_progress.LiveProgressEmitter(
                    provider="codex",
                    action="start",
                    mode="read-only",
                    backend="exec",
                    cwd=t,
                    run_dir=run_dir,
                    events_path=events_path,
                    format_event_line=codex_events.format_event_line,
                    entrypoint=fake_ep,
                    prefix_args=("codex",),
                    progress_mode="compact",
                    stream=buf,
                    max_bytes=budget,
                    poll_interval=0.05,
                )
                em.start()
                em.stop(status="ok", exit_code=0)
                actual_bytes = len(buf.getvalue().encode("utf-8"))
                self.assertLessEqual(
                    actual_bytes,
                    budget,
                    f"Output ({actual_bytes} bytes) exceeded max_bytes={budget}: {buf.getvalue()!r}",
                )

    def test_compact_redacts_secrets_across_all_providers_and_unwraps_multiline_commands(self) -> None:
        cwd = Path("/tmp/demo-repo")
        secret_tokens = ("SUPER_SECRET_BEARER", "sk-live1234567890", "ghp_abcdefghij123456", "mySecretPass", "tok999")

        # 1. Codex multiline script with boilerplate + secrets
        multiline_cmd = (
            "/bin/zsh -lc \"set -euo pipefail\n"
            "printf '%s\\n' '--- TEST ---'\n"
            "OPENAI_API_KEY=sk-live1234567890 curl -H 'Authorization: Bearer SUPER_SECRET_BEARER' "
            "https://alice:mySecretPass@api.example.com/v1?token=tok999\""
        )
        k_c, t_c, _ = core_progress.classify_compact_event(
            "codex",
            {"type": "item.started", "item": {"type": "command_execution", "command": multiline_cmd}},
            cwd=cwd,
        )
        self.assertEqual(k_c, "activity")
        assert t_c is not None
        self.assertFalse(t_c.startswith('⚙️ 命令: "'))
        self.assertNotIn("set -euo", t_c)
        for s in secret_tokens:
            self.assertNotIn(s, t_c)

        # 2. Claude Bash with -u user:pass and ghp_ token
        k_cl, t_cl, _ = core_progress.classify_compact_event(
            "claude",
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {"command": "curl -u bob:mySecretPass --token ghp_abcdefghij123456 https://api.example.com"},
                        }
                    ]
                },
            },
            cwd=cwd,
        )
        self.assertEqual(k_cl, "activity")
        assert t_cl is not None
        for s in secret_tokens:
            self.assertNotIn(s, t_cl)

        # 3. agy run_command with Authorization header and URL query token
        k_a, t_a, _ = core_progress.classify_compact_event(
            "agy",
            {
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "state": "ACTIVE",
                    "tool_name": "run_command",
                    "tool_info": {
                        "parameters": {
                            "CommandLine": "curl -H 'Authorization: Bearer SUPER_SECRET_BEARER' https://api.example.com/x?token=tok999"
                        }
                    },
                },
            },
            cwd=cwd,
        )
        self.assertEqual(k_a, "activity")
        assert t_a is not None
        for s in secret_tokens:
            self.assertNotIn(s, t_a)

    def test_immediate_command_failure_does_not_repeat_command_string(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            run_dir = t / "20261229-191100-fedcba98"
            run_dir.mkdir()
            events_path = run_dir / "events.jsonl"
            events_path.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "item.started", "item": {"type": "command_execution", "command": "python -m unittest"}}),
                        json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": "python -m unittest", "exit_code": 127}}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            em = core_progress.LiveProgressEmitter(
                provider="codex",
                action="start",
                mode="read-only",
                backend="exec",
                cwd=t,
                run_dir=run_dir,
                events_path=events_path,
                format_event_line=codex_events.format_event_line,
                progress_mode="compact",
                stream=buf,
                poll_interval=0.05,
            )
            em.start()
            em.stop(status="ok", exit_code=0)
            lines = buf.getvalue().splitlines()
            fail_lines = [ln for ln in lines if "❌ 命令失败" in ln]
            self.assertEqual(len(fail_lines), 1)
            self.assertNotIn("python -m unittest", fail_lines[0])
            self.assertIn("exit=127", fail_lines[0])

    def test_stop_does_not_race_wedged_worker_thread(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            run_dir = t / "20261229-191200-11112222"
            run_dir.mkdir()
            events_path = run_dir / "events.jsonl"
            events_path.write_text(json.dumps({"type": "thread.started", "thread_id": "t-wedge"}) + "\n", encoding="utf-8")

            unblock = threading.Event()
            entered = threading.Event()

            class BlockingStream(io.StringIO):
                def write(self, s: str) -> int:
                    if "t-wedge" in s:
                        entered.set()
                        unblock.wait(timeout=5.0)
                    return super().write(s)

            buf = BlockingStream()
            em = core_progress.LiveProgressEmitter(
                provider="codex",
                action="start",
                mode="read-only",
                backend="exec",
                cwd=t,
                run_dir=run_dir,
                events_path=events_path,
                format_event_line=codex_events.format_event_line,
                progress_mode="compact",
                stream=buf,
                poll_interval=0.02,
            )
            em.start()
            self.assertTrue(entered.wait(timeout=2.0))
            # Patch join timeout short so stop() sees worker still alive and refuses concurrent footer write
            orig_join = em._thread.join  # type: ignore[union-attr]
            with mock.patch.object(em._thread, "join", side_effect=lambda timeout=None: orig_join(timeout=0.05)):  # type: ignore[arg-type]
                em.stop(status="ok", exit_code=0)
            self.assertNotIn("🏁", buf.getvalue())
            unblock.set()
            orig_join(timeout=2.0)

    def test_full_and_off_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            run_dir = t / "20261229-190001-11223344"
            run_dir.mkdir()
            events_path = run_dir / "events.jsonl"
            events_path.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "system", "subtype": "init", "session_id": "s-1", "model": "opus", "permissionMode": "default"}),
                        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "hello full"}]}}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            # off mode -> 0 bytes emitted
            buf_off = io.StringIO()
            em_off = core_progress.LiveProgressEmitter(
                provider="claude",
                action="start",
                mode="read-only",
                backend="print",
                cwd=t,
                run_dir=run_dir,
                events_path=events_path,
                format_event_line=claude_events.format_event_line,
                progress_mode="off",
                stream=buf_off,
            )
            em_off.start()
            em_off.stop(status="ok", exit_code=0)
            self.assertEqual(buf_off.getvalue(), "")

            # full mode -> emits raw formatted lines including assistant text
            buf_full = io.StringIO()
            em_full = core_progress.LiveProgressEmitter(
                provider="claude",
                action="start",
                mode="read-only",
                backend="print",
                cwd=t,
                run_dir=run_dir,
                events_path=events_path,
                format_event_line=claude_events.format_event_line,
                progress_mode="full",
                stream=buf_full,
                poll_interval=0.05,
            )
            em_full.start()
            em_full.stop(status="ok", exit_code=0)
            full_out = buf_full.getvalue()
            self.assertIn("会话已建立: s-1", full_out)
            self.assertIn("hello full", full_out)

    def test_provider_runners_keep_stdout_clean_and_emit_progress_to_stderr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            home = t / "home"
            home.mkdir()
            work = t / "work"
            work.mkdir()

            fake_codex = t / "fake_codex.py"
            fake_codex.write_text(
                f"#!{sys.executable}\n"
                "import json, sys\n"
                "sys.stdin.read()\n"
                "out_path = None\n"
                "for i, a in enumerate(sys.argv):\n"
                "    if a == '-o' and i + 1 < len(sys.argv):\n"
                "        out_path = sys.argv[i + 1]\n"
                "print(json.dumps({'type': 'thread.started', 'thread_id': 't-live-1'}), flush=True)\n"
                "print(json.dumps({'type': 'item.started', 'item': {'type': 'command_execution', 'command': '/bin/zsh -lc \"git status\"'}}), flush=True)\n"
                "print(json.dumps({'type': 'item.completed', 'item': {'type': 'command_execution', 'command': '/bin/zsh -lc \"git status\"', 'exit_code': 0, 'aggregated_output': 'clean'}}), flush=True)\n"
                "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'FINAL CODEX ANSWER'}}), flush=True)\n"
                "print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 500, 'cached_input_tokens': 100, 'output_tokens': 50}}), flush=True)\n"
                "if out_path:\n"
                "    open(out_path, 'w', encoding='utf-8').write('FINAL CODEX ANSWER\\n')\n",
                encoding="utf-8",
            )
            os.chmod(fake_codex, 0o755)

            out_buf = io.StringIO()
            err_buf = io.StringIO()
            with mock.patch.dict(os.environ, _clean_env(home), clear=True):
                with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                    rc = codex_adapter.main(
                        [
                            "start",
                            "--cwd",
                            str(work),
                            "--codex-bin",
                            str(fake_codex),
                            "--no-preflight",
                            "--skip-git-repo-check",
                            "--mode",
                            "read-only",
                            "--prompt",
                            "inspect repo",
                        ]
                    )
            self.assertEqual(rc, 0)
            stdout_text = out_buf.getvalue()
            stderr_text = err_buf.getvalue()

            # stdout remains strictly clean structured summary + report
            self.assertTrue(stdout_text.startswith("=== CODEX RUN COMPLETE ==="))
            self.assertIn("FINAL CODEX ANSWER", stdout_text)
            self.assertNotIn("▶ codex start", stdout_text)

            # stderr receives bounded compact progress with zero redundancy
            self.assertIn("▶ codex start", stderr_text)
            self.assertIn("🧵 thread=t-live-1", stderr_text)
            self.assertIn("⚙️ 命令: git status", stderr_text)
            self.assertIn("🏁 完成", stderr_text)
            self.assertNotIn("FINAL CODEX ANSWER", stderr_text)
            self.assertNotIn("命令完成 (exit=0)", stderr_text)

            # --progress off silences stderr completely
            out_off = io.StringIO()
            err_off = io.StringIO()
            with (
                mock.patch.dict(os.environ, _clean_env(home), clear=True),
                warnings.catch_warnings(),
            ):
                warnings.simplefilter("ignore", ResourceWarning)
                with contextlib.redirect_stdout(out_off), contextlib.redirect_stderr(err_off):
                    rc_off = codex_adapter.main(
                        [
                            "start",
                            "--cwd",
                            str(work),
                            "--codex-bin",
                            str(fake_codex),
                            "--no-preflight",
                            "--skip-git-repo-check",
                            "--mode",
                            "read-only",
                            "--progress",
                            "off",
                            "--prompt",
                            "inspect repo",
                        ]
                    )
            self.assertEqual(rc_off, 0)
            self.assertEqual(err_off.getvalue(), "")

            # Also smoke-test agy runner stderr progress
            fake_agy = t / "fake_agy.py"
            fake_agy.write_text(
                f"#!{sys.executable}\n"
                "import json\n"
                "print(json.dumps({'event': 'init', 'conversation_id': 'cid-1', 'init': {'model': 'gemini-test'}}), flush=True)\n"
                "print(json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'AGY OK', 'usage': {'input_tokens': 300, 'output_tokens': 40}}}), flush=True)\n",
                encoding="utf-8",
            )
            os.chmod(fake_agy, 0o755)
            agy_out = io.StringIO()
            agy_err = io.StringIO()
            with mock.patch.dict(os.environ, _clean_env(home), clear=True):
                with contextlib.redirect_stdout(agy_out), contextlib.redirect_stderr(agy_err):
                    rc_agy = agy_adapter.main(
                        [
                            "start",
                            "--cwd",
                            str(work),
                            "--agy-bin",
                            str(fake_agy),
                            "--no-preflight",
                            "--mode",
                            "read-only",
                            "--prompt",
                            "check",
                        ]
                    )
            self.assertEqual(rc_agy, 0)
            self.assertTrue(agy_out.getvalue().startswith("=== AGY RUN COMPLETE ==="))
            self.assertIn("▶ agy start", agy_err.getvalue())
            self.assertIn("🧵 conversation=cid-1", agy_err.getvalue())
            self.assertIn("🏁 完成", agy_err.getvalue())


class CrossPlatformWatchTerminalTests(unittest.TestCase):
    def test_launch_watch_terminal_windows_wt_and_cmd_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            run_dir = t / "20261229-190500-deadbeef"
            run_dir.mkdir()
            ep = t / "cli_pair.py"
            ep.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

            # 1. Windows Terminal (`wt.exe`) preferred when available
            with (
                mock.patch.object(core_watch.sys, "platform", "win32"),
                mock.patch.object(core_watch.shutil, "which", side_effect=lambda name: "C:\\wt.exe" if name == "wt.exe" else None),
                mock.patch.object(core_watch.subprocess, "Popen") as m_popen,
            ):
                script = core_watch.launch_watch_terminal(
                    run_dir,
                    t,
                    display_name="Codex",
                    entrypoint=ep,
                    prefix_args=("codex",),
                )
            self.assertEqual(script, run_dir / "watch.cmd")
            self.assertTrue(script is not None and script.is_file())
            cmd_text = script.read_text(encoding="utf-8")
            self.assertIn("chcp 65001", cmd_text)
            self.assertIn("watch --run-dir", cmd_text)
            launched = m_popen.call_args[0][0]
            self.assertEqual(launched[0], "C:\\wt.exe")
            self.assertIn("new-tab", launched)

            # 2. Fallback to cmd.exe when wt.exe is absent
            with (
                mock.patch.object(core_watch.sys, "platform", "win32"),
                mock.patch.object(core_watch.shutil, "which", side_effect=lambda name: "C:\\cmd.exe" if name == "cmd.exe" else None),
                mock.patch.object(core_watch.subprocess, "Popen") as m_popen_cmd,
            ):
                script2 = core_watch.launch_watch_terminal(
                    run_dir,
                    t,
                    display_name="Codex",
                    entrypoint=ep,
                    prefix_args=("codex",),
                )
            self.assertEqual(script2, run_dir / "watch.cmd")
            launched_cmd = m_popen_cmd.call_args[0][0]
            self.assertEqual(launched_cmd[0], "C:\\cmd.exe")
            self.assertEqual(launched_cmd[1:3], ["/c", "start"])

            # 3. Windows copyable watch command uses PowerShell single quotes (immune to %TEMP% expansion)
            pct_dir = t / "%TEMP%" / "run-1"
            with mock.patch.object(core_watch.sys, "platform", "win32"):
                ps_cmd = core_watch.format_watch_command(pct_dir, ep, ("codex",))
            self.assertTrue(ps_cmd.startswith("& '"))
            self.assertIn("%TEMP%", ps_cmd)
            self.assertNotIn('"', ps_cmd)

    def test_launch_watch_terminal_linux_headless_and_gui_emulators(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            run_dir = t / "20261229-190600-cafebabe"
            run_dir.mkdir()
            ep = t / "cli_pair.py"
            ep.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

            # 1. Headless Linux (no DISPLAY / WAYLAND_DISPLAY) -> returns None without spawning
            clean = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
            with (
                mock.patch.object(core_watch.sys, "platform", "linux"),
                mock.patch.dict(os.environ, clean, clear=True),
                mock.patch.object(core_watch.subprocess, "Popen") as m_popen_hl,
            ):
                res = core_watch.launch_watch_terminal(
                    run_dir,
                    t,
                    display_name="Claude",
                    entrypoint=ep,
                    prefix_args=("claude",),
                )
            self.assertIsNone(res)
            m_popen_hl.assert_not_called()

            # 2. GUI Linux with kitty present -> creates watch.sh and spawns kitty
            gui_env = dict(clean)
            gui_env["WAYLAND_DISPLAY"] = "wayland-0"
            with (
                mock.patch.object(core_watch.sys, "platform", "linux"),
                mock.patch.dict(os.environ, gui_env, clear=True),
                mock.patch.object(core_watch.shutil, "which", side_effect=lambda name: "/usr/bin/kitty" if name == "kitty" else None),
                mock.patch.object(core_watch.subprocess, "Popen") as m_popen_gui,
            ):
                res_gui = core_watch.launch_watch_terminal(
                    run_dir,
                    t,
                    display_name="Claude",
                    entrypoint=ep,
                    prefix_args=("claude",),
                )
            self.assertEqual(res_gui, run_dir / "watch.sh")
            self.assertTrue(res_gui is not None and res_gui.is_file())
            sh_text = res_gui.read_text(encoding="utf-8")
            self.assertIn("claude watch --run-dir", sh_text)
            launched_gui = m_popen_gui.call_args[0][0]
            self.assertEqual(launched_gui[0], "/usr/bin/kitty")
            self.assertTrue(m_popen_gui.call_args[1].get("start_new_session"))

    def test_watch_summary_includes_usage_totals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            run_dir = t / "20261229-190700-12345678"
            run_dir.mkdir()
            (run_dir / "events.jsonl").write_text("", encoding="utf-8")
            (run_dir / "meta.json").write_text(
                json.dumps(
                    {
                        "status": "ok",
                        "exit_code": 0,
                        "elapsed_seconds": 12.5,
                        "conversation_id": "cid-watch-1",
                        "usage": {"input_tokens": 2400, "cache_read_tokens": 1200, "output_tokens": 350, "thinking_tokens": 80},
                    }
                ),
                encoding="utf-8",
            )
            args = argparse.Namespace(
                runs_root=str(t),
                run_dir=str(run_dir),
                no_follow=True,
                heartbeat=20.0,
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = agy_events.run_watch(args)
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("=== WATCH SUMMARY ===", out)
            self.assertIn("usage: in=2400, cached=1200, out=350, thinking=80", out)


if __name__ == "__main__":
    unittest.main()
