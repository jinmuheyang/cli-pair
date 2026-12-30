"""Unit and integration tests for read-only `doctor`, `install.py`, and `cli_pair_pkg.cli`."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (
    str(REPO_ROOT / "orchestrator" / "cli_pair"),
    str(REPO_ROOT / "core"),
    str(REPO_ROOT),
    str(REPO_ROOT / "tools"),
    str(REPO_ROOT / "tests"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _test_helpers import (  # noqa: E402
    apply_isolated_home_env,
    can_create_dir_symlinks,
    remove_symlink_safe,
    write_python_cli,
)
import build_dist  # noqa: E402
import cli_pair  # noqa: E402
import cli_pair_pkg.cli as pkg_cli  # noqa: E402
import install as installer  # noqa: E402
from pair_core import common as core_common  # noqa: E402
from pair_core.contract import ExitCode  # noqa: E402
from providers.agy import adapter as agy_adapter  # noqa: E402
from providers.agy import config as agy_config  # noqa: E402
from providers.claude import adapter as claude_adapter  # noqa: E402
from providers.claude import config as claude_config  # noqa: E402
from providers.codex import adapter as codex_adapter  # noqa: E402


def _make_fake_cli(directory: Path, name: str, version_line: str) -> Path:
    return write_python_cli(
        directory,
        name,
        f"import sys\nif '--version' in sys.argv:\n    print({version_line!r})\nraise SystemExit(0)\n",
        exact_posix_name=name,
    )


def _isolated_env(home: Path, *, extra: dict[str, str] | None = None) -> dict[str, str]:
    drop_keys = set(core_common.RESERVED_GUARD_ENV_KEYS) | {
        "CODEX_HOME",
        "CLAUDE_CONFIG_DIR",
        "AGY_SETTINGS_PATH",
        "CLI_PAIR_HOME",
        "CLI_PAIR_RUNS_ROOT",
        "CLI_PAIR_WORKTREES_ROOT",
        "CODEX_PAIR_RUNS_ROOT",
        "CODEX_PAIR_WORKTREES_ROOT",
        "CLAUDE_PAIR_RUNS_ROOT",
        "CLAUDE_PAIR_WORKTREES_ROOT",
        "AGY_PAIR_RUNS_ROOT",
        "AGY_PAIR_WORKTREES_ROOT",
        "CODEX_BIN",
        "CLAUDE_BIN",
        "AGY_BIN",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_USE_FOUNDRY",
        "AGY_PREFLIGHT_URL",
    }
    env = {k: v for k, v in os.environ.items() if k not in drop_keys}
    apply_isolated_home_env(env, home)
    if extra:
        env.update(extra)
    return env


def _build_tar_gz_bytes(members: list[tuple[str, bytes | None, int, Any]]) -> bytes:
    """Create an in-memory `.tar.gz` archive from `(name, content_or_None, mode, tar_type_or_linktarget)`."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, content, mode, kind in members:
            info = tarfile.TarInfo(name=name)
            info.mode = mode
            if isinstance(kind, tuple) and kind[0] in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                info.type = kind[0]
                info.linkname = kind[1]
                tf.addfile(info)
            elif kind == tarfile.DIRTYPE:
                info.type = tarfile.DIRTYPE
                tf.addfile(info)
            else:
                data = content or b""
                info.type = tarfile.REGTYPE
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class DoctorTests(unittest.TestCase):
    def test_standalone_doctor_all_providers_ready_and_missing_and_readonly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            home = t / "home"
            home.mkdir()
            bins = t / "bins"
            bins.mkdir()

            adapters = {
                "codex": (codex_adapter, "--codex-bin", "codex-cli 0.42.0"),
                "claude": (claude_adapter, "--claude-bin", "2.1.0 (Claude Code)"),
                "agy": (agy_adapter, "--agy-bin", "agy 0.9.1"),
            }

            for name, (mod, flag, ver) in adapters.items():
                fake_bin = _make_fake_cli(bins, f"fake_{name}", ver)
                out_buf = io.StringIO()
                err_buf = io.StringIO()
                with mock.patch.dict(os.environ, _isolated_env(home), clear=True):
                    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                        rc = mod.main(["doctor", flag, str(fake_bin), "--json"])
                self.assertEqual(rc, 0, f"{name} doctor failed: {err_buf.getvalue()}")
                data = json.loads(out_buf.getvalue())
                self.assertTrue(data["ok"])
                prov = data["providers"][name]
                if sys.platform == "win32" and name in ("claude", "agy"):
                    self.assertEqual(prov["status"], "warn")
                    self.assertIn("sandbox_degraded", "\n".join(prov["warnings"]))
                    expected_badge = "[WARN]"
                else:
                    self.assertEqual(prov["status"], "ready")
                    expected_badge = "[READY]"
                self.assertTrue(prov["binary_found"])
                self.assertEqual(prov["version"], ver)
                self.assertTrue(prov["runs_root_writable"])
                self.assertTrue(prov["worktrees_root_writable"])

                # 100% read-only: state directories MUST NOT be created by doctor
                self.assertFalse((home / ".cli-pair").exists())

                # Human-readable mode also succeeds cleanly
                txt_buf = io.StringIO()
                with mock.patch.dict(os.environ, _isolated_env(home), clear=True):
                    with contextlib.redirect_stdout(txt_buf):
                        rc_txt = mod.main(["doctor", flag, str(fake_bin)])
                self.assertEqual(rc_txt, 0)
                self.assertIn(expected_badge, txt_buf.getvalue())
                self.assertIn(ver, txt_buf.getvalue())

                # Missing binary returns status=missing, install_hint, exit 1
                miss_buf = io.StringIO()
                with mock.patch.dict(os.environ, _isolated_env(home), clear=True):
                    with contextlib.redirect_stdout(miss_buf):
                        rc_miss = mod.main(["doctor", flag, str(t / "does-not-exist"), "--json"])
                self.assertEqual(rc_miss, int(ExitCode.ERROR))
                miss_data = json.loads(miss_buf.getvalue())
                self.assertFalse(miss_data["ok"])
                self.assertEqual(miss_data["providers"][name]["status"], "missing")
                self.assertTrue(miss_data["providers"][name]["install_hint"])

    def test_doctor_invalid_config_files_report_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            home = t / "home"
            home.mkdir()
            fake_claude = _make_fake_cli(t, "fake_claude", "claude 1.0")
            claude_settings = home / ".claude" / "settings.json"
            claude_settings.parent.mkdir(parents=True)
            claude_settings.write_text("{not valid json", encoding="utf-8")

            buf = io.StringIO()
            with mock.patch.dict(os.environ, _isolated_env(home), clear=True):
                with contextlib.redirect_stdout(buf):
                    rc = claude_adapter.main(["doctor", "--claude-bin", str(fake_claude), "--json"])
            self.assertEqual(rc, int(ExitCode.ERROR))
            prov = json.loads(buf.getvalue())["providers"]["claude"]
            self.assertEqual(prov["status"], "error")
            self.assertTrue(any("Invalid JSON" in e for e in prov["errors"]))

    def test_agy_doctor_warns_on_persistent_read_only_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            home = t / "home"
            home.mkdir()
            fake_agy = _make_fake_cli(t, "fake_agy", "agy 1.2.3")
            agy_settings = home / ".gemini" / "antigravity-cli" / "settings.json"
            agy_settings.parent.mkdir(parents=True)

            # Case 1: toolPermission == always-proceed AND broad command(*) + enableTerminalSandbox=false
            agy_settings.write_text(
                json.dumps(
                    {
                        "toolPermission": "always-proceed",
                        "enableTerminalSandbox": False,
                        "permissions": {"allow": ["command(*)"]},
                    }
                ),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with mock.patch.dict(os.environ, _isolated_env(home), clear=True):
                with contextlib.redirect_stdout(buf):
                    rc = agy_adapter.main(["doctor", "--agy-bin", str(fake_agy), "--json"])
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            prov = data["providers"]["agy"]
            self.assertEqual(prov["status"], "warn")
            joined_warns = "\n".join(prov["warnings"])
            self.assertIn("always-proceed", joined_warns)
            self.assertIn("command(*)", joined_warns)
            self.assertIn("fail closed", joined_warns)
            self.assertTrue(any("enableTerminalSandbox=false" in n for n in prov["notes"]))

            # Case 2: broad unsandboxed(*) alone
            agy_settings.write_text(
                json.dumps({"permissions": {"allow": ["unsandboxed(*)"]}}),
                encoding="utf-8",
            )
            buf2 = io.StringIO()
            with mock.patch.dict(os.environ, _isolated_env(home), clear=True):
                with contextlib.redirect_stdout(buf2):
                    rc2 = agy_adapter.main(["doctor", "--agy-bin", str(fake_agy), "--json"])
            self.assertEqual(rc2, 0)
            prov2 = json.loads(buf2.getvalue())["providers"]["agy"]
            self.assertEqual(prov2["status"], "warn")
            self.assertIn("unsandboxed(*)", "\n".join(prov2["warnings"]))

    def test_claude_doctor_windows_sandbox_degraded_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            home = t / "home"
            home.mkdir()
            # On POSIX, `.exe` passes `_is_executable_file` under mocked `win32` without triggering
            # `_prepare_popen_command`'s `cmd.exe` wrapper; on real Windows, `write_python_cli` returns `.cmd`.
            fake_claude = _make_fake_cli(t, "fake_claude.exe", "claude 2.0.0")
            real_git = shutil.which("git")

            buf = io.StringIO()
            with mock.patch.dict(os.environ, _isolated_env(home), clear=True), mock.patch(
                "pair_core.doctor.shutil.which", return_value=real_git
            ), mock.patch.object(claude_config.sys, "platform", "win32"):
                with contextlib.redirect_stdout(buf):
                    rc = claude_adapter.main(["doctor", "--claude-bin", str(fake_claude), "--json"])
            self.assertEqual(rc, 0)
            prov = json.loads(buf.getvalue())["providers"]["claude"]
            self.assertEqual(prov["status"], "warn")
            self.assertTrue(any("sandbox_degraded=true" in w for w in prov["warnings"]))

    def test_doctor_never_leaks_secrets_and_reports_legacy_roots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            home = t / "home"
            home.mkdir()
            fake_codex = _make_fake_cli(t, "fake_codex", "codex 1.0.0")
            fake_claude = _make_fake_cli(t, "fake_claude", "claude 1.0.0")

            secret_openai = "sk-proj-TOPSECRET-OPENAI-987654321"
            secret_anthropic = "sk-ant-TOPSECRET-CLAUDE-123456789"
            secret_token_in_file = "tok-TOPSECRET-AUTH-JSON-555555"

            codex_home = home / ".codex"
            codex_home.mkdir()
            (codex_home / "auth.json").write_text(
                json.dumps({"token": secret_token_in_file}),
                encoding="utf-8",
            )
            (codex_home / "config.toml").write_text(
                '[plugins."browser@openai-bundled"]\nenabled = true\n',
                encoding="utf-8",
            )

            claude_dir = home / ".claude"
            claude_dir.mkdir()
            (claude_dir / "settings.json").write_text(
                json.dumps(
                    {
                        "env": {
                            "ANTHROPIC_API_KEY": secret_anthropic,
                            "ANTHROPIC_BASE_URL": "https://user:superpass@gateway.example.com/v1?key=leakme",
                        }
                    }
                ),
                encoding="utf-8",
            )

            # Create non-empty legacy root to verify read-only reporting
            legacy_codex = home / ".gemini" / "codex-pair-runs"
            legacy_codex.mkdir(parents=True)
            (legacy_codex / "old-run").mkdir()

            env = _isolated_env(
                home,
                extra={
                    "OPENAI_API_KEY": secret_openai,
                    "ANTHROPIC_API_KEY": secret_anthropic,
                    "CODEX_BIN": str(fake_codex),
                    "CLAUDE_BIN": str(fake_claude),
                    "AGY_BIN": str(t / "missing_agy"),
                },
            )
            buf_json = io.StringIO()
            buf_txt = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stdout(buf_json):
                    rc = cli_pair.main(["doctor", "--json"])
                with contextlib.redirect_stdout(buf_txt):
                    rc_txt = cli_pair.main(["doctor"])

            self.assertEqual(rc, 0)
            self.assertEqual(rc_txt, 0)
            combined = buf_json.getvalue() + "\n" + buf_txt.getvalue()
            for forbidden in (secret_openai, secret_anthropic, secret_token_in_file, "superpass", "leakme"):
                self.assertNotIn(forbidden, combined)

            parsed = json.loads(buf_json.getvalue())
            self.assertIn("gateway.example.com", "\n".join(parsed["providers"]["claude"]["notes"]))
            self.assertIn(str(legacy_codex.resolve()), parsed["providers"]["codex"]["legacy_roots"])
            self.assertTrue((legacy_codex / "old-run").is_dir())

    def test_unified_doctor_sibling_conflicts_peer_ready_and_network_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            home = t / "home"
            home.mkdir()
            fake_claude = _make_fake_cli(t, "fake_claude", "claude 3.0.0")

            # Build fake skills/ layout with symlinked cli-pair and sibling codex-pair
            built_dist = t / "dist"
            build_dist.build_all(repo_root=REPO_ROOT, dist_root=built_dist)
            skills_dir = t / "skills"
            skills_dir.mkdir()
            if can_create_dir_symlinks(t):
                (skills_dir / "cli-pair").symlink_to(built_dist / "cli-pair", target_is_directory=True)
            else:
                shutil.copytree(built_dist / "cli-pair", skills_dir / "cli-pair")
            shutil.copytree(built_dist / "codex-pair", skills_dir / "codex-pair")
            installed_entry = skills_dir / "cli-pair" / "scripts" / "cli_pair.py"

            # Only claude is installed, and host is CLAUDECODE=1 -> peer_ready=False, exit 0 + warning
            env = _isolated_env(
                home,
                extra={
                    "CLAUDECODE": "1",
                    "CLAUDE_BIN": str(fake_claude),
                    "CODEX_BIN": str(t / "missing_codex"),
                    "AGY_BIN": str(t / "missing_agy"),
                },
            )
            buf = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stdout(buf):
                    rc = cli_pair.main(["doctor", "--json"], entrypoint=installed_entry)
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertFalse(data["peer_ready"])
            self.assertEqual(data["host"]["detected_host"], "claude")
            self.assertEqual(data["host"]["sibling_conflicts"], ["codex-pair"])
            top_warns = "\n".join(data["warnings"])
            self.assertIn("codex-pair", top_warns)
            self.assertIn("peer_ready=false", top_warns)

            # --network mocked PASS on single provider -> exit 0
            buf_net_ok = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                claude_adapter, "preflight_network_check", return_value=(True, "api.anthropic.com reachable (HTTP 200)")
            ):
                with contextlib.redirect_stdout(buf_net_ok):
                    rc_ok = cli_pair.main(["doctor", "--provider", "claude", "--network", "--json"], entrypoint=installed_entry)
            self.assertEqual(rc_ok, 0)
            ok_prov = json.loads(buf_net_ok.getvalue())["providers"]["claude"]
            self.assertTrue(ok_prov["network_checked"])
            self.assertTrue(ok_prov["network_ok"])

            # --network mocked FAIL when binary found and no other errors -> exit 3 (NETWORK_ERROR)
            buf_net_fail = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                claude_adapter, "preflight_network_check", return_value=(False, "connection refused")
            ):
                with contextlib.redirect_stdout(buf_net_fail):
                    rc_fail = cli_pair.main(["doctor", "--provider", "claude", "--network", "--json"], entrypoint=installed_entry)
            self.assertEqual(rc_fail, int(ExitCode.NETWORK_ERROR))
            fail_prov = json.loads(buf_net_fail.getvalue())["providers"]["claude"]
            self.assertEqual(fail_prov["status"], "error")
            self.assertFalse(fail_prov["network_ok"])

            # Multi-provider with 0 usable providers where the found binary failed ONLY on --network -> exit 3
            buf_multi_net = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                claude_adapter, "preflight_network_check", return_value=(False, "offline")
            ):
                with contextlib.redirect_stdout(buf_multi_net):
                    rc_mfail = cli_pair.main(["doctor", "--network", "--json"], entrypoint=installed_entry)
            self.assertEqual(rc_mfail, int(ExitCode.NETWORK_ERROR))


class InstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_ctx = tempfile.TemporaryDirectory(prefix="cli-pair-inst-test-")
        self.tmp = Path(self._tmp_ctx.name).resolve()
        self.source_bundle = self.tmp / "dist_src" / "cli-pair"
        build_dist.build_all(repo_root=REPO_ROOT, dist_root=self.tmp / "dist_src")
        self.assertTrue(self.source_bundle.is_dir())

    def tearDown(self) -> None:
        self._tmp_ctx.cleanup()

    def test_dry_run_auto_detection_and_missing_hosts_guidance(self) -> None:
        empty_home = self.tmp / "empty_home"
        empty_home.mkdir()

        # No host config dirs and empty PATH -> --hosts auto exits non-zero with guidance
        err_buf = io.StringIO()
        with mock.patch.dict(os.environ, _isolated_env(empty_home, extra={"PATH": ""}), clear=True):
            with contextlib.redirect_stderr(err_buf):
                rc = installer.main(["--source", str(self.source_bundle), "--dry-run"])
        self.assertNotEqual(rc, 0)
        self.assertIn("--hosts antigravity,claude,codex", err_buf.getvalue())

        # Create ~/.claude and ~/.codex -> --hosts auto detects exactly those two; --dry-run writes nothing
        (empty_home / ".claude").mkdir()
        (empty_home / ".codex").mkdir()
        out_buf = io.StringIO()
        with mock.patch.dict(os.environ, _isolated_env(empty_home, extra={"PATH": ""}), clear=True):
            with contextlib.redirect_stdout(out_buf):
                rc_dry = installer.main(["--source", str(self.source_bundle), "--dry-run", "--json"])
        self.assertEqual(rc_dry, 0)
        payload = json.loads(out_buf.getvalue())
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["dry_run"])
        self.assertEqual([h["host"] for h in payload["hosts"]], ["claude", "codex"])
        self.assertFalse((empty_home / ".cli-pair").exists())
        self.assertFalse((empty_home / ".claude" / "skills").exists())
        self.assertFalse((empty_home / ".codex" / "skills").exists())

    def test_install_symlink_reinstall_sibling_warning_conflict_force_and_uninstall(self) -> None:
        if not can_create_dir_symlinks(self.tmp):
            self.skipTest("directory symlinks unavailable on this host (requires Windows Developer Mode)")
        home = self.tmp / "home"
        home.mkdir()
        (home / ".claude" / "skills").mkdir(parents=True)
        (home / ".codex" / "skills").mkdir(parents=True)

        # Pre-existing sibling skill must produce warning and NEVER be deleted
        sibling_skill = home / ".claude" / "skills" / "codex-pair"
        sibling_skill.mkdir()
        (sibling_skill / "SKILL.md").write_text("# sibling\n", encoding="utf-8")

        # Pre-existing runtime & legacy directories MUST NEVER be touched by install or uninstall
        runs_dir = home / ".cli-pair" / "runs" / "codex" / "20261229-010101-abcdef"
        runs_dir.mkdir(parents=True)
        (runs_dir / "meta.json").write_text('{"status": "ok"}\n', encoding="utf-8")
        wt_dir = home / ".cli-pair" / "worktrees" / "codex" / "wt1"
        wt_dir.mkdir(parents=True)
        (wt_dir / "keep.txt").write_text("keep\n", encoding="utf-8")
        legacy_codex = home / ".gemini" / "codex-pair-runs" / "old"
        legacy_codex.mkdir(parents=True)
        legacy_claude = home / ".claude-pair" / "runs" / "old"
        legacy_claude.mkdir(parents=True)

        env = _isolated_env(home)

        # 1. Symlink install to claude,codex
        out_buf = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stdout(out_buf):
                rc = installer.main(
                    [
                        "--source",
                        str(self.source_bundle),
                        "--hosts",
                        "claude,codex",
                        "--skip-doctor",
                        "--json",
                    ]
                )
        self.assertEqual(rc, 0)
        res = json.loads(out_buf.getvalue())
        self.assertTrue(res["ok"])
        target_dir = Path(res["target_dir"])
        self.assertTrue((target_dir / "SKILL.md").is_file())
        self.assertTrue((home / ".claude" / "skills" / "cli-pair").is_symlink())
        self.assertTrue((home / ".codex" / "skills" / "cli-pair").is_symlink())
        self.assertTrue(any("codex-pair" in w for w in res["sibling_warnings"]))
        self.assertTrue((sibling_skill / "SKILL.md").is_file())

        # 2. Updating existing symlink pointing to target_dir succeeds WITHOUT --force
        out_buf2 = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stdout(out_buf2):
                rc2 = installer.main(
                    [
                        "--source",
                        str(self.source_bundle),
                        "--hosts",
                        "claude,codex",
                        "--skip-doctor",
                        "--json",
                    ]
                )
        self.assertEqual(rc2, 0)
        self.assertEqual(json.loads(out_buf2.getvalue())["hosts"][0]["state"], "update_existing_symlink")

        # 3. Real non-symlink dir at host skill path blocks WITHOUT --force
        antigravity_path = home / ".gemini" / "config" / "skills" / "cli-pair"
        antigravity_path.mkdir(parents=True)
        (antigravity_path / "custom.txt").write_text("user data\n", encoding="utf-8")
        err_conflict = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stderr(err_conflict):
                rc_conflict = installer.main(
                    [
                        "--source",
                        str(self.source_bundle),
                        "--hosts",
                        "antigravity",
                        "--skip-doctor",
                    ]
                )
        self.assertNotEqual(rc_conflict, 0)
        self.assertIn("--force", err_conflict.getvalue())
        self.assertEqual((antigravity_path / "custom.txt").read_text(encoding="utf-8"), "user data\n")

        # 3b. Unrelated symlink at host skill path ALSO blocks WITHOUT --force
        unrelated_dir = self.tmp / "unrelated_skill"
        unrelated_dir.mkdir()
        remove_symlink_safe(home / ".codex" / "skills" / "cli-pair")
        (home / ".codex" / "skills" / "cli-pair").symlink_to(unrelated_dir, target_is_directory=True)
        err_unrel = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stderr(err_unrel):
                rc_unrel = installer.main(
                    [
                        "--source",
                        str(self.source_bundle),
                        "--hosts",
                        "codex",
                        "--skip-doctor",
                    ]
                )
        self.assertNotEqual(rc_unrel, 0)
        self.assertIn("--force", err_unrel.getvalue())
        # Restore codex symlink with --force
        out_codex_force = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stdout(out_codex_force):
                rc_cf = installer.main(
                    [
                        "--source",
                        str(self.source_bundle),
                        "--hosts",
                        "codex",
                        "--force",
                        "--skip-doctor",
                        "--json",
                    ]
                )
        self.assertEqual(rc_cf, 0)

        # 4. --force overwrites existing real dir cleanly (also test --copy mode)
        out_force = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stdout(out_force):
                rc_force = installer.main(
                    [
                        "--source",
                        str(self.source_bundle),
                        "--hosts",
                        "antigravity",
                        "--copy",
                        "--force",
                        "--skip-doctor",
                        "--json",
                    ]
                )
        self.assertEqual(rc_force, 0)
        self.assertFalse(antigravity_path.is_symlink())
        self.assertTrue((antigravity_path / "SKILL.md").is_file())
        self.assertFalse((antigravity_path / "custom.txt").exists())

        # 4b. Re-running --copy on a managed copy upgrades idempotently WITHOUT --force
        out_copy_re = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stdout(out_copy_re):
                rc_copy_re = installer.main(
                    [
                        "--source",
                        str(self.source_bundle),
                        "--hosts",
                        "antigravity",
                        "--copy",
                        "--skip-doctor",
                        "--json",
                    ]
                )
        self.assertEqual(rc_copy_re, 0)
        self.assertEqual(json.loads(out_copy_re.getvalue())["hosts"][0]["state"], "update_existing_copy")

        # 5. Uninstall removes our symlinks, our tracked copy, and target_dir,
        #    while preserving runs/, worktrees/, legacy dirs, and sibling skills!
        out_un = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stdout(out_un):
                rc_un = installer.main(["--uninstall", "--hosts", "all", "--json"])
        self.assertEqual(rc_un, 0)
        un_res = json.loads(out_un.getvalue())
        self.assertEqual(un_res["target_action"], "removed")
        self.assertFalse(target_dir.exists())
        self.assertFalse((home / ".claude" / "skills" / "cli-pair").exists())
        self.assertFalse((home / ".codex" / "skills" / "cli-pair").exists())
        self.assertFalse(antigravity_path.exists())

        # Preserved user data & runtime dirs
        self.assertTrue((sibling_skill / "SKILL.md").is_file())
        self.assertTrue((runs_dir / "meta.json").is_file())
        self.assertTrue((wt_dir / "keep.txt").is_file())
        self.assertTrue(legacy_codex.is_dir())
        self.assertTrue(legacy_claude.is_dir())

    def test_sha256_verification_and_release_download_fail_closed(self) -> None:
        valid_tar = _build_tar_gz_bytes(
            [
                ("cli-pair", None, 0o755, tarfile.DIRTYPE),
                ("cli-pair/SKILL.md", b"# cli-pair\n", 0o644, tarfile.REGTYPE),
                ("cli-pair/scripts", None, 0o755, tarfile.DIRTYPE),
                ("cli-pair/scripts/cli_pair.py", b"#!/usr/bin/env python3\n", 0o755, tarfile.REGTYPE),
            ]
        )
        good_sha = hashlib.sha256(valid_tar).hexdigest()
        bad_sha = "0" * 64
        tag = "v1.0.1"
        archive_name = f"cli-pair-{tag}.tar.gz"
        sums_name = f"cli-pair-all-{tag}-SHA256SUMS.txt"

        # 1. Passing download + SHA-256 verification + extraction
        responses_ok = {
            f"https://github.com/jinmuheyang/cli-pair/releases/download/{tag}/{archive_name}": valid_tar,
            f"https://github.com/jinmuheyang/cli-pair/releases/download/{tag}/{sums_name}": f"{good_sha}  {archive_name}\n".encode("utf-8"),
        }
        with mock.patch.object(installer, "_http_get_bytes", side_effect=lambda url, **kw: responses_ok[url]):
            work_ok = self.tmp / "dl_ok"
            work_ok.mkdir()
            got_tag, extracted = installer.download_release_bundle("jinmuheyang/cli-pair", tag, work_ok)
        self.assertEqual(got_tag, tag)
        self.assertTrue((extracted / "SKILL.md").is_file())
        self.assertTrue((extracted / "scripts" / "cli_pair.py").is_file())

        # 2. Checksum mismatch MUST fail closed
        responses_bad = dict(responses_ok)
        responses_bad[f"https://github.com/jinmuheyang/cli-pair/releases/download/{tag}/{sums_name}"] = (
            f"{bad_sha}  {archive_name}\n".encode("utf-8")
        )
        with mock.patch.object(installer, "_http_get_bytes", side_effect=lambda url, **kw: responses_bad[url]):
            work_bad = self.tmp / "dl_bad"
            work_bad.mkdir()
            with self.assertRaisesRegex(ValueError, "SHA-256 checksum mismatch"):
                installer.download_release_bundle("jinmuheyang/cli-pair", tag, work_bad)

        # 3. Missing checksum entry MUST fail closed
        responses_missing = dict(responses_ok)
        responses_missing[f"https://github.com/jinmuheyang/cli-pair/releases/download/{tag}/{sums_name}"] = (
            f"{good_sha}  other-file.tar.gz\n".encode("utf-8")
        )
        with mock.patch.object(installer, "_http_get_bytes", side_effect=lambda url, **kw: responses_missing[url]):
            work_miss = self.tmp / "dl_miss"
            work_miss.mkdir()
            with self.assertRaisesRegex(ValueError, "fail closed"):
                installer.download_release_bundle("jinmuheyang/cli-pair", tag, work_miss)

    def test_safe_extract_rejects_traversal_absolute_symlinks_and_hardlinks(self) -> None:
        bad_cases = [
            (
                "traversal",
                [("../escape.txt", b"boom", 0o644, tarfile.REGTYPE)],
                "path-traversal",
            ),
            (
                "absolute",
                [("/etc/passwd", b"boom", 0o644, tarfile.REGTYPE)],
                "absolute",
            ),
            (
                "symlink",
                [("cli-pair/evil_link", None, 0o777, (tarfile.SYMTYPE, "/etc/passwd"))],
                "symlink/hardlink",
            ),
            (
                "hardlink",
                [("cli-pair/evil_hard", None, 0o644, (tarfile.LNKTYPE, "/etc/passwd"))],
                "symlink/hardlink",
            ),
        ]
        for label, members, expected_err in bad_cases:
            arc = self.tmp / f"bad_{label}.tar.gz"
            arc.write_bytes(_build_tar_gz_bytes(members))
            dest = self.tmp / f"out_{label}"
            with self.assertRaisesRegex(ValueError, expected_err):
                installer.safe_extract_tar_gz(arc, dest)

    def test_multi_host_install_rolls_back_on_partial_failure(self) -> None:
        home = self.tmp / "rollback_home"
        home.mkdir()
        (home / ".claude" / "skills").mkdir(parents=True)
        (home / ".codex" / "skills").mkdir(parents=True)

        # Pre-install claude with a managed copy holding a sentinel file to confirm rollback restores it
        env = _isolated_env(home)
        target_dir = home / ".cli-pair" / "skill" / "cli-pair"
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stdout(io.StringIO()):
                rc_init = installer.main(
                    [
                        "--source",
                        str(self.source_bundle),
                        "--hosts",
                        "claude",
                        "--copy",
                        "--skip-doctor",
                    ]
                )
        self.assertEqual(rc_init, 0)
        claude_path = home / ".claude" / "skills" / "cli-pair"
        (claude_path / "SENTINEL_OLD.txt").write_text("before-upgrade\n", encoding="utf-8")

        # Simulate failure when committing the second host (codex) during a multi-host upgrade
        real_replace = os.replace
        codex_path = home / ".codex" / "skills" / "cli-pair"

        def _flaky_replace(src: Any, dst: Any) -> None:
            if Path(dst) == codex_path:
                raise OSError("simulated disk error on second host")
            real_replace(src, dst)

        err_buf = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            installer.os, "replace", side_effect=_flaky_replace
        ):
            with contextlib.redirect_stderr(err_buf):
                rc_fail = installer.main(
                    [
                        "--source",
                        str(self.source_bundle),
                        "--hosts",
                        "claude,codex",
                        "--copy",
                        "--skip-doctor",
                    ]
                )
        self.assertNotEqual(rc_fail, 0)
        # First host MUST be rolled back to its previous managed copy with sentinel intact,
        # and second host MUST remain absent.
        self.assertTrue((claude_path / "SENTINEL_OLD.txt").is_file())
        self.assertFalse(codex_path.exists())
        self.assertTrue(target_dir.is_dir())

        # If Phase 1 staging fails on a later host, newly created live parent dirs are cleaned up
        fresh_home = self.tmp / "phase1_cleanup_home"
        fresh_home.mkdir()
        fresh_env = _isolated_env(fresh_home)
        real_copytree = shutil.copytree

        def _fail_second_copy(src: Any, dst: Any, **kwargs: Any) -> Any:
            if ".codex" in str(dst):
                raise OSError("simulated Phase 1 copy error")
            return real_copytree(src, dst, **kwargs)

        with mock.patch.dict(os.environ, fresh_env, clear=True), mock.patch.object(
            installer.shutil, "copytree", side_effect=_fail_second_copy
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                rc_p1 = installer.main(
                    [
                        "--source",
                        str(self.source_bundle),
                        "--hosts",
                        "claude,codex",
                        "--copy",
                        "--skip-doctor",
                    ]
                )
        self.assertNotEqual(rc_p1, 0)
        self.assertFalse((fresh_home / ".claude").exists())
        self.assertFalse((fresh_home / ".codex").exists())

        # If rollback itself fails while restoring backup, backup is preserved and surfaced (not deleted)
        def _fail_swap_and_restore(src: Any, dst: Any) -> None:
            if Path(dst) == claude_path:
                raise OSError("simulated restore failure")
            real_replace(src, dst)

        err_rb = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            installer.os, "replace", side_effect=_fail_swap_and_restore
        ):
            with contextlib.redirect_stderr(err_rb):
                rc_rb = installer.main(
                    [
                        "--source",
                        str(self.source_bundle),
                        "--hosts",
                        "claude",
                        "--copy",
                        "--skip-doctor",
                    ]
                )
        self.assertNotEqual(rc_rb, 0)
        self.assertIn("backup preserved at", err_rb.getvalue())
        preserved_backups = list((home / ".claude" / "skills").glob(".cli-pair-host-stage-*/old_backup/SENTINEL_OLD.txt"))
        self.assertEqual(len(preserved_backups), 1)

    def test_install_copy_mode_conflict_reinstall_and_uninstall(self) -> None:
        """Unconditional copy-mode install/reinstall/conflict/uninstall coverage (no symlink privilege needed)."""
        home = self.tmp / "copy_only_home"
        home.mkdir()
        (home / ".claude" / "skills").mkdir(parents=True)
        runs_dir = home / ".cli-pair" / "runs" / "codex" / "20261229-010101-copy01"
        runs_dir.mkdir(parents=True)
        (runs_dir / "meta.json").write_text('{"status": "ok"}\n', encoding="utf-8")
        env = _isolated_env(home)

        out1 = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stdout(out1):
                rc1 = installer.main(
                    ["--source", str(self.source_bundle), "--hosts", "claude", "--copy", "--skip-doctor", "--json"]
                )
        self.assertEqual(rc1, 0)
        claude_skill = home / ".claude" / "skills" / "cli-pair"
        self.assertFalse(claude_skill.is_symlink())
        self.assertTrue((claude_skill / "SKILL.md").is_file())

        # Re-running --copy updates idempotently without --force
        out2 = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stdout(out2):
                rc2 = installer.main(
                    ["--source", str(self.source_bundle), "--hosts", "claude", "--copy", "--skip-doctor", "--json"]
                )
        self.assertEqual(rc2, 0)
        self.assertEqual(json.loads(out2.getvalue())["hosts"][0]["state"], "update_existing_copy")

        # Uninstall removes copy & target_dir while preserving runs/
        out_un = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stdout(out_un):
                rc_un = installer.main(["--uninstall", "--hosts", "claude", "--json"])
        self.assertEqual(rc_un, 0)
        self.assertFalse(claude_skill.exists())
        self.assertTrue((runs_dir / "meta.json").is_file())

    def test_uninstall_blocks_protected_descendants(self) -> None:
        home = self.tmp / "safe_un_desc_home"
        home.mkdir()
        env = _isolated_env(home)

        # Bundle-shaped directory nested inside protected runtime/legacy roots MUST be rejected
        for protected_descendant in (
            home / ".cli-pair" / "runs" / "codex" / "cli-pair",
            home / ".cli-pair" / "worktrees" / "claude" / "cli-pair",
            home / ".gemini" / "codex-pair-runs" / "cli-pair",
            home / ".claude-pair" / "runs" / "cli-pair",
        ):
            shutil.copytree(self.source_bundle, protected_descendant)
            err_buf = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stderr(err_buf):
                    rc_bad = installer.main(
                        [
                            "--uninstall",
                            "--hosts",
                            "claude",
                            "--target-dir",
                            str(protected_descendant),
                            "--force",
                        ]
                    )
            self.assertNotEqual(rc_bad, 0, f"Should refuse protected descendant: {protected_descendant}")
            self.assertTrue((protected_descendant / "SKILL.md").is_file())

    def test_uninstall_preserves_symlink_target_referent_and_blocks_protected_symlink_root(self) -> None:
        if not can_create_dir_symlinks(self.tmp):
            self.skipTest("directory symlinks unavailable on this host (requires Windows Developer Mode)")
        home = self.tmp / "safe_un_home"
        home.mkdir()
        env = _isolated_env(home)

        # 1. Symlink --target-dir pointing to a real bundle:
        #    - Without --force: skips and preserves both symlink and referent
        #    - With --force: unlinks ONLY symlink, preserving referent!
        real_bundle = self.tmp / "real_bundle_elsewhere"
        shutil.copytree(self.source_bundle, real_bundle)
        sym_target = self.tmp / "symlinked_target"
        sym_target.symlink_to(real_bundle, target_is_directory=True)

        out_skip = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stdout(out_skip):
                rc_skip = installer.main(
                    ["--uninstall", "--hosts", "claude", "--target-dir", str(sym_target), "--json"]
                )
        self.assertEqual(rc_skip, 0)
        self.assertEqual(json.loads(out_skip.getvalue())["target_action"], "skipped_symlink")
        self.assertTrue(sym_target.is_symlink())
        self.assertTrue((real_bundle / "SKILL.md").is_file())

        out_force = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stdout(out_force):
                rc_force = installer.main(
                    ["--uninstall", "--hosts", "claude", "--target-dir", str(sym_target), "--force", "--json"]
                )
        self.assertEqual(rc_force, 0)
        self.assertEqual(json.loads(out_force.getvalue())["target_action"], "unlinked_symlink")
        self.assertFalse(sym_target.exists() or sym_target.is_symlink())
        self.assertTrue((real_bundle / "SKILL.md").is_file())

        # 2. Protected runtime root that is ITSELF a symlink MUST still be rejected even with --force,
        #    and host symlinks MUST NOT be mutated before target validation fails!
        external_runs = self.tmp / "external_runs_storage"
        external_runs.mkdir()
        runs_symlink = home / ".cli-pair" / "runs"
        runs_symlink.parent.mkdir(parents=True, exist_ok=True)
        runs_symlink.symlink_to(external_runs, target_is_directory=True)

        host_claude_link = home / ".claude" / "skills" / "cli-pair"
        host_claude_link.parent.mkdir(parents=True, exist_ok=True)
        host_claude_link.symlink_to(runs_symlink, target_is_directory=True)

        err_sym_root = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with contextlib.redirect_stderr(err_sym_root):
                rc_sym_root = installer.main(
                    ["--uninstall", "--hosts", "claude", "--target-dir", str(runs_symlink), "--force"]
                )
        self.assertNotEqual(rc_sym_root, 0)
        self.assertTrue(runs_symlink.is_symlink())
        self.assertTrue(host_claude_link.is_symlink())

        # 3. Direct real-filesystem check of `_unlink_symlink` on a real directory symlink
        dir_target = self.tmp / "unlink_dir_referent"
        dir_target.mkdir()
        (dir_target / "keep.txt").write_text("keep\n", encoding="utf-8")
        dir_link = self.tmp / "unlink_dir_link"
        dir_link.symlink_to(dir_target, target_is_directory=True)
        installer._unlink_symlink(dir_link)
        self.assertFalse(dir_link.exists() or dir_link.is_symlink())
        self.assertTrue((dir_target / "keep.txt").is_file())

    def test_unlink_symlink_falls_back_to_rmdir_for_windows_dir_symlinks(self) -> None:
        fake_link = mock.MagicMock(spec=Path)
        fake_link.unlink.side_effect = PermissionError("Access is denied")
        fake_link.is_symlink.return_value = True

        with mock.patch.object(installer.sys, "platform", "win32"):
            installer._unlink_symlink(fake_link)
        fake_link.rmdir.assert_called_once_with()

        # On POSIX, PermissionError MUST propagate without calling rmdir
        fake_posix = mock.MagicMock(spec=Path)
        fake_posix.unlink.side_effect = PermissionError("EACCES")
        fake_posix.is_symlink.return_value = True
        with mock.patch.object(installer.sys, "platform", "linux"):
            with self.assertRaises(PermissionError):
                installer._unlink_symlink(fake_posix)
        fake_posix.rmdir.assert_not_called()


class DoctorAdversarialRegressionTests(unittest.TestCase):
    def test_agy_preflight_sanitizes_credentials_and_rejects_non_https(self) -> None:
        secret_url = "https://alice:topsecretpass@gateway.example.invalid:8443/v1/ping?token=supersecret#frag"
        with mock.patch.dict(os.environ, {"AGY_PREFLIGHT_URL": secret_url}, clear=False):
            # Success path
            fake_resp = mock.MagicMock()
            fake_resp.status = 204
            fake_resp.__enter__.return_value = fake_resp
            with mock.patch.object(agy_config.urllib.request, "urlopen", return_value=fake_resp):
                ok, detail = agy_config.preflight_network_check()
            self.assertTrue(ok)
            self.assertIn("gateway.example.invalid:8443", detail)
            for leaked in ("alice", "topsecretpass", "supersecret", "/v1/ping", "frag"):
                self.assertNotIn(leaked, detail)

            # Error path (including partial/mutated URL components inside exception text)
            with mock.patch.object(
                agy_config.urllib.request,
                "urlopen",
                side_effect=agy_config.urllib.error.URLError(
                    f"redirect failed at /v1/ping?retry=1#frag for {secret_url}"
                ),
            ):
                ok_err, detail_err = agy_config.preflight_network_check()
            self.assertFalse(ok_err)
            self.assertIn("gateway.example.invalid:8443", detail_err)
            for leaked in ("alice", "topsecretpass", "supersecret", "/v1/ping", "retry=1", "frag"):
                self.assertNotIn(leaked, detail_err)

        # Malformed bracketed IPv6 URL must return safe (False, detail) rather than raising ValueError
        with mock.patch.dict(os.environ, {"AGY_PREFLIGHT_URL": "https://[::1"}, clear=False):
            ok_bad, detail_bad = agy_config.preflight_network_check()
        self.assertFalse(ok_bad)
        self.assertIn("https://", detail_bad)

        # Non-HTTPS URL rejected cleanly without leaking
        with mock.patch.dict(os.environ, {"AGY_PREFLIGHT_URL": "http://bob:pw@example.invalid/?k=v"}, clear=False):
            ok_http, detail_http = agy_config.preflight_network_check()
        self.assertFalse(ok_http)
        self.assertIn("https://", detail_http)
        self.assertNotIn("bob", detail_http)
        self.assertNotIn("pw", detail_http)

    def test_agy_doctor_warns_on_windows_sandbox_degraded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            home = t / "home"
            home.mkdir()
            # On POSIX, `.exe` passes `_is_executable_file` under mocked `win32` without triggering
            # `_prepare_popen_command`'s `cmd.exe` wrapper; on real Windows, `write_python_cli` returns `.cmd`.
            fake_agy = _make_fake_cli(t, "fake_agy.exe", "agy 1.6.4")
            real_git = shutil.which("git")
            buf = io.StringIO()
            with mock.patch.dict(os.environ, _isolated_env(home), clear=True), mock.patch(
                "pair_core.doctor.shutil.which", return_value=real_git
            ), mock.patch.object(agy_config.sys, "platform", "win32"):
                with contextlib.redirect_stdout(buf):
                    rc = agy_adapter.main(["doctor", "--agy-bin", str(fake_agy), "--json"])
            self.assertEqual(rc, 0)
            prov = json.loads(buf.getvalue())["providers"]["agy"]
            self.assertEqual(prov["status"], "warn")
            self.assertIn("sandbox_degraded", "\n".join(prov["warnings"]))

    def test_doctor_flags_broken_binary_when_version_probe_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            home = t / "home"
            home.mkdir()
            broken_cli = write_python_cli(
                t,
                "broken_codex",
                "import sys\nprint('fatal init crash', file=sys.stderr)\nraise SystemExit(127)\n",
                exact_posix_name="broken_codex",
            )

            # 1. Non-zero exit from --version -> status error, exit 1
            buf = io.StringIO()
            with mock.patch.dict(os.environ, _isolated_env(home), clear=True):
                with contextlib.redirect_stdout(buf):
                    rc = codex_adapter.main(["doctor", "--codex-bin", str(broken_cli), "--json"])
            self.assertEqual(rc, int(ExitCode.ERROR))
            prov = json.loads(buf.getvalue())["providers"]["codex"]
            self.assertEqual(prov["status"], "error")
            self.assertFalse(prov["version_probe_ok"])
            self.assertIn("exited 127", prov["version_error"])
            self.assertTrue(any("127" in e for e in prov["errors"]))

            # 2. Timeout and OSError from --version -> status error, exit 1
            silent_ok_cli = write_python_cli(
                t,
                "silent_codex",
                "raise SystemExit(0)\n",
                exact_posix_name="silent_codex",
            )

            for exc_obj, expected_substr in (
                (subprocess.TimeoutExpired(cmd=["silent_codex", "--version"], timeout=5.0), "timed out"),
                (OSError("exec format error"), "failed to start"),
            ):
                buf_err = io.StringIO()
                with mock.patch.dict(os.environ, _isolated_env(home), clear=True), mock.patch(
                    "pair_core.doctor.subprocess.run", side_effect=exc_obj
                ):
                    with contextlib.redirect_stdout(buf_err):
                        rc_err = codex_adapter.main(["doctor", "--codex-bin", str(silent_ok_cli), "--json"])
                self.assertEqual(rc_err, int(ExitCode.ERROR))
                p_err = json.loads(buf_err.getvalue())["providers"]["codex"]
                self.assertEqual(p_err["status"], "error")
                self.assertFalse(p_err["version_probe_ok"])
                self.assertIn(expected_substr, p_err["version_error"])

            # 3. Returncode 0 with empty stdout -> version_probe_ok=True, status stays ready
            buf_empty = io.StringIO()
            with mock.patch.dict(os.environ, _isolated_env(home), clear=True):
                with contextlib.redirect_stdout(buf_empty):
                    rc_empty = codex_adapter.main(["doctor", "--codex-bin", str(silent_ok_cli), "--json"])
            self.assertEqual(rc_empty, 0)
            p_empty = json.loads(buf_empty.getvalue())["providers"]["codex"]
            self.assertEqual(p_empty["status"], "ready")
            self.assertTrue(p_empty["version_probe_ok"])
            self.assertIsNone(p_empty["version"])
            self.assertIsNone(p_empty["version_error"])


class CliPairPkgTests(unittest.TestCase):
    def test_pkg_cli_help_install_dry_run_doctor_and_providers(self) -> None:
        # 1. --help
        help_buf = io.StringIO()
        with contextlib.redirect_stdout(help_buf):
            rc_help = pkg_cli.main(["--help"])
        self.assertEqual(rc_help, 0)
        help_text = help_buf.getvalue()
        for kw in ("install", "uninstall", "doctor", "providers"):
            self.assertIn(kw, help_text)

        # 2. providers --json
        prov_buf = io.StringIO()
        with contextlib.redirect_stdout(prov_buf):
            rc_prov = pkg_cli.main(["providers", "--json"])
        self.assertEqual(rc_prov, 0)
        rows = json.loads(prov_buf.getvalue())
        self.assertEqual({r["name"] for r in rows}, {"codex", "claude", "agy"})

        # 3. install --dry-run --hosts claude --json (auto-injects bundled --source)
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            home = t / "home"
            home.mkdir()
            inst_buf = io.StringIO()
            with mock.patch.dict(os.environ, _isolated_env(home), clear=True):
                with contextlib.redirect_stdout(inst_buf):
                    rc_inst = pkg_cli.main(["install", "--dry-run", "--hosts", "claude", "--json"])
            self.assertEqual(rc_inst, 0)
            inst_data = json.loads(inst_buf.getvalue())
            self.assertTrue(inst_data["ok"])
            self.assertTrue(inst_data["dry_run"])
            self.assertEqual(inst_data["source_kind"], "local")
            self.assertEqual([h["host"] for h in inst_data["hosts"]], ["claude"])
            self.assertFalse((home / ".cli-pair").exists())

            # 4. doctor --json
            fake_codex = _make_fake_cli(t, "fake_codex", "codex 2.2.2")
            doc_buf = io.StringIO()
            with mock.patch.dict(
                os.environ,
                _isolated_env(
                    home,
                    extra={
                        "CODEX_BIN": str(fake_codex),
                        "CLAUDE_BIN": str(t / "missing_claude"),
                        "AGY_BIN": str(t / "missing_agy"),
                    },
                ),
                clear=True,
            ):
                with contextlib.redirect_stdout(doc_buf):
                    rc_doc = pkg_cli.main(["doctor", "--json"])
            self.assertEqual(rc_doc, 0)
            doc_data = json.loads(doc_buf.getvalue())
            self.assertTrue(doc_data["ok"])
            self.assertEqual(doc_data["providers"]["codex"]["status"], "ready")
            self.assertEqual(doc_data["providers"]["codex"]["version"], "codex 2.2.2")


if __name__ == "__main__":
    unittest.main()
