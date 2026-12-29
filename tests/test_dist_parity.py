"""Zero-drift SSOT -> dist/ parity and isolated-PYTHONPATH standalone bundle verification."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import build_dist  # noqa: E402

_UNRESOLVED_RE = re.compile(r"\{\{[A-Z0-9_/#-]+\}\}")


def _clean_subproc_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    for key in (
        "PAIR_CALL_STACK",
        "PAIR_MAX_DEPTH",
        "PAIR_ORIGIN_HOST",
        "ANTIGRAVITY_AGENT",
        "CLAUDECODE",
        "CODEX_THREAD_ID",
        "CODEX_SHELL",
    ):
        env.pop(key, None)
    return env


class DistParityTests(unittest.TestCase):
    def test_dist_has_zero_ssot_drift(self) -> None:
        errors = build_dist.check_dist_parity(repo_root=REPO_ROOT)
        self.assertEqual(errors, [], "dist/ drifted from SSOT:\n" + "\n".join(errors))

    def test_build_is_byte_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d1 = Path(tmp) / "run1"
            d2 = Path(tmp) / "run2"
            (d1 / "stale-orphan-pair").mkdir(parents=True)
            (d1 / "stale-orphan-pair" / "SKILL.md").write_text("stale\n", encoding="utf-8")
            build_dist.build_all(repo_root=REPO_ROOT, dist_root=d1)
            self.assertFalse((d1 / "stale-orphan-pair").exists())
            build_dist.build_all(repo_root=REPO_ROOT, dist_root=d2)
            self.assertEqual(
                build_dist.snapshot_tree_hashes(d1),
                build_dist.snapshot_tree_hashes(d2),
            )

    def test_standalone_bundles_run_in_isolated_pythonpath(self) -> None:
        providers = build_dist._discover_providers(REPO_ROOT)
        self.assertGreaterEqual(len(providers), 2)

        for prov_name, _, manifest in providers:
            skill_name = str(manifest["skill_name"])
            entrypoint = str(manifest["entrypoint"])
            bundle_src = REPO_ROOT / "dist" / skill_name
            self.assertTrue(bundle_src.is_dir(), f"Missing generated bundle: {bundle_src}")

            # Verify zero unresolved template placeholders across all Markdown files
            for md in bundle_src.rglob("*.md"):
                text = md.read_text(encoding="utf-8")
                self.assertEqual(_UNRESOLVED_RE.findall(text), [], f"Unresolved tokens in {md}")

            # Verify capability-gated omission for providers without fork
            skill_md = (bundle_src / "SKILL.md").read_text(encoding="utf-8")
            if not manifest.get("supports_fork", True):
                self.assertNotIn("- **`fork`**", skill_md)
            else:
                self.assertIn("- **`fork`**", skill_md)

            # Copy bundle completely outside monorepo and execute in clean PYTHONPATH
            with tempfile.TemporaryDirectory(prefix=f"isolated-{skill_name}-") as tmp:
                tmp_path = Path(tmp).resolve()
                isolated = tmp_path / skill_name
                shutil.copytree(bundle_src, isolated)
                fake_bin = tmp_path / f"fake_{prov_name}.py"
                fake_bin.write_text(f"#!{sys.executable}\nraise SystemExit(0)\n", encoding="utf-8")
                os.chmod(fake_bin, 0o755)
                work_dir = tmp_path / "work"
                work_dir.mkdir()

                script = isolated / "scripts" / entrypoint
                env = _clean_subproc_env()

                res_help = subprocess.run(
                    [sys.executable, str(script), "--help"],
                    cwd=str(work_dir),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(res_help.returncode, 0, f"{skill_name} --help failed: {res_help.stderr}")

                bin_flag = f"--{prov_name}-bin"
                res_dry = subprocess.run(
                    [
                        sys.executable,
                        str(script),
                        "start",
                        "--dry-run",
                        "--cwd",
                        str(work_dir),
                        bin_flag,
                        str(fake_bin),
                        "--prompt",
                        "hello isolated bundle",
                    ],
                    cwd=str(work_dir),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(
                    res_dry.returncode,
                    0,
                    f"{skill_name} isolated dry-run failed: stdout={res_dry.stdout} stderr={res_dry.stderr}",
                )

    def test_unified_cli_pair_bundle_when_present(self) -> None:
        bundle_src = REPO_ROOT / "dist" / "cli-pair"
        if not bundle_src.is_dir():
            return

        plugin_json = bundle_src / ".claude-plugin" / "plugin.json"
        self.assertTrue(plugin_json.is_file())
        parsed = json.loads(plugin_json.read_text(encoding="utf-8"))
        self.assertEqual(parsed["name"], "cli-pair")

        with tempfile.TemporaryDirectory(prefix="isolated-cli-pair-") as tmp:
            tmp_path = Path(tmp).resolve()
            isolated = tmp_path / "cli-pair"
            shutil.copytree(bundle_src, isolated)
            work_dir = tmp_path / "work"
            work_dir.mkdir()
            env = _clean_subproc_env()

            res_help = subprocess.run(
                [sys.executable, str(isolated / "scripts" / "cli_pair.py"), "--help"],
                cwd=str(work_dir),
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(res_help.returncode, 0, res_help.stderr)

            for prov in ("codex", "claude", "agy"):
                shim = isolated / "scripts" / f"{prov}_run.py"
                self.assertTrue(shim.is_file(), f"Missing shim {shim}")
                res_shim = subprocess.run(
                    [sys.executable, str(shim), "--help"],
                    cwd=str(work_dir),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(res_shim.returncode, 0, f"{prov} shim failed: {res_shim.stderr}")


if __name__ == "__main__":
    unittest.main()
