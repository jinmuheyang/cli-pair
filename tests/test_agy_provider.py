"""Unit and integration tests for `providers/agy` (Antigravity CLI adapter)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_DIR = REPO_ROOT / "core"
for p in (str(CORE_DIR), str(REPO_ROOT), str(REPO_ROOT / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

from _test_helpers import apply_isolated_home_env, write_python_cli  # noqa: E402
from pair_core import common as core_common  # noqa: E402
from pair_core.contract import ExitCode  # noqa: E402
from providers.agy import adapter as agy_adapter  # noqa: E402
from providers.agy import config as agy_config  # noqa: E402


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in core_common.RESERVED_GUARD_ENV_KEYS}
    for k in (
        "AGY_SETTINGS_PATH",
        "AGY_BIN",
        "CLI_PAIR_HOME",
        "CLI_PAIR_RUNS_ROOT",
        "CLI_PAIR_WORKTREES_ROOT",
        "AGY_PAIR_RUNS_ROOT",
        "AGY_PAIR_WORKTREES_ROOT",
    ):
        env.pop(k, None)
    apply_isolated_home_env(env)
    if extra:
        env.update(extra)
    return env


def _write_fake_agy(tmp: Path, name: str, body: str) -> Path:
    return write_python_cli(tmp, name, body)


def _run_main_captured(
    argv: list[str],
    *,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    buf_out = io.StringIO()
    buf_err = io.StringIO()
    with mock.patch.dict(os.environ, _clean_env(extra_env), clear=True):
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            rc = agy_adapter.main(argv)
    return rc, buf_out.getvalue(), buf_err.getvalue()


class AgyConfigAndCommandTests(unittest.TestCase):
    def test_read_only_effective_settings_pins_agent_mode_and_unions_user_denies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            user_settings = t / "user_settings.json"
            user_settings.write_text(
                json.dumps({"permissions": {"deny": ["read_file(/secret/aws)"]}}),
                encoding="utf-8",
            )
            img = t / "shot.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\n")

            eff = agy_config.build_effective_settings(
                "read-only",
                t,
                images=[img],
                base_user_settings_path=user_settings,
            )
            self.assertEqual(eff["agentMode"], "")
            self.assertEqual(eff["toolPermission"], "request-review")
            self.assertTrue(eff["enableTerminalSandbox"])
            self.assertFalse(eff["allowNonWorkspaceAccess"])
            self.assertEqual(eff["artifactReviewPolicy"], "always-proceed")
            self.assertTrue(eff["disableSlashCommands"])
            for rule in agy_config.READ_ONLY_DENY_RULES:
                self.assertIn(rule, eff["permissions"]["deny"])
            self.assertIn("read_file(/secret/aws)", eff["permissions"]["deny"])
            self.assertTrue(any(str(img.name) in r for r in eff["permissions"]["allow"]))

    def test_read_only_fails_closed_on_unsafe_user_settings_and_reserved_guard_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            unsafe_user = t / "unsafe.json"
            unsafe_user.write_text(
                json.dumps({"permissions": {"allow": ["command(*)"]}}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                agy_config.build_effective_settings(
                    "read-only",
                    t,
                    base_user_settings_path=unsafe_user,
                )

            always_proceed_user = t / "always_proceed.json"
            always_proceed_user.write_text(
                json.dumps({"toolPermission": "always-proceed"}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                agy_config.build_effective_settings(
                    "read-only",
                    t,
                    base_user_settings_path=always_proceed_user,
                )

            empty_user = t / "empty.json"
            empty_user.write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                agy_config.build_effective_settings(
                    "read-only",
                    t,
                    user_settings=json.dumps({"permissions": {"allow": ["command(bash)"]}}),
                    base_user_settings_path=empty_user,
                )
            with self.assertRaises(ValueError):
                agy_config.build_effective_settings(
                    "read-only",
                    t,
                    user_settings=json.dumps({"agentMode": "auto"}),
                    base_user_settings_path=empty_user,
                )
            for bad_key in core_common.RESERVED_GUARD_ENV_KEYS:
                with self.assertRaises(ValueError):
                    agy_config.build_effective_settings(
                        "workspace-write",
                        t,
                        user_settings=json.dumps({"env": {bad_key: "spoof"}}),
                        base_user_settings_path=empty_user,
                    )

    def test_build_command_uses_underlying_conversation_flag_and_rejects_fork_and_steer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            fake_bin = _write_fake_agy(t, "fake_agy.py", "raise SystemExit(0)")

            # Test all 4 wrapper resume session-id aliases map to underlying `--conversation`
            for flag in ("--conversation-id", "--conversation", "--session-id", "--thread-id"):
                rc, out, err = _run_main_captured(
                    [
                        "resume",
                        flag,
                        "conv-xyz-123",
                        "--cwd",
                        str(t),
                        "--agy-bin",
                        str(fake_bin),
                        "--prompt",
                        "continue",
                        "--dry-run",
                    ]
                )
                self.assertEqual(rc, 0, err)
                self.assertIn("--conversation conv-xyz-123", out)
                self.assertNotIn("--conversation-id conv-xyz-123", out)
                self.assertIn("--no-server", out)
                self.assertIn("--disable-slash-commands", out)
                self.assertIn("--mode accept-edits", out)
                self.assertIn("--sandbox", out)

            # fork must exit 2
            rc_fork, _, err_fork = _run_main_captured(["fork", "--conversation-id", "abc", "--cwd", str(t)])
            self.assertEqual(rc_fork, int(ExitCode.USAGE_OR_GUARD))
            self.assertIn("TUI-only", err_fork)

            # steer must exit 2
            rc_steer, _, err_steer = _run_main_captured(["steer", "--message", "pivot"])
            self.assertEqual(rc_steer, int(ExitCode.USAGE_OR_GUARD))
            self.assertIn("does not support mid-turn steer", err_steer)

    def test_hop1_antigravity_agent_blocks_self_call_unless_allow_nested(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            fake_bin = _write_fake_agy(t, "fake_agy.py", "raise SystemExit(0)")
            run_dir = t / "blocked_run"
            rc, _, err = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(t),
                    "--agy-bin",
                    str(fake_bin),
                    "--prompt",
                    "hi",
                    "--no-preflight",
                    "--run-dir",
                    str(run_dir),
                ],
                extra_env={"ANTIGRAVITY_AGENT": "1"},
            )
            self.assertEqual(rc, int(ExitCode.USAGE_OR_GUARD))
            self.assertIn("self-invocation", err)
            self.assertFalse(run_dir.exists())

            rc2, _, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(t),
                    "--agy-bin",
                    str(fake_bin),
                    "--prompt",
                    "hi",
                    "--allow-nested",
                    "--dry-run",
                ],
                extra_env={"ANTIGRAVITY_AGENT": "1"},
            )
            self.assertEqual(rc2, 0)


class AgyExecutionIntegrationTests(unittest.TestCase):
    def test_start_receipt_review_grounding_and_permission_denials(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            target = t / "sample.py"
            target.write_text("line1\nline2\nline3\n", encoding="utf-8")

            fake_bin = _write_fake_agy(
                t,
                "fake_agy_review.py",
                """import json, sys
receipt = {
    "mode": "adversarial",
    "verdict": "request_changes",
    "summary": "Found 1 real issue",
    "findings": [{
        "id": "F1",
        "severity": "high",
        "confidence": "high",
        "category": "security",
        "file": "sample.py",
        "line": 2,
        "end_line": 3,
        "title": "Demo finding",
        "evidence": "line 2",
        "impact": "bad",
        "suggested_fix": "fix it"
    }],
    "checked_files": ["sample.py"],
    "residual_risks": []
}
print(json.dumps({"event": "init", "conversation_id": "cid-rev-1", "init": {"cwd": ".", "model": "gemini-4-hydrogen-low", "permission_mode": "request-review", "tools": ["read_file"]}}), flush=True)
print(json.dumps({"event": "step_update", "step_update": {"conversation_id": "cid-rev-1", "step_index": 1, "state": "ERROR", "step_type": "tool", "tool_name": "write_file", "tool_info": {"name": "write_file", "error": {"type": "TOOL_ERROR", "message": "Permission denied for write_file(/tmp/x). Matches user-configured deny rule."}}}}), flush=True)
print(json.dumps({"event": "result", "result": {"conversation_id": "cid-rev-1", "status": "SUCCESS", "response": json.dumps(receipt), "structured_output": receipt, "num_turns": 1, "usage": {"input_tokens": 100, "output_tokens": 20, "thinking_tokens": 5, "cache_read_tokens": 10}}}), flush=True)
sys.stderr.write('agy: no output produced — a tool required the "command" permission that headless mode cannot prompt for, so it was auto-denied.\\n')
""",
            )
            run_dir = t / "run_review"
            rc, out, err = _run_main_captured(
                [
                    "start",
                    "--mode",
                    "read-only",
                    "--receipt",
                    "review",
                    "--cwd",
                    str(t),
                    "--agy-bin",
                    str(fake_bin),
                    "--prompt",
                    "review sample.py",
                    "--no-preflight",
                    "--run-dir",
                    str(run_dir),
                ]
            )
            self.assertEqual(rc, 0, err)
            self.assertIn("receipt_valid=True", out)
            self.assertIn("grounding_check: passed (1 finding(s))", out)
            self.assertIn("permission_denials: 2", out)
            meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["conversation_id"], "cid-rev-1")
            self.assertEqual(meta["session_id"], "cid-rev-1")
            self.assertEqual(len(meta["permission_denials"]), 2)
            self.assertEqual(meta["effective_settings_summary"]["agentMode"], "")

    def test_sigint_interrupt_maps_to_exit_5_only_when_wrapper_requested(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()

            # 1) Unrequested error with stderr "error: interrupted\n" MUST exit 1 (NOT 5!)
            fake_unreq = _write_fake_agy(
                t,
                "fake_agy_unreq.py",
                """import json, sys
print(json.dumps({"event": "init", "conversation_id": "cid-err-1", "init": {"cwd": ".", "tools": []}}), flush=True)
print(json.dumps({"event": "result", "result": {"conversation_id": "cid-err-1", "status": "ERROR", "response": "", "error": "interrupted"}}), flush=True)
sys.stderr.write("error: interrupted\\n")
raise SystemExit(1)
""",
            )
            run_err = t / "run_unreq"
            rc_err, _, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(t),
                    "--agy-bin",
                    str(fake_unreq),
                    "--prompt",
                    "fail",
                    "--no-preflight",
                    "--run-dir",
                    str(run_err),
                ]
            )
            self.assertEqual(rc_err, int(ExitCode.ERROR))

            # 2) Wrapper-requested interrupt via `interrupt` command triggers SIGINT/CTRL_BREAK -> exit 5!
            ready_file = t / "ready.flag"
            fake_sigint = _write_fake_agy(
                t,
                "fake_agy_sigint.py",
                f"""import json, pathlib, signal, sys, time
def on_int(signum, frame):
    print(json.dumps({{"event": "result", "result": {{"conversation_id": "cid-int-1", "status": "ERROR", "response": ""}}}}), flush=True)
    sys.stderr.write("error: interrupted\\n")
    sys.stderr.flush()
    raise SystemExit(1)
signal.signal(signal.SIGINT, on_int)
if hasattr(signal, "SIGBREAK"):
    signal.signal(signal.SIGBREAK, on_int)
print(json.dumps({{"event": "init", "conversation_id": "cid-int-1", "init": {{"cwd": ".", "tools": []}}}}), flush=True)
pathlib.Path({str(ready_file)!r}).write_text("ready")
for _ in range(300):
    time.sleep(0.1)
""",
            )
            run_int = t / "run_int"
            py_code = (
                "import sys; "
                f"sys.path[:0] = [{str(REPO_ROOT / 'core')!r}, {str(REPO_ROOT)!r}]; "
                "from providers.agy import adapter; "
                "raise SystemExit(adapter.main(sys.argv[1:]))"
            )
            worker_proc = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    py_code,
                    "start",
                    "--cwd",
                    str(t),
                    "--agy-bin",
                    str(fake_sigint),
                    "--prompt",
                    "long task",
                    "--no-preflight",
                    "--run-dir",
                    str(run_int),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=_clean_env(),
            )
            try:
                deadline = time.monotonic() + 10.0
                while not ready_file.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(ready_file.exists())
                time.sleep(0.2)

                int_proc = subprocess.run(
                    [sys.executable, "-c", py_code, "interrupt", "--run-dir", str(run_int)],
                    capture_output=True,
                    text=True,
                    env=_clean_env(),
                    timeout=15,
                )
                self.assertEqual(int_proc.returncode, 0, int_proc.stderr)
                self.assertIn("AGY INTERRUPT REQUESTED", int_proc.stdout)
                w_out, w_err = worker_proc.communicate(timeout=15.0)
                self.assertEqual(worker_proc.returncode, int(ExitCode.INTERRUPTED), f"out={w_out}\nerr={w_err}")
                meta_int = json.loads((run_int / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(meta_int["status"], "interrupted")
                self.assertEqual(meta_int["exit_code"], int(ExitCode.INTERRUPTED))
                if sys.platform == "win32":
                    self.assertNotEqual(meta_int["child_exit_code"], 0)
                else:
                    self.assertEqual(meta_int["child_exit_code"], 1)
                self.assertEqual(meta_int["conversation_id"], "cid-int-1")
            finally:
                if worker_proc.poll() is None:
                    worker_proc.kill()
                    try:
                        worker_proc.wait(timeout=5.0)
                    except subprocess.TimeoutExpired:
                        pass

    def test_ephemeral_cleanup_success_empty_id_and_failure_non_masking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            clean_log = t / "clean.log"
            fake_bin = _write_fake_agy(
                t,
                "fake_agy_eph.py",
                f"""import json, os, pathlib, sys
if len(sys.argv) >= 4 and sys.argv[1] == "conversations" and sys.argv[2] == "clean":
    pathlib.Path({str(clean_log)!r}).write_text(" ".join(sys.argv[1:]))
    if os.environ.get("FAIL_CLEAN") == "1":
        sys.stderr.write("cleanup failed\\n")
        raise SystemExit(1)
    raise SystemExit(0)
cid = os.environ.get("FAKE_CID", "cid-eph-1")
print(json.dumps({{"event": "init", "conversation_id": cid, "init": {{"cwd": ".", "tools": []}}}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": cid, "status": "SUCCESS", "response": "done"}}}}), flush=True)
""",
            )

            # Case 1: Normal ephemeral cleanup passes --yes <cid>
            r1 = t / "r1"
            rc1, _, err1 = _run_main_captured(
                [
                    "start",
                    "--ephemeral",
                    "--cwd",
                    str(t),
                    "--agy-bin",
                    str(fake_bin),
                    "--prompt",
                    "hi",
                    "--no-preflight",
                    "--run-dir",
                    str(r1),
                ],
                extra_env={"FAKE_CID": "cid-eph-1"},
            )
            self.assertEqual(rc1, 0, err1)
            self.assertEqual(clean_log.read_text(encoding="utf-8"), "conversations clean --yes cid-eph-1")
            self.assertTrue(json.loads((r1 / "meta.json").read_text())["ephemeral_cleanup_ok"])

            # Case 2: Empty conversation_id skips cleanup gracefully
            clean_log.unlink()
            r2 = t / "r2"
            rc2, _, _ = _run_main_captured(
                [
                    "start",
                    "--ephemeral",
                    "--cwd",
                    str(t),
                    "--agy-bin",
                    str(fake_bin),
                    "--prompt",
                    "hi",
                    "--no-preflight",
                    "--run-dir",
                    str(r2),
                ],
                extra_env={"FAKE_CID": ""},
            )
            self.assertEqual(rc2, 0)
            self.assertFalse(clean_log.exists())
            self.assertIsNone(json.loads((r2 / "meta.json").read_text())["ephemeral_cleanup_ok"])

            # Case 3: Cleanup failure NEVER masks primary exit 0
            r3 = t / "r3"
            rc3, _, _ = _run_main_captured(
                [
                    "start",
                    "--ephemeral",
                    "--cwd",
                    str(t),
                    "--agy-bin",
                    str(fake_bin),
                    "--prompt",
                    "hi",
                    "--no-preflight",
                    "--run-dir",
                    str(r3),
                ],
                extra_env={"FAKE_CID": "cid-eph-3", "FAIL_CLEAN": "1"},
            )
            self.assertEqual(rc3, 0)
            self.assertFalse(json.loads((r3 / "meta.json").read_text())["ephemeral_cleanup_ok"])

    def test_stream_backend_delivers_ndjson_stdin_and_worktree_isolates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            repo = t / "repo"
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "a@b.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "A"], check=True)
            (repo / "base.txt").write_text("base\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "base.txt"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, stdout=subprocess.DEVNULL)

            fake_stream = _write_fake_agy(
                t,
                "fake_agy_stream.py",
                """import json, pathlib, sys
raw = sys.stdin.readline().strip()
msg = json.loads(raw)
assert msg["event"] == "user"
pathlib.Path("wt_change.txt").write_text(msg["message"]["content"], encoding="utf-8")
print(json.dumps({"event": "init", "conversation_id": "cid-wt-1", "init": {"cwd": ".", "tools": []}}), flush=True)
print(json.dumps({"event": "result", "result": {"conversation_id": "cid-wt-1", "status": "SUCCESS", "response": "WT_DONE"}}), flush=True)
""",
            )
            run_dir = t / "run_wt"
            wt_root = t / "wts"
            rc, out, err = _run_main_captured(
                [
                    "start",
                    "--backend",
                    "stream",
                    "--worktree",
                    "--worktrees-root",
                    str(wt_root),
                    "--cwd",
                    str(repo),
                    "--agy-bin",
                    str(fake_stream),
                    "--prompt",
                    "STREAM_HELLO",
                    "--no-preflight",
                    "--run-dir",
                    str(run_dir),
                ]
            )
            self.assertEqual(rc, 0, err)
            self.assertIn("WT_DONE", out)
            self.assertFalse((repo / "wt_change.txt").exists())
            meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
            wt_path = Path(meta["worktree_path"])
            self.assertEqual((wt_path / "wt_change.txt").read_text(encoding="utf-8"), "STREAM_HELLO")


if __name__ == "__main__":
    unittest.main()
