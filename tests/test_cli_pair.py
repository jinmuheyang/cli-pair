"""Unit and integration tests for Option 3A′ `orchestrator/cli_pair` and `tools/sync_public_repos.py`."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
for p in (
    str(REPO_ROOT / "orchestrator" / "cli_pair"),
    str(REPO_ROOT / "core"),
    str(REPO_ROOT),
    str(REPO_ROOT / "tools"),
    str(REPO_ROOT / "tests"),
):
    if p not in sys.path:
        sys.path.insert(0, p)

from _test_helpers import apply_isolated_home_env, can_create_dir_symlinks, write_python_cli  # noqa: E402
import build_dist  # noqa: E402
import cli_pair  # noqa: E402
import sync_public_repos  # noqa: E402
from pair_core import common as core_common  # noqa: E402
from pair_core.contract import ExitCode  # noqa: E402


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in core_common.RESERVED_GUARD_ENV_KEYS}
    env.pop("PYTHONPATH", None)
    for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "AGY_SETTINGS_PATH"):
        env.pop(k, None)
    apply_isolated_home_env(env)
    if extra:
        env.update(extra)
    return env


class CliPairOrchestratorTests(unittest.TestCase):
    def test_providers_matrix_and_provider_scoped_dry_run(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_pair.main(["providers", "--json"])
        self.assertEqual(rc, 0)
        rows = json.loads(buf.getvalue())
        by_name = {r["name"]: r for r in rows}
        self.assertEqual(set(by_name.keys()), {"codex", "claude", "agy"})
        self.assertTrue(by_name["codex"]["supports_fork"])
        self.assertTrue(by_name["claude"]["supports_fork"])
        self.assertFalse(by_name["agy"]["supports_fork"])
        self.assertFalse(by_name["agy"]["supports_mid_turn_steer"])
        self.assertEqual(by_name["agy"]["cli_resume_flag"], "--conversation")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            fake_bin = write_python_cli(t, "fake_bin.py", "raise SystemExit(0)")

            for prov in ("codex", "claude", "agy"):
                out_buf = io.StringIO()
                err_buf = io.StringIO()
                with mock.patch.dict(os.environ, _clean_env(), clear=True):
                    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                        rc = cli_pair.main(
                            [
                                prov,
                                "start",
                                "--dry-run",
                                "--cwd",
                                str(t),
                                f"--{prov}-bin",
                                str(fake_bin),
                                "--prompt",
                                "hello",
                            ]
                        )
                self.assertEqual(rc, 0, f"{prov} failed: {err_buf.getvalue()}")

            # agy fork via cli_pair must exit 2
            err_fork = io.StringIO()
            with mock.patch.dict(os.environ, _clean_env(), clear=True):
                with contextlib.redirect_stderr(err_fork):
                    rc_fork = cli_pair.main(["agy", "fork", "--conversation-id", "cid-1"])
            self.assertEqual(rc_fork, int(ExitCode.USAGE_OR_GUARD))

    def test_cross_provider_all_maintenance_prints_resolved_roots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            codex_custom = t / "codex_custom_runs"
            unified_home = t / "unified_home"
            agy_runs = unified_home / "runs" / "agy"
            (codex_custom / "20261229-010101-111111").mkdir(parents=True)
            (codex_custom / "20261229-010101-111111" / "meta.json").write_text(
                json.dumps({"provider": "codex", "status": "ok", "action": "start", "backend": "exec", "thread_id": "t-1"}),
                encoding="utf-8",
            )
            (agy_runs / "20261229-020202-222222").mkdir(parents=True)
            (agy_runs / "20261229-020202-222222" / "meta.json").write_text(
                json.dumps({"provider": "agy", "status": "ok", "action": "start", "backend": "print", "conversation_id": "c-1"}),
                encoding="utf-8",
            )

            env = _clean_env(
                {
                    "CODEX_PAIR_RUNS_ROOT": str(codex_custom),
                    "CLI_PAIR_HOME": str(unified_home),
                }
            )
            env.pop("CLAUDE_PAIR_RUNS_ROOT", None)
            env.pop("AGY_PAIR_RUNS_ROOT", None)
            env.pop("CLI_PAIR_RUNS_ROOT", None)

            buf = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stdout(buf):
                    rc = cli_pair.main(["runs", "--all"])
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn(f"root[codex]: {codex_custom}", out)
            self.assertIn(f"root[agy]: {agy_runs}", out)
            self.assertIn("20261229-010101-111111", out)
            self.assertIn("20261229-020202-222222", out)

            # Without --all, top-level runs exits 2 with clear message
            err = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stderr(err):
                    rc_bad = cli_pair.main(["runs"])
            self.assertEqual(rc_bad, int(ExitCode.USAGE_OR_GUARD))

    def test_sibling_skill_collision_warning_in_installed_skills_dir_and_shims(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            built_dist = t / "dist"
            build_dist.build_all(repo_root=REPO_ROOT, dist_root=built_dist)

            # Inside monorepo dist/, no sibling warning
            mono_dist_entry = REPO_ROOT / "dist" / "cli-pair" / "scripts" / "cli_pair.py"
            if mono_dist_entry.is_file():
                self.assertEqual(cli_pair.detect_sibling_pair_skills(mono_dist_entry), [])

            # Inside an installed skills/ dir with symlinked (or copied) cli-pair, warning triggers!
            skills_dir = t / "skills"
            skills_dir.mkdir(parents=True)
            if can_create_dir_symlinks(t):
                (skills_dir / "cli-pair").symlink_to(built_dist / "cli-pair", target_is_directory=True)
            else:
                shutil.copytree(built_dist / "cli-pair", skills_dir / "cli-pair")
            shutil.copytree(built_dist / "codex-pair", skills_dir / "codex-pair")
            installed_entry = skills_dir / "cli-pair" / "scripts" / "cli_pair.py"
            self.assertEqual(cli_pair.detect_sibling_pair_skills(installed_entry), ["codex-pair"])

            res = subprocess.run(
                [sys.executable, str(installed_entry), "providers"],
                env=_clean_env(),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(res.returncode, 0)
            self.assertIn("standalone sibling skill(s) detected", res.stderr)

            # Compatibility shim forwards cleanly
            fake_bin = write_python_cli(t, "fake_agy.py", "raise SystemExit(0)")
            shim = skills_dir / "cli-pair" / "scripts" / "agy_run.py"
            res_shim = subprocess.run(
                [
                    sys.executable,
                    str(shim),
                    "start",
                    "--dry-run",
                    "--cwd",
                    str(t),
                    "--agy-bin",
                    str(fake_bin),
                    "--prompt",
                    "from shim",
                ],
                env=_clean_env({"CLI_PAIR_SILENCE_SIBLING_WARNING": "1"}),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(res_shim.returncode, 0, res_shim.stderr)
            self.assertIn("=== AGY DRY RUN ===", res_shim.stdout)

    def test_sync_public_repos_preserves_git_and_defaults_to_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            src = t / "src_bundle"
            dst = t / "dst_repo"
            (src / "scripts").mkdir(parents=True)
            (src / "SKILL.md").write_text("new skill\n", encoding="utf-8")
            (src / "LICENSE").write_text("Apache License 2.0\n", encoding="utf-8")
            (src / "NOTICE").write_text("cli-pair\n", encoding="utf-8")
            (src / "scripts" / "run.py").write_text("print('ok')\n", encoding="utf-8")

            (dst / ".git").mkdir(parents=True)
            (dst / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            (dst / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
            (dst / "STALE.md").write_text("old\n", encoding="utf-8")

            # Dry run makes no changes
            d1 = sync_public_repos.sync_bundle(src, dst, apply=False)
            self.assertEqual(d1["added"], ["LICENSE", "NOTICE", "SKILL.md", "scripts/run.py"])
            self.assertEqual(d1["removed"], ["STALE.md"])
            self.assertTrue((dst / "STALE.md").exists())
            self.assertFalse((dst / "SKILL.md").exists())

            # Apply mirrors files (including LICENSE & NOTICE) and preserves .git and .gitignore
            sync_public_repos.sync_bundle(src, dst, apply=True)
            self.assertTrue((dst / ".git" / "HEAD").is_file())
            self.assertTrue((dst / ".gitignore").is_file())
            self.assertFalse((dst / "STALE.md").exists())
            self.assertEqual((dst / "SKILL.md").read_text(encoding="utf-8"), "new skill\n")
            self.assertEqual((dst / "LICENSE").read_text(encoding="utf-8"), "Apache License 2.0\n")
            self.assertEqual((dst / "NOTICE").read_text(encoding="utf-8"), "cli-pair\n")

            # Symlink target inside destination repo MUST be rejected cleanly
            outside = t / "outside.txt"
            outside.write_text("secret\n", encoding="utf-8")
            if not can_create_dir_symlinks(t):
                self.skipTest("symlinks unavailable on this host (requires Windows Developer Mode)")
            (dst / "SKILL.md").unlink()
            (dst / "SKILL.md").symlink_to(outside)
            with self.assertRaises(ValueError):
                sync_public_repos.sync_bundle(src, dst, apply=True)
            self.assertEqual(outside.read_text(encoding="utf-8"), "secret\n")


if __name__ == "__main__":
    unittest.main()
