"""Unit tests for provider-neutral `core/pair_core` modules."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_DIR = REPO_ROOT / "core"
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

from pair_core import common, contract, git_ops, ops, receipts  # noqa: E402


def _clean_guard_env(overrides: dict[str, str] | None = None) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if k not in common.RESERVED_GUARD_ENV_KEYS}
    if overrides:
        base.update(overrides)
    return base


def _make_dummy_ops_config(provider: str) -> ops.ProviderOpsConfig:
    return ops.ProviderOpsConfig(
        provider=provider,
        display_name=provider.capitalize(),
        entrypoint_name=f"{provider}_run.py",
        default_backend="print",
        steerable_backend="stream" if provider != "agy" else None,
        supports_mid_turn_steer=provider != "agy",
        supports_interrupt=True,
        session_key="thread_id" if provider == "codex" else ("conversation_id" if provider == "agy" else "session_id"),
        source_session_key="source_thread_id" if provider == "codex" else "source_session_id",
        extract_session_id=lambda obj: obj.get("session_id") if isinstance(obj, dict) else None,
        format_event_line=lambda obj, ts: (None, None),
        normalize_usage_totals=lambda usage, cost=None: usage if isinstance(usage, dict) else None,
    )


class ContractAndMetaTests(unittest.TestCase):
    def test_exit_code_mapping_is_canonical(self) -> None:
        self.assertEqual(contract.status_to_exit_code("ok"), int(contract.ExitCode.OK))
        self.assertEqual(contract.status_to_exit_code("network_error"), int(contract.ExitCode.NETWORK_ERROR))
        self.assertEqual(contract.status_to_exit_code("locked_by_desktop"), int(contract.ExitCode.LOCKED_BY_DESKTOP))
        self.assertEqual(contract.status_to_exit_code("interrupted"), int(contract.ExitCode.INTERRUPTED))
        self.assertEqual(contract.status_to_exit_code("error"), int(contract.ExitCode.ERROR))
        self.assertEqual(contract.status_to_exit_code("timeout"), int(contract.ExitCode.ERROR))
        self.assertEqual(contract.status_to_exit_code("idle_timeout"), int(contract.ExitCode.ERROR))

    def test_normalize_meta_fields_backfills_canonical_keys(self) -> None:
        raw = {"thread_id": "tid-1", "source_thread_id": "tid-0", "status": "ok"}
        norm = contract.normalize_meta_fields(raw, provider="codex")
        self.assertEqual(norm["provider"], "codex")
        self.assertEqual(norm["session_id"], "tid-1")
        self.assertEqual(norm["source_session_id"], "tid-0")
        self.assertEqual(norm["thread_id"], "tid-1")
        self.assertEqual(norm["permission_denials"], [])
        self.assertFalse(norm["sandbox_degraded"])
        self.assertIsNone(norm["ephemeral_cleanup_ok"])


class StateRootResolutionTests(unittest.TestCase):
    def test_five_level_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            explicit = t / "explicit"
            prov_env = t / "prov_env"
            unified_env = t / "unified_env"
            home_env = t / "cli_home"

            full_env = {
                "CODEX_PAIR_RUNS_ROOT": str(prov_env),
                "CLI_PAIR_RUNS_ROOT": str(unified_env),
                "CLI_PAIR_HOME": str(home_env),
            }
            # Level 1: explicit flag
            self.assertEqual(
                common.resolve_provider_runs_root("codex", explicit=explicit, env=full_env),
                explicit,
            )
            # Level 2: provider-specific env
            self.assertEqual(
                common.resolve_provider_runs_root("codex", env=full_env),
                prov_env,
            )
            # Level 3: unified CLI_PAIR_RUNS_ROOT -> <root>/<provider>
            env3 = {"CLI_PAIR_RUNS_ROOT": str(unified_env), "CLI_PAIR_HOME": str(home_env)}
            self.assertEqual(
                common.resolve_provider_runs_root("claude", env=env3),
                unified_env / "claude",
            )
            # Level 4: CLI_PAIR_HOME -> <home>/worktrees/<provider>
            env4 = {"CLI_PAIR_HOME": str(home_env)}
            self.assertEqual(
                common.resolve_provider_worktrees_root("agy", env=env4),
                home_env / "worktrees" / "agy",
            )
            # Level 5: default ~/.cli-pair/{runs,worktrees}/<provider>
            default_runs = common.resolve_provider_runs_root("codex", env={})
            self.assertEqual(default_runs, (Path.home() / ".cli-pair" / "runs" / "codex").resolve())

    def test_non_empty_legacy_root_detection_is_non_destructive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp).resolve()
            legacy_codex = fake_home / ".gemini" / "codex-pair-runs"
            legacy_codex.mkdir(parents=True)
            (legacy_codex / "20260101-000000-abcdef").mkdir()
            with mock.patch.object(Path, "home", return_value=fake_home):
                found = common.find_non_empty_legacy_root("codex", "runs", active_root=fake_home / ".cli-pair" / "runs" / "codex")
                self.assertEqual(found, legacy_codex)
                # Not reported if active_root IS the legacy root
                self.assertIsNone(common.find_non_empty_legacy_root("codex", "runs", active_root=legacy_codex))
                # Legacy directory remains untouched on disk
                self.assertTrue((legacy_codex / "20260101-000000-abcdef").is_dir())

            # PermissionError when probing a restricted ~/.gemini dir fails open (returns None)
            with mock.patch.object(common, "legacy_provider_root", side_effect=PermissionError("EPERM")):
                self.assertIsNone(common.find_non_empty_legacy_root("codex", "runs"))


class RecursionAndHostDetectionTests(unittest.TestCase):
    def test_hop1_host_detection_precedence_and_self_call_block(self) -> None:
        self.assertEqual(common.detect_host_provider({"ANTIGRAVITY_AGENT": "1", "CLAUDECODE": "1"}), "agy")
        self.assertEqual(common.detect_host_provider({"CLAUDECODE": "1", "CODEX_SHELL": "1"}), "claude")
        self.assertEqual(common.detect_host_provider({"CODEX_THREAD_ID": "abc"}), "codex")
        self.assertIsNone(common.detect_host_provider({}))

        # Self-call blocked on hop 1
        with self.assertRaises(RuntimeError):
            common.check_recursion_guard("agy", env=_clean_guard_env({"ANTIGRAVITY_AGENT": "1"}))
        with self.assertRaises(RuntimeError):
            common.check_recursion_guard("claude", env=_clean_guard_env({"CLAUDECODE": "1"}))
        with self.assertRaises(RuntimeError):
            common.check_recursion_guard("codex", env=_clean_guard_env({"CODEX_SHELL": "1"}))

        # Allowed with --allow-nested
        self.assertEqual(
            common.check_recursion_guard("agy", allow_nested=True, env=_clean_guard_env({"ANTIGRAVITY_AGENT": "1"})),
            ["agy", "agy"],
        )

        # Cross-provider hop 1 succeeds and seeds detected origin
        stack = common.check_recursion_guard("codex", env=_clean_guard_env({"ANTIGRAVITY_AGENT": "1"}))
        self.assertEqual(stack, ["agy", "codex"])

    def test_build_child_env_scrubs_all_host_markers_and_tracks_origin(self) -> None:
        parent_env = _clean_guard_env(
            {
                "ANTIGRAVITY_AGENT": "1",
                "CLAUDECODE": "1",
                "CODEX_THREAD_ID": "t1",
                "CODEX_SHELL": "1",
                "KEEP_ME": "yes",
            }
        )
        stack = common.check_recursion_guard("codex", env=parent_env)
        child_env = common.build_child_env(stack, env=parent_env)

        for key in common.HOST_MARKER_ENV_KEYS:
            self.assertNotIn(key, child_env)
        self.assertEqual(child_env["KEEP_ME"], "yes")
        self.assertEqual(child_env["PAIR_CALL_STACK"], "agy:codex")
        self.assertEqual(child_env["PAIR_ORIGIN_HOST"], "agy")

        # Hop 2 blocked under default PAIR_MAX_DEPTH=1
        with self.assertRaises(RuntimeError):
            common.check_recursion_guard("claude", env=child_env)

        # Hop 2 with PAIR_MAX_DEPTH=2 allows agy -> codex -> claude, still blocks agy -> codex -> agy!
        child_env_depth2 = {**child_env, "PAIR_MAX_DEPTH": "2"}
        self.assertEqual(
            common.check_recursion_guard("claude", env=child_env_depth2),
            ["agy", "codex", "claude"],
        )
        with self.assertRaises(RuntimeError):
            common.check_recursion_guard("agy", env=child_env_depth2)

        # Crafted pre-existing PAIR_ORIGIN_HOST with empty PAIR_CALL_STACK must be stripped on hop 1
        crafted_env = _clean_guard_env({"PAIR_ORIGIN_HOST": "codex"})
        s1 = common.check_recursion_guard("codex", env=crafted_env)
        c1 = common.build_child_env(s1, env=crafted_env)
        self.assertNotIn("PAIR_ORIGIN_HOST", c1)
        with self.assertRaises(RuntimeError):
            common.check_recursion_guard("claude", env=c1)


class ReceiptsAndGitOpsTests(unittest.TestCase):
    def test_schema_resolution_and_numeric_bounds(self) -> None:
        schema_path, schema_obj = receipts.resolve_output_schema("review", None)
        assert schema_path is not None and schema_obj is not None
        self.assertEqual(schema_obj["title"], "PairReviewReceipt")
        errs = receipts.validate_json_schema(
            {"score": 11},
            {"type": "object", "properties": {"score": {"type": "integer", "minimum": 0, "maximum": 10}}},
        )
        self.assertTrue(any("maximum" in e for e in errs))

    def test_worktree_lifecycle_and_cross_provider_ops_all(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            repo = t / "repo"
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            (repo / "a.txt").write_text("hello\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, stdout=subprocess.DEVNULL)

            wt_root = t / "worktrees"
            info = git_ops.create_managed_worktree(repo, wt_root, "20261229-010101-abcdef")
            wt_path = Path(info["worktree_path"])
            self.assertTrue(wt_path.is_dir())
            self.assertTrue(git_ops.git_worktree_is_clean(wt_path, info["worktree_head"]))
            (wt_path / "a.txt").write_text("changed\n", encoding="utf-8")
            self.assertFalse(git_ops.git_worktree_is_clean(wt_path, info["worktree_head"]))
            self.assertTrue(git_ops.remove_managed_worktree(repo, wt_path, force=True))
            self.assertFalse(wt_path.exists())

            # Test --all per-provider root resolution and explicit root printing
            runs_codex = t / "custom_codex_runs"
            runs_claude = t / "unified_home" / "runs" / "claude"
            (runs_codex / "20261229-010101-aaaaaa").mkdir(parents=True)
            (runs_codex / "20261229-010101-aaaaaa" / "meta.json").write_text(
                json.dumps({"provider": "codex", "status": "ok", "action": "start", "backend": "exec", "thread_id": "t1"}),
                encoding="utf-8",
            )
            (runs_claude / "20261229-020202-bbbbbb").mkdir(parents=True)
            (runs_claude / "20261229-020202-bbbbbb" / "meta.json").write_text(
                json.dumps({"provider": "claude", "status": "ok", "action": "start", "backend": "print", "session_id": "s1"}),
                encoding="utf-8",
            )

            cfgs = {p: _make_dummy_ops_config(p) for p in ("codex", "claude", "agy")}
            iso_home = t / "iso_home"
            iso_home.mkdir()
            with mock.patch.dict(
                os.environ,
                {
                    "HOME": str(iso_home),
                    "USERPROFILE": str(iso_home),
                    "CODEX_PAIR_RUNS_ROOT": str(runs_codex),
                    "CLI_PAIR_HOME": str(t / "unified_home"),
                },
                clear=False,
            ):
                os.environ.pop("CLAUDE_PAIR_RUNS_ROOT", None)
                os.environ.pop("AGY_PAIR_RUNS_ROOT", None)
                os.environ.pop("CLI_PAIR_RUNS_ROOT", None)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = ops.run_runs_all(
                        argparse.Namespace(runs_root=None, active=False, limit=20, json=False),
                        cfgs,
                    )
                self.assertEqual(rc, 0)
                out = buf.getvalue()
                self.assertIn(f"root[codex]: {runs_codex}", out)
                self.assertIn(f"root[claude]: {runs_claude}", out)
                self.assertIn("20261229-010101-aaaaaa", out)
                self.assertIn("20261229-020202-bbbbbb", out)

                # Test steer rejected cleanly with exit 2 for non-steerable provider (agy)
                buf_err = io.StringIO()
                with contextlib.redirect_stderr(buf_err):
                    rc_steer = ops.run_steer(
                        argparse.Namespace(runs_root=str(runs_claude), run_dir=None, message="hi", message_file=None, image=None),
                        cfgs["agy"],
                    )
                self.assertEqual(rc_steer, int(contract.ExitCode.USAGE_OR_GUARD))


if __name__ == "__main__":
    unittest.main()
