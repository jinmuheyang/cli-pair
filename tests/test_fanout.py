"""Unit and end-to-end tests for unified `cli_pair.py fanout` and fanout ops."""

from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
for p in (
    str(REPO_ROOT / "orchestrator" / "cli_pair"),
    str(REPO_ROOT / "core"),
    str(REPO_ROOT),
    str(REPO_ROOT / "tests"),
):
    if p not in sys.path:
        sys.path.insert(0, p)

from _test_helpers import apply_isolated_home_env, write_python_cli  # noqa: E402
import cli_pair  # noqa: E402
import fanout  # noqa: E402
from pair_core import common as core_common  # noqa: E402
from pair_core.contract import ExitCode  # noqa: E402


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in core_common.RESERVED_GUARD_ENV_KEYS}
    env.pop("PYTHONPATH", None)
    for k in (
        "CLI_PAIR_HOME",
        "CLI_PAIR_RUNS_ROOT",
        "CLI_PAIR_WORKTREES_ROOT",
        "CLI_PAIR_PROGRESS",
        "CODEX_BIN",
        "CLAUDE_BIN",
        "AGY_BIN",
        "FANOUT_PAIR_RUNS_ROOT",
        "CODEX_PAIR_RUNS_ROOT",
        "CLAUDE_PAIR_RUNS_ROOT",
        "AGY_PAIR_RUNS_ROOT",
        "CODEX_HOME",
        "CLAUDE_CONFIG_DIR",
        "AGY_SETTINGS_PATH",
    ):
        env.pop(k, None)
    apply_isolated_home_env(env)
    if extra:
        env.update(extra)
    return env


def _write_fake_cli(path: Path, body: str) -> Path:
    return write_python_cli(path.parent, path.name, body, exact_posix_name=path.name)


def _fake_codex_script(
    *,
    report_text: str,
    exit_code: int = 0,
    stderr_text: str = "",
    sleep_seconds: float = 0.0,
    dump_env_path: Path | None = None,
    dump_argv_path: Path | None = None,
) -> str:
    return f"""
import json, os, sys, time
from pathlib import Path

if "--version" in sys.argv:
    print("codex 1.0.0-fake")
    raise SystemExit(0)

if {dump_env_path is not None}:
    Path({str(dump_env_path)!r}).write_text(
        json.dumps({{
            "PAIR_CALL_STACK": os.environ.get("PAIR_CALL_STACK"),
            "PAIR_ORIGIN_HOST": os.environ.get("PAIR_ORIGIN_HOST"),
            "ANTIGRAVITY_AGENT": os.environ.get("ANTIGRAVITY_AGENT"),
            "CLAUDECODE": os.environ.get("CLAUDECODE"),
            "CODEX_THREAD_ID": os.environ.get("CODEX_THREAD_ID"),
        }}),
        encoding="utf-8",
    )

if {dump_argv_path is not None}:
    Path({str(dump_argv_path)!r}).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")

_ = sys.stdin.read()
out_path = None
for idx, tok in enumerate(sys.argv):
    if tok == "-o" and idx + 1 < len(sys.argv):
        out_path = Path(sys.argv[idx + 1])

if {stderr_text!r}:
    sys.stderr.write({stderr_text!r} + "\\n")
    sys.stderr.flush()

print(json.dumps({{"type": "thread.started", "thread_id": "codex-thread-123"}}), flush=True)
print(json.dumps({{"type": "item.started", "item": {{"type": "command_execution", "command": "curl -H 'Authorization: Bearer supersecret999' https://example.com"}}}}), flush=True)
if {sleep_seconds!r} > 0:
    time.sleep({sleep_seconds!r})
if out_path is not None and {exit_code!r} == 0:
    out_path.write_text({report_text!r}, encoding="utf-8")
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 120, "output_tokens": 45}}}}), flush=True)
raise SystemExit({exit_code!r})
"""


def _fake_claude_script(
    *,
    report_text: str,
    structured_output: dict | None = None,
    exit_code: int = 0,
    stderr_text: str = "",
    sleep_seconds: float = 0.0,
    dump_env_path: Path | None = None,
    dump_argv_path: Path | None = None,
) -> str:
    return f"""
import json, os, sys, time
from pathlib import Path

if "--version" in sys.argv:
    print("claude 1.0.0-fake")
    raise SystemExit(0)

if {dump_env_path is not None}:
    Path({str(dump_env_path)!r}).write_text(
        json.dumps({{
            "PAIR_CALL_STACK": os.environ.get("PAIR_CALL_STACK"),
            "PAIR_ORIGIN_HOST": os.environ.get("PAIR_ORIGIN_HOST"),
            "ANTIGRAVITY_AGENT": os.environ.get("ANTIGRAVITY_AGENT"),
            "CLAUDECODE": os.environ.get("CLAUDECODE"),
        }}),
        encoding="utf-8",
    )

if {dump_argv_path is not None}:
    Path({str(dump_argv_path)!r}).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")

_ = sys.stdin.read()
if {stderr_text!r}:
    sys.stderr.write({stderr_text!r} + "\\n")
    sys.stderr.flush()

print(json.dumps({{"type": "system", "subtype": "init", "session_id": "claude-sess-456", "model": "opus"}}), flush=True)
print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "name": "Read", "input": {{"file_path": "app.py"}}}}]}}}}), flush=True)
if {sleep_seconds!r} > 0:
    time.sleep({sleep_seconds!r})
res_ev = {{
    "type": "result",
    "subtype": "success" if {exit_code!r} == 0 else "error",
    "is_error": {exit_code!r} != 0,
    "result": {report_text!r},
    "session_id": "claude-sess-456",
    "total_cost_usd": 0.0123,
    "usage": {{"input_tokens": 200, "output_tokens": 80}},
}}
if {structured_output is not None}:
    res_ev["structured_output"] = {structured_output!r}
print(json.dumps(res_ev), flush=True)
raise SystemExit({exit_code!r})
"""


class FanoutUnitTests(unittest.TestCase):
    def test_provider_resolution_auto_and_explicit_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            f_codex = _write_fake_cli(t / "codex", "raise SystemExit(0)")
            f_claude = _write_fake_cli(t / "claude", "raise SystemExit(0)")
            f_agy = _write_fake_cli(t / "agy", "raise SystemExit(0)")

            base_env = _clean_env(
                {
                    "CODEX_BIN": str(f_codex),
                    "CLAUDE_BIN": str(f_claude),
                    "AGY_BIN": str(f_agy),
                }
            )

            # Inside Antigravity, `auto` selects codex + claude in canonical order
            selected, meta = fanout.resolve_fanout_providers(
                "auto",
                cli_pair.PROVIDER_ADAPTERS,
                env={**base_env, "ANTIGRAVITY_AGENT": "1"},
            )
            self.assertEqual(selected, ["codex", "claude"])
            self.assertEqual(meta["excluded_host_or_stack"], ["agy"])

            # Inside Claude Code, `auto` selects codex + agy
            selected_cc, _ = fanout.resolve_fanout_providers(
                "auto",
                cli_pair.PROVIDER_ADAPTERS,
                env={**base_env, "CLAUDECODE": "1"},
            )
            self.assertEqual(selected_cc, ["codex", "agy"])

            # `auto` with only 1 available peer exits with ValueError (exit 2 in CLI)
            with mock.patch("providers.claude.adapter.find_claude_bin", side_effect=FileNotFoundError("no claude")):
                with mock.patch("providers.agy.adapter.find_agy_bin", side_effect=FileNotFoundError("no agy")):
                    with self.assertRaises(ValueError) as ctx:
                        fanout.resolve_fanout_providers(
                            "auto",
                            cli_pair.PROVIDER_ADAPTERS,
                            env={**base_env, "ANTIGRAVITY_AGENT": "1"},
                        )
                    self.assertIn("at least 2 available peer providers", str(ctx.exception))

            # Explicit single provider rejected
            with self.assertRaises(ValueError):
                fanout.resolve_fanout_providers("codex", cli_pair.PROVIDER_ADAPTERS, env=base_env)

            # Duplicate & unknown rejected
            with self.assertRaises(ValueError):
                fanout.resolve_fanout_providers("codex,codex", cli_pair.PROVIDER_ADAPTERS, env=base_env)
            with self.assertRaises(ValueError):
                fanout.resolve_fanout_providers("codex,grok", cli_pair.PROVIDER_ADAPTERS, env=base_env)

            # Explicit host without --allow-nested blocked by recursion guard
            with self.assertRaises(RuntimeError):
                fanout.resolve_fanout_providers(
                    "codex,agy",
                    cli_pair.PROVIDER_ADAPTERS,
                    allow_nested=False,
                    env={**base_env, "ANTIGRAVITY_AGENT": "1"},
                )

            # Explicit host WITH --allow-nested allowed
            selected_nested, _ = fanout.resolve_fanout_providers(
                "codex,agy",
                cli_pair.PROVIDER_ADAPTERS,
                allow_nested=True,
                env={**base_env, "ANTIGRAVITY_AGENT": "1"},
            )
            self.assertEqual(selected_nested, ["codex", "agy"])

            # PAIR_CALL_STACK depth check (depth=1 blocks hop 2, depth=2 allows non-cycle)
            nested_env = {
                **base_env,
                "PAIR_CALL_STACK": "agy:claude",
                "PAIR_ORIGIN_HOST": "agy",
                "PAIR_MAX_DEPTH": "1",
            }
            with self.assertRaises(RuntimeError):
                fanout.resolve_fanout_providers("codex,agy", cli_pair.PROVIDER_ADAPTERS, env=nested_env)

            nested_env_d2 = {**nested_env, "PAIR_MAX_DEPTH": "2"}
            with self.assertRaises(RuntimeError):
                fanout.resolve_fanout_providers("codex,claude", cli_pair.PROVIDER_ADAPTERS, env=nested_env_d2)

    def test_cli_validation_errors_and_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            f_codex = _write_fake_cli(t / "codex", "raise SystemExit(0)")
            f_claude = _write_fake_cli(t / "claude", "raise SystemExit(0)")
            f_agy = _write_fake_cli(t / "agy", "raise SystemExit(0)")
            img = t / "shot.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\n")

            env = _clean_env(
                {
                    "CODEX_BIN": str(f_codex),
                    "CLAUDE_BIN": str(f_claude),
                    "AGY_BIN": str(f_agy),
                    "ANTIGRAVITY_AGENT": "1",
                }
            )

            # Non-read-only mode rejected with exit 2 and valid JSON when --json is set
            out = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stdout(out):
                    rc = cli_pair.main(
                        ["fanout", "--cwd", str(t), "--mode", "workspace-write", "--prompt", "hi", "--json"]
                    )
            self.assertEqual(rc, int(ExitCode.USAGE_OR_GUARD))
            err_payload = json.loads(out.getvalue())
            self.assertEqual(err_payload["status"], "usage_error")
            self.assertEqual(err_payload["exit_code"], 2)

            # Non-review receipt rejected
            err = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stderr(err):
                    rc = cli_pair.main(
                        ["fanout", "--cwd", str(t), "--receipt", "task", "--prompt", "hi"]
                    )
            self.assertEqual(rc, int(ExitCode.USAGE_OR_GUARD))

            # Budget for codex rejected
            err2 = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stderr(err2):
                    rc = cli_pair.main(
                        [
                            "fanout",
                            "--cwd",
                            str(t),
                            "--provider-budget-usd",
                            "codex=2.0",
                            "--prompt",
                            "hi",
                        ]
                    )
            self.assertEqual(rc, int(ExitCode.USAGE_OR_GUARD))

            # Duplicate override rejected
            err3 = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stderr(err3):
                    rc = cli_pair.main(
                        [
                            "fanout",
                            "--cwd",
                            str(t),
                            "--provider-model",
                            "claude=opus",
                            "--provider-model",
                            "claude=sonnet",
                            "--prompt",
                            "hi",
                        ]
                    )
            self.assertEqual(rc, int(ExitCode.USAGE_OR_GUARD))

            # Unselected override rejected when --providers is explicit
            err4 = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stderr(err4):
                    rc = cli_pair.main(
                        [
                            "fanout",
                            "--cwd",
                            str(t),
                            "--providers",
                            "codex,claude",
                            "--provider-model",
                            "agy=gemini",
                            "--prompt",
                            "hi",
                        ]
                    )
            self.assertEqual(rc, int(ExitCode.USAGE_OR_GUARD))

            # Dry-run with --providers auto records ignored_overrides for auto-excluded agy,
            # forwards --image, --ephemeral, --skip-git-repo-check (codex only), and per-provider overrides
            out_dry = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stdout(out_dry):
                    rc = cli_pair.main(
                        [
                            "fanout",
                            "--cwd",
                            str(t),
                            "--providers",
                            "auto",
                            "--receipt",
                            "review",
                            "--provider-model",
                            "claude=opus",
                            "--provider-effort",
                            "claude=medium",
                            "--provider-budget-usd",
                            "claude=1.5",
                            "--provider-model",
                            "agy=ignored-when-host",
                            "--image",
                            str(img),
                            "--ephemeral",
                            "--skip-git-repo-check",
                            "--dry-run",
                            "--json",
                        ]
                    )
            self.assertEqual(rc, 0)
            dry_data = json.loads(out_dry.getvalue())
            self.assertEqual(dry_data["providers"], ["codex", "claude"])
            self.assertIn("--skip-git-repo-check", dry_data["commands"]["codex"])
            self.assertNotIn("--skip-git-repo-check", dry_data["commands"]["claude"])
            self.assertIn("--max-budget-usd", dry_data["commands"]["claude"])
            self.assertIn("--ephemeral", dry_data["commands"]["codex"])
            self.assertIn("--image", dry_data["commands"]["claude"])
            self.assertEqual(len(dry_data["ignored_overrides"]), 1)

    def test_inline_report_budget_water_filling(self) -> None:
        # Short report stays untruncated; long report gets slack
        alloc = fanout.allocate_inline_report_budgets(
            ["codex", "claude"],
            {"codex": 100, "claude": 900},
            total_budget=500,
        )
        self.assertEqual(alloc["codex"], 100)
        self.assertEqual(alloc["claude"], 400)
        self.assertLessEqual(sum(alloc.values()), 500)

        # Two long reports split evenly
        alloc2 = fanout.allocate_inline_report_budgets(
            ["codex", "claude"],
            {"codex": 5000, "claude": 5000},
            total_budget=1001,
        )
        self.assertEqual(alloc2["codex"], 501)
        self.assertEqual(alloc2["claude"], 500)
        self.assertEqual(sum(alloc2.values()), 1001)

        # Zero budget
        alloc3 = fanout.allocate_inline_report_budgets(
            ["codex", "claude"],
            {"codex": 100, "claude": 100},
            total_budget=0,
        )
        self.assertEqual(alloc3, {"codex": 0, "claude": 0})

    def test_review_comparison_location_overlap_non_chaining_and_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp).resolve()
            r_codex = {
                "mode": "adversarial",
                "verdict": "request_changes",
                "summary": "Found 2 issues",
                "findings": [
                    {
                        "id": "C-1",
                        "severity": "high",
                        "confidence": "high",
                        "category": "security",
                        "file": "./src/app.py",
                        "line": 10,
                        "end_line": 14,
                        "title": "Missing SSRF check",
                        "evidence": "lines 10-14",
                        "impact": "SSRF",
                        "suggested_fix": "Validate scheme",
                    },
                    {
                        "id": "C-2",
                        "severity": "low",
                        "confidence": "medium",
                        "category": "style",
                        "file": "src/app.py",
                        "line": 22,
                        "end_line": 22,
                        "title": "Unused variable",
                        "evidence": "line 22",
                        "impact": "noise",
                        "suggested_fix": "remove",
                    },
                    {
                        "id": "C-3",
                        "severity": "medium",
                        "confidence": "high",
                        "category": "docs",
                        "file": "README.md",
                        "line": None,
                        "end_line": None,
                        "title": "Missing section",
                        "evidence": "file-level",
                        "impact": "unclear",
                        "suggested_fix": "add docs",
                    },
                ],
                "checked_files": ["src/app.py", "README.md"],
                "residual_risks": ["Untested Windows path"],
            }
            r_claude = {
                "mode": "adversarial",
                "verdict": "request_changes",
                "summary": "Found overlapping bug + nearby line 17 + file-level doc issue",
                "findings": [
                    {
                        "id": "CL-1",
                        "severity": "critical",
                        "confidence": "high",
                        "category": "input-validation",
                        "file": str(cwd / "src" / "app.py"),
                        "line": 12,
                        "end_line": 17,
                        "title": "Unvalidated URL enables SSRF",
                        "evidence": "lines 12-17",
                        "impact": "SSRF",
                        "suggested_fix": "Restrict host",
                    },
                    {
                        # Line 20 is within ±3 of CL-1's end (17), but > 3 away from anchor (10..14)!
                        # Non-chaining anchor clustering MUST NOT merge line 20 into anchor 10..14!
                        "id": "CL-2",
                        "severity": "medium",
                        "confidence": "high",
                        "category": "logic",
                        "file": "src/app.py",
                        "line": 20,
                        "end_line": 20,
                        "title": "Off-by-one check",
                        "evidence": "line 20",
                        "impact": "wrong bound",
                        "suggested_fix": "use <=",
                    },
                    {
                        "id": "CL-3",
                        "severity": "low",
                        "confidence": "medium",
                        "category": "docs",
                        "file": "README.md",
                        "line": None,
                        "end_line": None,
                        "title": "Docs incomplete",
                        "evidence": "file-level",
                        "impact": "unclear",
                        "suggested_fix": "update",
                    },
                ],
                "checked_files": ["./src/app.py"],
                "residual_risks": [],
            }

            comp = fanout.build_review_comparison(
                ["codex", "claude"],
                {
                    "codex": {"receipt_valid": True, "receipt": r_codex, "grounding": {"warnings": []}},
                    "claude": {"receipt_valid": True, "receipt": r_claude, "grounding": {"warnings": ["CL-2: warn"]}},
                },
                cwd=cwd,
            )
            self.assertTrue(comp["all_receipts_valid"])
            self.assertEqual(comp["consensus_verdict"], "request_changes")
            # 2 multi-provider location overlaps (10-17, 20-22); 2 distinct file-level titles on README.md stay separate (F7)
            self.assertEqual(comp["multi_provider_clusters"], 2)
            self.assertEqual(comp["single_provider_clusters"], 2)
            # First cluster is highest severity multi-provider overlap on src/app.py:10-17
            c1 = comp["finding_clusters"][0]
            self.assertEqual(c1["file"], "src/app.py")
            self.assertEqual((c1["line"], c1["end_line"]), (10, 17))
            self.assertEqual(c1["match_basis"], "location_overlap")
            self.assertFalse(c1["exact_match"])
            self.assertEqual(c1["max_severity"], "critical")
            self.assertEqual(c1["providers"], ["codex", "claude"])
            # Non-chaining verified: line 20 did NOT chain into 10-17!
            app_clusters = [c for c in comp["finding_clusters"] if c["file"] == "src/app.py"]
            self.assertEqual(len(app_clusters), 2)
            self.assertEqual((app_clusters[0]["line"], app_clusters[0]["end_line"]), (10, 17))
            self.assertEqual((app_clusters[1]["line"], app_clusters[1]["end_line"]), (20, 22))
            readme_clusters = [c for c in comp["finding_clusters"] if c["file"] == "README.md"]
            self.assertEqual(len(readme_clusters), 2)
            self.assertTrue(all(c["match_basis"] == "file_level" and not c["is_multi_provider"] for c in readme_clusters))
            self.assertEqual(len(comp["grounding_warnings"]), 1)

            # Mixed verdicts -> needs_discussion (never auto-approve)
            r_claude_approve = dict(r_claude, verdict="approve")
            comp_mixed = fanout.build_review_comparison(
                ["codex", "claude"],
                {
                    "codex": {"receipt_valid": True, "receipt": r_codex},
                    "claude": {"receipt_valid": True, "receipt": r_claude_approve},
                },
                cwd=cwd,
            )
            self.assertEqual(comp_mixed["consensus_verdict"], "needs_discussion")

            # Partial valid (1 approve, 1 invalid) -> MUST NOT set consensus_verdict=approve
            comp_partial = fanout.build_review_comparison(
                ["codex", "claude"],
                {
                    "codex": {"receipt_valid": False, "receipt": None},
                    "claude": {"receipt_valid": True, "receipt": r_claude_approve},
                },
                cwd=cwd,
            )
            self.assertFalse(comp_partial["all_receipts_valid"])
            self.assertEqual(comp_partial["consensus_verdict"], "needs_discussion")

    def test_progress_mux_strict_byte_budget_in_compact_and_full_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            codex_dir = t / "members" / "codex"
            claude_dir = t / "members" / "claude"
            codex_dir.mkdir(parents=True)
            claude_dir.mkdir(parents=True)

            # Write many noisy + secret-bearing events for both providers
            codex_lines = [
                json.dumps({"type": "thread.started", "thread_id": "t-1"}),
                *[
                    json.dumps(
                        {
                            "type": "item.started",
                            "item": {
                                "type": "command_execution",
                                "command": f"curl -H 'Authorization: Bearer secret_{i}' https://user:pw@api.test/v1?api_key=sk-1234567890abcd",
                            },
                        }
                    )
                    for i in range(40)
                ],
            ]
            claude_lines = [
                json.dumps({"type": "system", "subtype": "init", "session_id": "s-1", "model": "opus"}),
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "content": [
                                {
                                    "type": "tool_use",
                                    "name": "CustomApi",
                                    "input": {
                                        "api_key": "FANOUT_JSON_API_SECRET",
                                        "password": "FANOUT_JSON_PASSWORD",
                                    },
                                }
                            ]
                        },
                    }
                ),
                *[
                    json.dumps(
                        {
                            "type": "assistant",
                            "message": {
                                "content": [
                                    {
                                        "type": "tool_use",
                                        "name": "Bash",
                                        "input": {"command": f"TOKEN=ghp_1234567890abcdef echo step {i}"},
                                    }
                                ]
                            },
                        }
                    )
                    for i in range(40)
                ],
            ]
            (codex_dir / "events.jsonl").write_text("\n".join(codex_lines) + "\n", encoding="utf-8")
            (claude_dir / "events.jsonl").write_text("\n".join(claude_lines) + "\n", encoding="utf-8")

            formatters = {
                "codex": cli_pair.PROVIDER_ADAPTERS["codex"].format_event_line,
                "claude": cli_pair.PROVIDER_ADAPTERS["claude"].format_event_line,
            }

            for mode, budget in (("compact", 600), ("full", 700), ("compact", 220)):
                buf = io.StringIO()
                mux = fanout.FanoutProgressMux(
                    providers=["codex", "claude"],
                    member_dirs={"codex": codex_dir, "claude": claude_dir},
                    event_formatters=formatters,
                    cwd=t,
                    fanout_dir=t,
                    progress_mode=mode,
                    max_bytes=budget,
                    stream=buf,
                    activity_interval=0.0,
                    poll_interval=0.02,
                )
                mux.start()
                time.sleep(0.08)
                mux.mark_member_done(
                    "codex",
                    member_ok=True,
                    logical_status="ok",
                    process_exit_code=0,
                    elapsed_seconds=1.2,
                )
                mux.mark_member_done(
                    "claude",
                    member_ok=True,
                    logical_status="ok",
                    process_exit_code=0,
                    elapsed_seconds=1.5,
                )
                mux.stop(status="ok", exit_code=0, ok_count=2, total_count=2)

                raw_out = buf.getvalue()
                raw_bytes = len(raw_out.encode("utf-8"))
                self.assertLessEqual(raw_bytes, budget, f"mode={mode} exceeded {budget}: {raw_bytes}")
                self.assertNotIn("secret_0", raw_out)
                self.assertNotIn("sk-1234567890abcd", raw_out)
                self.assertNotIn("ghp_1234567890abcdef", raw_out)
                self.assertNotIn("FANOUT_JSON_API_SECRET", raw_out)
                self.assertNotIn("FANOUT_JSON_PASSWORD", raw_out)
                self.assertIn("[fanout]", raw_out)
                self.assertIn("▸ start  fanout", raw_out)
                if mode == "full":
                    self.assertIn("∙ init   [codex] thread=t-1", raw_out)
                self.assertNotRegex(raw_out, r"[\u4e00-\u9fff\ufe0f\x1b]")

    def test_e2e_subprocess_review_fanout_and_recursion_passthrough(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            work_dir = t / "proj"
            work_dir.mkdir()
            (work_dir / "app.py").write_text("\n".join(f"line_{i} = {i}" for i in range(1, 41)) + "\n", encoding="utf-8")

            codex_env_dump = t / "codex_env.json"
            claude_env_dump = t / "claude_env.json"
            codex_argv_dump = t / "codex_argv.json"
            claude_argv_dump = t / "claude_argv.json"

            codex_receipt = {
                "mode": "standard",
                "verdict": "request_changes",
                "summary": "Codex found bug",
                "findings": [
                    {
                        "id": "CDX-1",
                        "severity": "high",
                        "confidence": "high",
                        "category": "bug",
                        "file": "app.py",
                        "line": 10,
                        "end_line": 12,
                        "title": "Null check missing",
                        "evidence": "line 10",
                        "impact": "crash",
                        "suggested_fix": "check None",
                    }
                ],
                "checked_files": ["app.py"],
                "residual_risks": [],
            }
            claude_receipt = {
                "mode": "standard",
                "verdict": "request_changes",
                "summary": "Claude found same region",
                "findings": [
                    {
                        "id": "CLD-1",
                        "severity": "high",
                        "confidence": "high",
                        "category": "safety",
                        "file": "app.py",
                        "line": 11,
                        "end_line": 13,
                        "title": "Unhandled None value",
                        "evidence": "line 11",
                        "impact": "TypeError",
                        "suggested_fix": "guard None",
                    }
                ],
                "checked_files": ["app.py"],
                "residual_risks": [],
            }

            f_codex = _write_fake_cli(
                t / "fake_codex.py",
                _fake_codex_script(
                    report_text=json.dumps(codex_receipt),
                    stderr_text="codex-cli-stderr-line",
                    dump_env_path=codex_env_dump,
                    dump_argv_path=codex_argv_dump,
                ),
            )
            f_claude = _write_fake_cli(
                t / "fake_claude.py",
                _fake_claude_script(
                    report_text=json.dumps(claude_receipt),
                    structured_output=claude_receipt,
                    stderr_text="claude-cli-stderr-line",
                    dump_env_path=claude_env_dump,
                    dump_argv_path=claude_argv_dump,
                ),
            )

            home_dir = t / "home"
            home_dir.mkdir()
            prompt_file = t / "prompt.md"
            prompt_file.write_text("Review app.py carefully.\n", encoding="utf-8")

            env = _clean_env(
                {
                    "HOME": str(home_dir),
                    "USERPROFILE": str(home_dir),
                    "CLI_PAIR_HOME": str(home_dir / ".cli-pair"),
                    "CODEX_BIN": str(f_codex),
                    "CLAUDE_BIN": str(f_claude),
                    "ANTIGRAVITY_AGENT": "1",
                }
            )

            cli_script = REPO_ROOT / "orchestrator" / "cli_pair" / "cli_pair.py"
            res = subprocess.run(
                [
                    sys.executable,
                    str(cli_script),
                    "fanout",
                    "--providers",
                    "codex,claude",
                    "--cwd",
                    str(work_dir),
                    "--prompt-file",
                    str(prompt_file),
                    "--receipt",
                    "review",
                    "--provider-model",
                    "claude=opus",
                    "--provider-effort",
                    "claude=medium",
                    "--skip-git-repo-check",
                    "--no-preflight",
                    "--json",
                ],
                cwd=str(work_dir),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")
            data = json.loads(res.stdout)
            self.assertEqual(data["status"], "ok")
            self.assertTrue(data["receipt_valid"])
            self.assertEqual(data["comparison"]["consensus_verdict"], "request_changes")
            self.assertEqual(data["comparison"]["multi_provider_clusters"], 1)
            self.assertNotIn("report_text", data["members"]["codex"])

            # Verify self-contained layout and distinct stderr.log vs wrapper.stderr.log
            fdir = Path(data["fanout_dir"])
            self.assertTrue((fdir / "meta.json").is_file())
            self.assertTrue((fdir / "comparison.json").is_file())
            self.assertTrue((fdir / "report.md").is_file())
            for prov in ("codex", "claude"):
                mdir = fdir / "members" / prov
                self.assertTrue((mdir / "meta.json").is_file())
                self.assertTrue((mdir / "stderr.log").is_file())
                self.assertTrue((mdir / "wrapper.stderr.log").is_file())
                self.assertTrue((mdir / "wrapper.stdout.log").is_file())
                self.assertIn(f"{prov}-cli-stderr-line", (mdir / "stderr.log").read_text(encoding="utf-8"))

            # Verify transparent recursion-guard passthrough yielded exact single-hop stack in underlying CLIs
            c_env = json.loads(codex_env_dump.read_text(encoding="utf-8"))
            self.assertEqual(c_env["PAIR_CALL_STACK"], "agy:codex")
            self.assertEqual(c_env["PAIR_ORIGIN_HOST"], "agy")
            self.assertIsNone(c_env["ANTIGRAVITY_AGENT"])
            cl_env = json.loads(claude_env_dump.read_text(encoding="utf-8"))
            self.assertEqual(cl_env["PAIR_CALL_STACK"], "agy:claude")
            self.assertEqual(cl_env["PAIR_ORIGIN_HOST"], "agy")
            self.assertIsNone(cl_env["ANTIGRAVITY_AGENT"])

            # Verify stderr progress redacted secret from fake codex command
            self.assertNotIn("supersecret999", res.stderr)
            self.assertIn("[fanout]", res.stderr)

            # Verify runs --all and prune --all see this fanout run atomically
            res_runs = subprocess.run(
                [sys.executable, str(cli_script), "runs", "--all", "--json"],
                cwd=str(work_dir),
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(res_runs.returncode, 0, res_runs.stderr)
            runs_json = json.loads(res_runs.stdout)
            self.assertEqual(len(runs_json["fanouts"]), 1)
            self.assertEqual(runs_json["fanouts"][0]["fanout_id"], data["fanout_id"])
            self.assertEqual(runs_json["runs"], [])  # children did not clutter provider roots!

            res_prune_dry = subprocess.run(
                [sys.executable, str(cli_script), "prune", "--all", "--days", "0", "--keep", "0", "--dry-run"],
                cwd=str(work_dir),
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(res_prune_dry.returncode, 0, res_prune_dry.stderr)
            self.assertIn(f"[fanout] {data['fanout_id']}", res_prune_dry.stdout)
            self.assertTrue(fdir.is_dir())

            res_prune_apply = subprocess.run(
                [sys.executable, str(cli_script), "prune", "--all", "--days", "0", "--keep", "0"],
                cwd=str(work_dir),
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(res_prune_apply.returncode, 0, res_prune_apply.stderr)
            self.assertFalse(fdir.exists())

    def test_e2e_invalid_receipt_and_partial_failure_and_sigint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            work_dir = t / "proj"
            work_dir.mkdir()
            home_dir = t / "home"
            home_dir.mkdir()

            valid_receipt = {
                "mode": "standard",
                "verdict": "approve",
                "summary": "All good",
                "findings": [],
                "checked_files": [],
                "residual_risks": [],
            }
            # Codex returns non-JSON text (process_exit_code=0, receipt_valid=False!)
            f_codex_bad_receipt = _write_fake_cli(
                t / "fake_codex_bad.py",
                _fake_codex_script(report_text="not valid json at all"),
            )
            f_claude_ok = _write_fake_cli(
                t / "fake_claude_ok.py",
                _fake_claude_script(report_text=json.dumps(valid_receipt), structured_output=valid_receipt),
            )
            env = _clean_env(
                {
                    "HOME": str(home_dir),
                    "USERPROFILE": str(home_dir),
                    "CLI_PAIR_HOME": str(home_dir / ".cli-pair"),
                    "CODEX_BIN": str(f_codex_bad_receipt),
                    "CLAUDE_BIN": str(f_claude_ok),
                }
            )

            cli_script = REPO_ROOT / "orchestrator" / "cli_pair" / "cli_pair.py"
            res = subprocess.run(
                [
                    sys.executable,
                    str(cli_script),
                    "fanout",
                    "--providers",
                    "codex,claude",
                    "--cwd",
                    str(work_dir),
                    "--prompt",
                    "Check repo",
                    "--receipt",
                    "review",
                    "--skip-git-repo-check",
                    "--no-preflight",
                    "--json",
                ],
                cwd=str(work_dir),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            # Even though both child wrapper processes exited 0, invalid receipt MUST return exit 1
            self.assertEqual(res.returncode, int(ExitCode.ERROR), res.stderr)
            payload = json.loads(res.stdout)
            self.assertEqual(payload["status"], "partial_failure")
            self.assertEqual(payload["members"]["codex"]["process_exit_code"], 0)
            self.assertEqual(payload["members"]["codex"]["logical_status"], "receipt_invalid")
            self.assertFalse(payload["members"]["codex"]["member_ok"])
            self.assertTrue(payload["members"]["claude"]["member_ok"])
            self.assertEqual(payload["comparison"]["consensus_verdict"], "needs_discussion")

            # SIGINT graceful cancellation -> exits 5 and writes fanout meta.json
            if sys.platform != "win32":
                f_codex_slow = _write_fake_cli(
                    t / "fake_codex_slow.py",
                    _fake_codex_script(report_text="slow", sleep_seconds=15.0),
                )
                f_claude_slow = _write_fake_cli(
                    t / "fake_claude_slow.py",
                    _fake_claude_script(report_text="slow", sleep_seconds=15.0),
                )
                slow_env = {**env, "CODEX_BIN": str(f_codex_slow), "CLAUDE_BIN": str(f_claude_slow)}
                sig_run_dir = t / "sigint_run"
                proc = subprocess.Popen(
                    [
                        sys.executable,
                        str(cli_script),
                        "fanout",
                        "--providers",
                        "codex,claude",
                        "--cwd",
                        str(work_dir),
                        "--prompt",
                        "slow run",
                        "--run-dir",
                        str(sig_run_dir),
                        "--skip-git-repo-check",
                        "--no-preflight",
                        "--progress",
                        "off",
                    ],
                    cwd=str(work_dir),
                    env=slow_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not (sig_run_dir / "live.json").is_file():
                    time.sleep(0.05)
                time.sleep(0.4)
                proc.send_signal(signal.SIGINT)
                out_s, err_s = proc.communicate(timeout=15)
                self.assertEqual(proc.returncode, int(ExitCode.INTERRUPTED), f"out={out_s}\nerr={err_s}")
                meta = json.loads((sig_run_dir / "meta.json").read_text(encoding="utf-8"))
                self.assertTrue(meta["cancelled"])
                self.assertEqual(meta["status"], "interrupted")

    def test_aggregate_outcome_all_failure_codes_and_active_member_prune_guard(self) -> None:
        # All network errors -> 3
        st, rc = fanout.aggregate_fanout_outcome(
            ["codex", "claude"],
            {
                "codex": {"member_ok": False, "process_exit_code": 3, "logical_status": "network_error"},
                "claude": {"member_ok": False, "process_exit_code": 3, "logical_status": "network_error"},
            },
            receipt_preset=None,
        )
        self.assertEqual((st, rc), ("network_error", 3))

        # All desktop lock -> 4
        st4, rc4 = fanout.aggregate_fanout_outcome(
            ["codex", "claude"],
            {
                "codex": {"member_ok": False, "process_exit_code": 4, "logical_status": "locked_by_desktop"},
                "claude": {"member_ok": False, "process_exit_code": 4, "logical_status": "locked_by_desktop"},
            },
            receipt_preset=None,
        )
        self.assertEqual((st4, rc4), ("locked_by_desktop", 4))

        # All usage errors -> 2
        st2, rc2 = fanout.aggregate_fanout_outcome(
            ["codex", "claude"],
            {
                "codex": {"member_ok": False, "process_exit_code": 2, "logical_status": "usage_error"},
                "claude": {"member_ok": False, "process_exit_code": 2, "logical_status": "usage_error"},
            },
            receipt_preset=None,
        )
        self.assertEqual((st2, rc2), ("usage_error", 2))

        # Active member PID blocks prune even if parent meta.json was written
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            fdir = root / "20200101-000000-aaaaaaaa"
            mdir = fdir / "members" / "codex"
            mdir.mkdir(parents=True)
            (fdir / "meta.json").write_text(json.dumps({"fanout_id": fdir.name, "status": "ok"}), encoding="utf-8")
            (mdir / "live.json").write_text(json.dumps({"wrapper_pid": os.getpid()}), encoding="utf-8")
            res = fanout._prune_fanout_root(root, days=0, keep=0, dry_run=False)
            self.assertEqual(res["skipped_active"], 1)
            self.assertEqual(res["removed"], [])
            self.assertTrue(fdir.is_dir())

            # Surviving child_pid (with dead wrapper_pid and timeout meta.json) also blocks prune (F-002)
            fdir2 = root / "20200101-000000-bbbbbbbb"
            mdir2 = fdir2 / "members" / "agy"
            mdir2.mkdir(parents=True)
            (fdir2 / "meta.json").write_text(json.dumps({"fanout_id": fdir2.name, "status": "error"}), encoding="utf-8")
            (mdir2 / "meta.json").write_text(json.dumps({"status": "network_error"}), encoding="utf-8")
            (mdir2 / "live.json").write_text(
                json.dumps({"wrapper_pid": 999999, "child_pid": os.getpid()}),
                encoding="utf-8",
            )
            self.assertTrue(fanout._is_fanout_run_active(fdir2))

    def test_review_audit_regressions(self) -> None:
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            f_codex = _write_fake_cli(t / "codex", "raise SystemExit(0)")
            f_claude = _write_fake_cli(t / "claude", "raise SystemExit(0)")
            env = _clean_env(
                {
                    "HOME": str(t / "home"),
                    "USERPROFILE": str(t / "home"),
                    "CLI_PAIR_HOME": str(t / "home" / ".cli-pair"),
                    "CODEX_BIN": str(f_codex),
                    "CLAUDE_BIN": str(f_claude),
                }
            )
            (t / "home").mkdir()

            # 1. F-003 / F5: argparse error honors --json envelope
            out_arg = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stdout(out_arg):
                    rc = cli_pair.main(
                        ["fanout", "--cwd", str(t), "--progress", "bogus", "--json"]
                    )
            self.assertEqual(rc, int(ExitCode.USAGE_OR_GUARD))
            arg_err = json.loads(out_arg.getvalue())
            self.assertEqual(arg_err["status"], "usage_error")
            self.assertEqual(arg_err["exit_code"], 2)

            # 2. F1: reused non-empty --run-dir rejected fail-closed
            dirty_dir = t / "dirty_run"
            dirty_dir.mkdir()
            (dirty_dir / "meta.json").write_text('{"stale": true}\n', encoding="utf-8")
            out_dirty = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stdout(out_dirty):
                    rc_dirty = cli_pair.main(
                        [
                            "fanout",
                            "--providers",
                            "codex,claude",
                            "--cwd",
                            str(t),
                            "--prompt",
                            "hi",
                            "--run-dir",
                            str(dirty_dir),
                            "--json",
                        ]
                    )
            self.assertEqual(rc_dirty, int(ExitCode.USAGE_OR_GUARD))
            self.assertIn("not empty", json.loads(out_dirty.getvalue())["error"])

            # 3. F-001 / F4: Popen failure stops mux worker thread and persists error meta.json + JSON envelope
            popen_dir = t / "popen_fail_run"
            out_popen = io.StringIO()
            err_popen = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with mock.patch.object(fanout.subprocess, "Popen", side_effect=OSError("spawn boom")):
                    with contextlib.redirect_stdout(out_popen), contextlib.redirect_stderr(err_popen):
                        rc_popen = cli_pair.main(
                            [
                                "fanout",
                                "--providers",
                                "codex,claude",
                                "--cwd",
                                str(t),
                                "--prompt",
                                "hi",
                                "--run-dir",
                                str(popen_dir),
                                "--json",
                            ]
                        )
            self.assertEqual(rc_popen, int(ExitCode.ERROR))
            popen_payload = json.loads(out_popen.getvalue())
            self.assertEqual(popen_payload["status"], "error")
            self.assertTrue((popen_dir / "meta.json").is_file())
            leaked = [th for th in threading.enumerate() if th.name == "cli-pair-fanout-progress" and th.is_alive()]
            self.assertEqual(leaked, [], "FanoutProgressMux worker thread leaked after Popen failure")

            # 4. F-004 & F6: grounding key propagation (grounding / grounding_result) & corrupt receipt.json demotion
            mdir_codex = t / "m_codex"
            mdir_agy = t / "m_agy"
            mdir_codex.mkdir()
            mdir_agy.mkdir()
            (mdir_codex / "receipt.json").write_text("{corrupt json", encoding="utf-8")
            (mdir_codex / "meta.json").write_text(
                json.dumps(
                    {
                        "status": "ok",
                        "receipt_valid": True,
                        "receipt_path": str(mdir_codex / "receipt.json"),
                        "grounding": {"checked_findings": 1, "warnings": ["w-codex"]},
                    }
                ),
                encoding="utf-8",
            )
            res_c = fanout._collect_member_result(
                provider="codex",
                member_dir=mdir_codex,
                adapter_mod=cli_pair.PROVIDER_ADAPTERS["codex"],
                entrypoint=REPO_ROOT / "orchestrator" / "cli_pair" / "cli_pair.py",
                cwd=t,
                process_exit_code=0,
                elapsed_seconds=1.0,
                receipt_preset="review",
                ephemeral=False,
                watchdog_timed_out=False,
                interrupted=False,
            )
            self.assertFalse(res_c["member_ok"])
            self.assertFalse(res_c["receipt_valid"])
            self.assertEqual(res_c["logical_status"], "receipt_invalid")
            self.assertEqual(res_c["grounding"]["warnings"], ["w-codex"])

            (mdir_agy / "meta.json").write_text(
                json.dumps(
                    {
                        "status": "ok",
                        "grounding_result": {"checked_findings": 2, "warnings": ["w-agy"]},
                    }
                ),
                encoding="utf-8",
            )
            res_a = fanout._collect_member_result(
                provider="agy",
                member_dir=mdir_agy,
                adapter_mod=cli_pair.PROVIDER_ADAPTERS["agy"],
                entrypoint=REPO_ROOT / "orchestrator" / "cli_pair" / "cli_pair.py",
                cwd=t,
                process_exit_code=0,
                elapsed_seconds=1.0,
                receipt_preset=None,
                ephemeral=False,
                watchdog_timed_out=False,
                interrupted=False,
            )
            self.assertEqual(res_a["grounding"]["warnings"], ["w-agy"])

            # 5. F-005: cross-platform path & `..` normalization
            self.assertEqual(
                fanout._normalize_finding_file("./src/../src/app.py", cwd=t, repo_root=t),
                "src/app.py",
            )
            self.assertEqual(
                fanout._normalize_finding_file(r"C:\repo\src\..\src\app.py", cwd=Path("C:/repo"), repo_root=None),
                "src/app.py",
            )

            # 6. F3 & F-006: small progress budget (500B, 3 providers) does NOT starve member lines & redacts header paths
            secret_cwd = t / "proj" / "sk-1234567890abcdef"
            secret_cwd.mkdir(parents=True)
            m_dirs = {}
            for prov in ("codex", "claude", "agy"):
                md = secret_cwd / "members" / prov
                md.mkdir(parents=True)
                m_dirs[prov] = md
            (m_dirs["codex"] / "events.jsonl").write_text(
                json.dumps({"type": "thread.started", "thread_id": "t-small"}) + "\n",
                encoding="utf-8",
            )
            (m_dirs["claude"] / "events.jsonl").write_text(
                json.dumps({"type": "system", "subtype": "init", "session_id": "s-small"}) + "\n",
                encoding="utf-8",
            )
            buf_small = io.StringIO()
            mux_small = fanout.FanoutProgressMux(
                providers=["codex", "claude", "agy"],
                member_dirs=m_dirs,
                event_formatters={p: cli_pair.PROVIDER_ADAPTERS[p].format_event_line for p in ("codex", "claude", "agy")},
                cwd=secret_cwd,
                fanout_dir=secret_cwd,
                progress_mode="compact",
                max_bytes=500,
                stream=buf_small,
                poll_interval=0.02,
            )
            mux_small.start()
            time.sleep(0.08)
            mux_small.stop(status="ok", exit_code=0, ok_count=3, total_count=3)
            small_out = buf_small.getvalue()
            self.assertLessEqual(len(small_out.encode("utf-8")), 500)
            self.assertNotIn("sk-1234567890abcdef", small_out)
            self.assertTrue(
                "[codex]" in small_out or "[claude]" in small_out,
                f"Small 500B budget starved all per-member lines:\n{small_out}",
            )

            # 7. F-008 / F2: `runs --all --limit 2` enforces a true combined cap across provider + fanout runs
            runs_parent = t / "combined_runs"
            for sub, ts in (
                ("codex/20261229-010000-111111", 100.0),
                ("claude/20261229-020000-222222", 200.0),
                ("fanout/20261229-030000-333333", 300.0),
                ("fanout/20261229-040000-444444", 400.0),
            ):
                d = runs_parent / sub
                d.mkdir(parents=True)
                (d / "live.json").write_text(json.dumps({"started_at": ts}), encoding="utf-8")
                if sub.startswith("fanout/"):
                    (d / "meta.json").write_text(
                        json.dumps({"fanout_id": d.name, "status": "ok", "providers": ["codex", "claude"]}),
                        encoding="utf-8",
                    )
                else:
                    prov = sub.split("/", 1)[0]
                    (d / "meta.json").write_text(
                        json.dumps({"provider": prov, "status": "ok", "action": "start"}),
                        encoding="utf-8",
                    )
            out_lim = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stdout(out_lim):
                    rc_lim = cli_pair.main(
                        ["runs", "--all", "--runs-root", str(runs_parent), "--limit", "2", "--json"]
                    )
            self.assertEqual(rc_lim, 0)
            lim_data = json.loads(out_lim.getvalue())
            self.assertEqual(len(lim_data["runs"]) + len(lim_data["fanouts"]), 2)
            self.assertEqual([f["name"] for f in lim_data["fanouts"]], ["20261229-040000-444444", "20261229-030000-333333"])


if __name__ == "__main__":
    unittest.main()
