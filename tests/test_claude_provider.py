"""Offline stdlib-only unit and integration tests for `providers.claude` + `pair_core`."""

from __future__ import annotations

import base64
import contextlib
import ctypes
import email.message
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_DIR = REPO_ROOT / "core"
SCHEMAS_DIR = CORE_DIR / "schemas"
PROTOCOLS_DIR = CORE_DIR / "protocols"
PROVIDER_DIR = REPO_ROOT / "providers" / "claude"

for _p in (str(REPO_ROOT), str(CORE_DIR), str(REPO_ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _test_helpers import apply_isolated_home_env, isolated_test_home  # noqa: E402
import pair_core.common as core_common  # noqa: E402
import pair_core.contract as core_contract  # noqa: E402
import pair_core.git_ops as core_git_ops  # noqa: E402
import pair_core.ops as core_ops  # noqa: E402
import pair_core.receipts as core_receipts  # noqa: E402
import pair_core.watch as core_watch  # noqa: E402
import providers.claude as claude_pkg  # noqa: E402
import providers.claude.adapter as claude_adapter  # noqa: E402
import providers.claude.config as claude_config  # noqa: E402
import providers.claude.events as claude_events  # noqa: E402
import providers.claude.media as claude_media  # noqa: E402
import providers.claude.print_backend as claude_print  # noqa: E402
import providers.claude.runner as claude_runner  # noqa: E402
import providers.claude.stream_backend as claude_stream  # noqa: E402

_ISOLATED_ENV_KEYS: tuple[str, ...] = (
    "PAIR_CALL_STACK",
    "PAIR_MAX_DEPTH",
    "PAIR_ORIGIN_HOST",
    "ANTIGRAVITY_AGENT",
    "CLAUDECODE",
    "CODEX_THREAD_ID",
    "CODEX_SHELL",
    "CLAUDE_BIN",
    "CLAUDE_CONFIG_DIR",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_PAIR_RUNS_ROOT",
    "CLAUDE_PAIR_WORKTREES_ROOT",
    "CLI_PAIR_RUNS_ROOT",
    "CLI_PAIR_WORKTREES_ROOT",
    "CLI_PAIR_HOME",
)

_PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00"
_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
_GIF87A_BYTES = b"GIF87a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
_GIF89A_BYTES = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
_WEBP_BYTES = b"RIFF\x14\x00\x00\x00WEBPVP8 \x08\x00\x00\x00\x00\x00\x00\x00"


def _make_clean_env(extra: dict[str, str | None] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    for k in _ISOLATED_ENV_KEYS:
        env.pop(k, None)
    apply_isolated_home_env(env)
    if extra:
        for k, v in extra.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    return env


def _make_subprocess_env(extra: dict[str, str | None] | None = None) -> dict[str, str]:
    env = _make_clean_env(extra)
    py_parts = [str(REPO_ROOT), str(CORE_DIR)]
    existing_pp = env.get("PYTHONPATH")
    if existing_pp:
        py_parts.append(existing_pp)
    env["PYTHONPATH"] = os.pathsep.join(py_parts)
    return env


@contextlib.contextmanager
def _isolated_env(extra: dict[str, str | None] | None = None):
    cleaned = _make_clean_env(extra)
    with mock.patch.dict(os.environ, cleaned, clear=True):
        yield


def _write_executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    if sys.platform != "win32":
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _write_dummy_executable(tmp_dir: Path, stem: str = "fake_claude") -> Path:
    if sys.platform == "win32":
        return _write_executable(tmp_dir / f"{stem}.cmd", "@echo off\r\nexit /b 0\r\n")
    return _write_executable(tmp_dir / f"{stem}.sh", "#!/bin/sh\nexit 0\n")


def _write_python_executable(tmp_dir: Path, name: str, script_body: str) -> Path:
    script_path = tmp_dir / name
    if sys.platform == "win32":
        script_path.write_text(script_body.lstrip("\n"), encoding="utf-8")
        cmd_path = script_path.with_suffix(".cmd")
        cmd_path.write_text(f'@echo off\r\n"{sys.executable}" "{script_path}" %*\r\n', encoding="utf-8")
        return cmd_path
    return _write_executable(script_path, f"#!{sys.executable}\n" + script_body)


def _make_win_permission_error(winerror: int, msg: str) -> PermissionError:
    if sys.platform == "win32":
        return PermissionError(13, msg, None, winerror)
    err = PermissionError(13, msg)
    err.winerror = winerror  # type: ignore[attr-defined]
    return err


def _run_main_captured(
    argv: list[str],
    *,
    extra_env: dict[str, str | None] | None = None,
    isolate_env: bool = True,
    entrypoint: Path | None = None,
    prefix_args: tuple[str, ...] = (),
) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    ctx = _isolated_env(extra_env) if isolate_env else contextlib.nullcontext()
    with ctx, contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
        code = claude_adapter.main(argv, entrypoint=entrypoint, prefix_args=prefix_args)
    return code, stdout_buf.getvalue(), stderr_buf.getvalue()


def _init_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("line1\nline2\nline3\n", encoding="utf-8")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "app.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    (repo / "obsolete.py").write_text("old = True\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _make_http_error(
    url: str,
    code: int,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
) -> urllib.error.HTTPError:
    msg = email.message.Message()
    for k, v in (headers or {}).items():
        msg[k] = v
    return urllib.error.HTTPError(url, code, f"HTTP {code}", msg, io.BytesIO(body))


class CommandBuildAndConfigTests(unittest.TestCase):
    def test_capabilities_ops_config_and_provider_json_template_coverage(self) -> None:
        caps = claude_pkg.CAPABILITIES
        self.assertEqual(caps.name, "claude")
        self.assertEqual(caps.display_name, "Claude")
        self.assertEqual(caps.wrapper_session_flag, "--session-id")
        self.assertIn("--thread-id", caps.wrapper_session_aliases)
        self.assertEqual(caps.cli_resume_flag, "--resume")
        self.assertEqual(caps.default_backend, "print")
        self.assertEqual(caps.supported_backends, ("print", "stream"))
        self.assertTrue(caps.supports_fork)
        self.assertTrue(caps.supports_mid_turn_steer)
        self.assertTrue(caps.supports_interrupt)
        self.assertTrue(caps.supports_native_ephemeral)
        self.assertEqual(caps.entrypoint_name, "claude_run.py")
        self.assertEqual(caps.steerable_backend, "stream")

        ops_cfg = claude_pkg.get_ops_config()
        self.assertIsInstance(ops_cfg, core_ops.ProviderOpsConfig)
        self.assertEqual(ops_cfg.provider, "claude")
        self.assertEqual(ops_cfg.session_key, "session_id")
        self.assertTrue(ops_cfg.supports_mid_turn_steer)
        self.assertTrue(ops_cfg.supports_interrupt)

        provider_meta = json.loads((PROVIDER_DIR / "provider.json").read_text(encoding="utf-8"))
        self.assertEqual(provider_meta["name"], "claude")
        self.assertEqual(provider_meta["dispatch_cmd"], "claude_run.py")
        self.assertEqual(provider_meta["entrypoint"], "claude_run.py")
        self.assertTrue(provider_meta["supports_fork"])

        # Every {{PLACEHOLDER}} in core/protocols/*.tmpl.md must exist in provider.json
        placeholder_re = re.compile(r"\{\{([A-Z0-9_]+)\}\}")
        for tmpl_path in sorted(PROTOCOLS_DIR.glob("*.tmpl.md")):
            text = tmpl_path.read_text(encoding="utf-8")
            for token in placeholder_re.findall(text):
                key = token.lower()
                self.assertIn(
                    key,
                    provider_meta,
                    f"Missing placeholder key {key!r} for {tmpl_path.name} in providers/claude/provider.json",
                )

    def test_default_roots_unified_cli_pair_and_five_level_env_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).resolve()
            explicit_runs = t / "explicit-runs"
            explicit_wt = t / "explicit-wt"
            prov_runs = t / "prov-runs"
            prov_wt = t / "prov-wt"
            unified_runs = t / "unified-runs"
            unified_wt = t / "unified-wt"
            cli_home = t / "cli-home"

            # Level 5: unified default ~/.cli-pair/{runs,worktrees}/claude
            with _isolated_env():
                self.assertEqual(
                    claude_adapter.resolve_provider_runs_root("claude"),
                    (Path.home() / ".cli-pair" / "runs" / "claude").resolve(),
                )
                self.assertEqual(
                    claude_adapter.resolve_provider_worktrees_root("claude"),
                    (Path.home() / ".cli-pair" / "worktrees" / "claude").resolve(),
                )
                args_default = claude_adapter.parse_args(["runs"])
                self.assertEqual(
                    Path(args_default.runs_root),
                    (Path.home() / ".cli-pair" / "runs" / "claude").resolve(),
                )
                args_start = claude_adapter.parse_args(["start", "--cwd", tmp])
                self.assertEqual(
                    Path(args_start.worktrees_root),
                    (Path.home() / ".cli-pair" / "worktrees" / "claude").resolve(),
                )

            # Level 4: CLI_PAIR_HOME -> <home>/{runs,worktrees}/claude
            with _isolated_env({"CLI_PAIR_HOME": str(cli_home)}):
                self.assertEqual(
                    claude_adapter.resolve_provider_runs_root("claude"),
                    cli_home / "runs" / "claude",
                )
                self.assertEqual(
                    claude_adapter.resolve_provider_worktrees_root("claude"),
                    cli_home / "worktrees" / "claude",
                )
                args_home = claude_adapter.parse_args(["runs"])
                self.assertEqual(Path(args_home.runs_root), cli_home / "runs" / "claude")

            # Level 3: CLI_PAIR_{RUNS,WORKTREES}_ROOT -> <root>/claude
            with _isolated_env(
                {
                    "CLI_PAIR_HOME": str(cli_home),
                    "CLI_PAIR_RUNS_ROOT": str(unified_runs),
                    "CLI_PAIR_WORKTREES_ROOT": str(unified_wt),
                }
            ):
                self.assertEqual(
                    claude_adapter.resolve_provider_runs_root("claude"),
                    unified_runs / "claude",
                )
                self.assertEqual(
                    claude_adapter.resolve_provider_worktrees_root("claude"),
                    unified_wt / "claude",
                )

            # Level 2: backward-compatible CLAUDE_PAIR_{RUNS,WORKTREES}_ROOT wins over CLI_PAIR_*
            with _isolated_env(
                {
                    "CLI_PAIR_HOME": str(cli_home),
                    "CLI_PAIR_RUNS_ROOT": str(unified_runs),
                    "CLI_PAIR_WORKTREES_ROOT": str(unified_wt),
                    "CLAUDE_PAIR_RUNS_ROOT": str(prov_runs),
                    "CLAUDE_PAIR_WORKTREES_ROOT": str(prov_wt),
                }
            ):
                self.assertEqual(claude_adapter.resolve_provider_runs_root("claude"), prov_runs)
                self.assertEqual(claude_adapter.resolve_provider_worktrees_root("claude"), prov_wt)
                args_prov = claude_adapter.parse_args(["start", "--cwd", tmp])
                self.assertEqual(Path(args_prov.worktrees_root), prov_wt)

                # Level 1: explicit argument overrides everything
                self.assertEqual(
                    claude_adapter.resolve_provider_runs_root("claude", explicit=explicit_runs),
                    explicit_runs,
                )
                self.assertEqual(
                    claude_adapter.resolve_provider_worktrees_root("claude", explicit=explicit_wt),
                    explicit_wt,
                )

            # Whitespace-only provider env falls back cleanly
            with _isolated_env(
                {
                    "CLAUDE_PAIR_RUNS_ROOT": "   ",
                    "CLAUDE_PAIR_WORKTREES_ROOT": "~/custom-wt-root",
                }
            ):
                self.assertEqual(
                    claude_adapter.resolve_provider_runs_root("claude"),
                    (Path.home() / ".cli-pair" / "runs" / "claude").resolve(),
                )
                self.assertEqual(
                    claude_adapter.resolve_provider_worktrees_root("claude"),
                    (Path.home() / "custom-wt-root").resolve(),
                )

            # Subprocess clean-import verification
            probe = (
                "import json; "
                "from providers.claude import adapter; "
                "print(json.dumps({"
                "'runs': str(adapter.resolve_provider_runs_root('claude')), "
                "'wt': str(adapter.resolve_provider_worktrees_root('claude'))"
                "}))"
            )
            res_def = subprocess.run(
                [sys.executable, "-c", probe],
                env=_make_subprocess_env(),
                capture_output=True,
                text=True,
                check=True,
            )
            parsed_def = json.loads(res_def.stdout)
            expected_home = isolated_test_home()
            self.assertEqual(Path(parsed_def["runs"]), (expected_home / ".cli-pair" / "runs" / "claude").resolve())
            self.assertEqual(Path(parsed_def["wt"]), (expected_home / ".cli-pair" / "worktrees" / "claude").resolve())

            res_ovr = subprocess.run(
                [sys.executable, "-c", probe],
                env=_make_subprocess_env(
                    {
                        "CLAUDE_PAIR_RUNS_ROOT": str(prov_runs),
                        "CLAUDE_PAIR_WORKTREES_ROOT": str(prov_wt),
                    }
                ),
                capture_output=True,
                text=True,
                check=True,
            )
            parsed_ovr = json.loads(res_ovr.stdout)
            self.assertEqual(parsed_ovr["runs"], str(prov_runs))
            self.assertEqual(parsed_ovr["wt"], str(prov_wt))

    def test_build_command_actions_modes_backends_and_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            extra_dir = tmp_path / "extra"
            extra_dir.mkdir()
            img1 = tmp_path / "shot.png"
            img1.write_bytes(_PNG_BYTES)
            schema_obj = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}

            # 1. start (default print, workspace-write, headless isolation, user-only trust)
            args = claude_adapter.parse_args(
                [
                    "start",
                    "--cwd",
                    tmp,
                    "--model",
                    "opus",
                    "--effort",
                    "high",
                    "--fallback-model",
                    "sonnet",
                    "--max-budget-usd",
                    "2.5",
                    "--ephemeral",
                    "--add-dir",
                    str(extra_dir),
                    "--mcp-config",
                    "/tmp/mcp1.json",
                    "--mcp-config",
                    '{"mcpServers":{}}',
                    "--allowed-tools",
                    "Read,Glob",
                    "--allowed-tools",
                    "Bash(pytest *)",
                    "--disallowed-tools",
                    "WebFetch,EnterWorktree",
                    "--append-system-prompt",
                    "Be concise.",
                    "--worktree",
                ]
            )
            cmd = claude_adapter.build_command(
                args,
                "/bin/claude",
                tmp_path,
                schema_obj=schema_obj,
                effective_settings_arg="/tmp/effective.json",
            )
            self.assertEqual(cmd[:5], ["/bin/claude", "-p", "--output-format", "stream-json", "--verbose"])
            self.assertNotIn("--input-format", cmd)
            self.assertNotIn("--include-partial-messages", cmd)
            self.assertNotIn("--worktree", cmd)
            self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "acceptEdits")
            self.assertEqual(cmd[cmd.index("--permission-prompts") + 1], "none")
            self.assertIn("--no-chrome", cmd)
            self.assertIn("--strict-mcp-config", cmd)
            self.assertEqual(cmd[cmd.index("--setting-sources") + 1], "user")
            self.assertEqual(cmd[cmd.index("--model") + 1], "opus")
            self.assertEqual(cmd[cmd.index("--effort") + 1], "high")
            self.assertEqual(cmd[cmd.index("--fallback-model") + 1], "sonnet")
            self.assertEqual(cmd[cmd.index("--max-budget-usd") + 1], "2.5")
            self.assertIn("--no-session-persistence", cmd)
            self.assertEqual(cmd[cmd.index("--add-dir") + 1], str(extra_dir.resolve()))
            self.assertEqual(cmd[cmd.index("--append-system-prompt") + 1], "Be concise.")
            self.assertEqual(cmd[cmd.index("--settings") + 1], "/tmp/effective.json")
            self.assertEqual(
                cmd[cmd.index("--json-schema") + 1],
                json.dumps(schema_obj, ensure_ascii=False, separators=(",", ":")),
            )
            self.assertEqual(cmd.count("--mcp-config"), 2)
            self.assertEqual(
                cmd[cmd.index("--disallowedTools") + 1],
                "EnterWorktree,ExitWorktree,WebFetch",
            )
            self.assertEqual(cmd[cmd.index("--allowedTools") + 1], "Read,Glob,Bash(pytest *)")

            # 2. print + --image auto-enables --input-format stream-json; --no-native-json-schema omits --json-schema
            args_img = claude_adapter.parse_args(
                ["start", "--cwd", tmp, "--image", str(img1), "--no-native-json-schema"]
            )
            cmd_img = claude_adapter.build_command(
                args_img,
                "/bin/claude",
                tmp_path,
                schema_obj=schema_obj,
                images=[img1.resolve()],
            )
            self.assertEqual(cmd_img[cmd_img.index("--input-format") + 1], "stream-json")
            self.assertNotIn("--include-partial-messages", cmd_img)
            self.assertNotIn("--json-schema", cmd_img)

            # 3. read-only mode + --allow-desktop + --trust
            args_ro = claude_adapter.parse_args(
                [
                    "start",
                    "--cwd",
                    tmp,
                    "--mode",
                    "read-only",
                    "--allow-desktop",
                    "--trust",
                    "--allowed-tools",
                    "WebSearch",
                    "--disallowed-tools",
                    "WebFetch",
                ]
            )
            cmd_ro = claude_adapter.build_command(args_ro, "/bin/claude", tmp_path)
            self.assertEqual(cmd_ro[cmd_ro.index("--permission-mode") + 1], "dontAsk")
            self.assertEqual(cmd_ro[cmd_ro.index("--permission-prompts") + 1], "none")
            self.assertNotIn("--no-chrome", cmd_ro)
            self.assertNotIn("--strict-mcp-config", cmd_ro)
            self.assertNotIn("--setting-sources", cmd_ro)
            ro_disallowed = cmd_ro[cmd_ro.index("--disallowedTools") + 1].split(",")
            for tool in claude_config.READ_ONLY_DISALLOWED_TOOLS:
                self.assertIn(tool, ro_disallowed)
            self.assertIn("WebFetch", ro_disallowed)
            ro_allowed = cmd_ro[cmd_ro.index("--allowedTools") + 1].split(",")
            for tool in claude_config.READ_ONLY_ALLOWED_TOOLS:
                self.assertIn(tool, ro_allowed)
            self.assertIn("WebSearch", ro_allowed)

            # 4. full-access mode + --backend stream (keeps native worktree tools disabled)
            args_full = claude_adapter.parse_args(
                ["start", "--cwd", tmp, "--mode", "full-access", "--backend", "stream"]
            )
            cmd_full = claude_adapter.build_command(args_full, "/bin/claude", tmp_path)
            self.assertEqual(cmd_full[cmd_full.index("--input-format") + 1], "stream-json")
            self.assertIn("--include-partial-messages", cmd_full)
            self.assertEqual(cmd_full[cmd_full.index("--permission-mode") + 1], "bypassPermissions")
            self.assertIn("--dangerously-skip-permissions", cmd_full)
            self.assertEqual(
                cmd_full[cmd_full.index("--disallowedTools") + 1].split(","),
                list(claude_config.HEADLESS_BLOCKED_TOOLS),
            )
            self.assertNotIn("--allowedTools", cmd_full)

            # 5. resume with --session-id AND with --thread-id alias
            args_res1 = claude_adapter.parse_args(["resume", "--cwd", tmp, "--session-id", "sid-abc"])
            args_res2 = claude_adapter.parse_args(["resume", "--cwd", tmp, "--thread-id", "sid-xyz"])
            self.assertEqual(args_res1.session_id, "sid-abc")
            self.assertEqual(args_res2.session_id, "sid-xyz")
            cmd_res1 = claude_adapter.build_command(args_res1, "/bin/claude", tmp_path)
            cmd_res2 = claude_adapter.build_command(args_res2, "/bin/claude", tmp_path)
            self.assertEqual(cmd_res1[cmd_res1.index("--resume") + 1], "sid-abc")
            self.assertNotIn("--fork-session", cmd_res1)
            self.assertEqual(cmd_res2[cmd_res2.index("--resume") + 1], "sid-xyz")

            # 6. fork with --session-id and --thread-id alias
            args_fork1 = claude_adapter.parse_args(["fork", "--cwd", tmp, "--session-id", "src-1"])
            args_fork2 = claude_adapter.parse_args(["fork", "--cwd", tmp, "--thread-id", "src-2"])
            self.assertEqual(args_fork1.session_id, "src-1")
            self.assertEqual(args_fork2.session_id, "src-2")
            cmd_fork1 = claude_adapter.build_command(args_fork1, "/bin/claude", tmp_path)
            cmd_fork2 = claude_adapter.build_command(args_fork2, "/bin/claude", tmp_path)
            self.assertEqual(cmd_fork1[cmd_fork1.index("--resume") + 1], "src-1")
            self.assertIn("--fork-session", cmd_fork1)
            self.assertEqual(cmd_fork2[cmd_fork2.index("--resume") + 1], "src-2")
            self.assertIn("--fork-session", cmd_fork2)

    def test_build_effective_settings_posix_sandbox_merge_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp) / "workspace"
            extra = Path(tmp) / "shared"
            subdir = cwd / "sub"
            cwd.mkdir()
            extra.mkdir()
            subdir.mkdir()
            settings_file = Path(tmp) / "user_settings.json"
            settings_file.write_text(
                json.dumps(
                    {
                        "env": {"FOO": "bar"},
                        "sandbox": {
                            "filesystem": {
                                "allowWrite": [str(subdir)],
                                "denyRead": ["/tmp/secret"],
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            ro_settings_file = Path(tmp) / "ro_user_settings.json"
            ro_settings_file.write_text(
                json.dumps(
                    {
                        "env": {"FOO": "bar"},
                        "sandbox": {
                            "filesystem": {
                                "denyWrite": ["/tmp/secret"],
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )

            with mock.patch.object(claude_config.sys, "platform", "darwin"):
                eff_ww = claude_adapter.build_effective_settings(
                    "workspace-write",
                    cwd,
                    extra_dirs=[extra],
                    user_settings=str(settings_file),
                )
                assert eff_ww is not None
                self.assertIs(eff_ww["sandbox"]["enabled"], True)
                self.assertIs(eff_ww["sandbox"]["autoAllowBashIfSandboxed"], True)
                self.assertIs(eff_ww["sandbox"]["network"]["allowLocalBinding"], False)
                self.assertEqual(
                    eff_ww["sandbox"]["filesystem"]["allowWrite"],
                    [str(cwd), str(extra), str(subdir)],
                )
                self.assertEqual(eff_ww["sandbox"]["filesystem"]["denyRead"], ["/tmp/secret"])
                self.assertEqual(eff_ww["env"], {"FOO": "bar"})

                eff_ro = claude_adapter.build_effective_settings(
                    "read-only",
                    cwd,
                    user_settings=str(ro_settings_file),
                )
                assert eff_ro is not None
                self.assertIs(eff_ro["sandbox"]["enabled"], True)
                self.assertIs(eff_ro["sandbox"]["autoAllowBashIfSandboxed"], False)
                self.assertIs(eff_ro["sandbox"]["network"]["allowLocalBinding"], False)
                self.assertEqual(
                    eff_ro["sandbox"]["filesystem"]["denyWrite"],
                    [str(cwd), "/tmp/secret"],
                )

                # Weakening wrapper sandbox keys MUST be rejected unless --no-sandbox is passed
                with self.assertRaises(ValueError):
                    claude_adapter.build_effective_settings(
                        "workspace-write", cwd, user_settings='{"sandbox":{"enabled":false}}'
                    )
                with self.assertRaises(ValueError):
                    claude_adapter.build_effective_settings(
                        "workspace-write",
                        cwd,
                        user_settings='{"sandbox":{"filesystem":{"allowWrite":["/"]}}}',
                    )
                with self.assertRaises(ValueError):
                    claude_adapter.build_effective_settings(
                        "workspace-write",
                        cwd,
                        user_settings='{"sandbox":{"network":{"allowLocalBinding":true}}}',
                    )
                with self.assertRaises(ValueError):
                    claude_adapter.build_effective_settings(
                        "read-only",
                        cwd,
                        user_settings='{"sandbox":{"autoAllowBashIfSandboxed":true}}',
                    )
                with self.assertRaises(ValueError):
                    claude_adapter.build_effective_settings(
                        "read-only",
                        cwd,
                        user_settings=json.dumps({"sandbox": {"filesystem": {"allowWrite": [str(cwd)]}}}),
                    )

                self.assertIsNone(claude_adapter.build_effective_settings("full-access", cwd))
                eff_fa = claude_adapter.build_effective_settings(
                    "full-access",
                    cwd,
                    user_settings='{"sandbox":{"enabled":false},"custom":1}',
                )
                self.assertEqual(eff_fa, {"sandbox": {"enabled": False}, "custom": 1})

                self.assertIsNone(
                    claude_adapter.build_effective_settings("workspace-write", cwd, disable_sandbox=True)
                )
                eff_ns = claude_adapter.build_effective_settings(
                    "workspace-write",
                    cwd,
                    user_settings='{"sandbox":{"enabled":false}}',
                    disable_sandbox=True,
                )
                self.assertEqual(eff_ns, {"sandbox": {"enabled": False}})

            with mock.patch.object(claude_config.sys, "platform", "win32"):
                self.assertIsNone(claude_adapter.build_effective_settings("workspace-write", cwd))
                self.assertEqual(
                    claude_adapter.build_effective_settings("workspace-write", cwd, user_settings='{"a":1}'),
                    {"a": 1},
                )

            with self.assertRaises(ValueError):
                claude_adapter.build_effective_settings("workspace-write", cwd, user_settings="{not-json")
            with self.assertRaises(ValueError):
                claude_adapter.build_effective_settings("workspace-write", cwd, user_settings="[1, 2, 3]")
            with self.assertRaises(FileNotFoundError):
                claude_adapter.build_effective_settings(
                    "workspace-write", cwd, user_settings=str(Path(tmp) / "missing.json")
                )
            bad_json_file = Path(tmp) / "bad.json"
            bad_json_file.write_text("{broken", encoding="utf-8")
            with self.assertRaises(ValueError):
                claude_adapter.build_effective_settings("workspace-write", cwd, user_settings=str(bad_json_file))
            arr_json_file = Path(tmp) / "arr.json"
            arr_json_file.write_text('["not", "an", "object"]', encoding="utf-8")
            with self.assertRaises(ValueError):
                claude_adapter.build_effective_settings("workspace-write", cwd, user_settings=str(arr_json_file))
            with self.assertRaises(ValueError):
                claude_adapter.build_effective_settings("invalid-mode", cwd)

            cfg_dir = Path(tmp) / "claude_home"
            cfg_dir.mkdir()
            (cfg_dir / "settings.json").write_text(
                json.dumps({"model": "sonnet", "env": {"A": "1", "B": "2"}}),
                encoding="utf-8",
            )
            with _isolated_env({"CLAUDE_CONFIG_DIR": str(cfg_dir)}):
                merged_cfg = claude_adapter.load_claude_settings('{"env":{"B":"override","C":"3"}}')
                self.assertEqual(merged_cfg, {"model": "sonnet", "env": {"A": "1", "B": "override", "C": "3"}})

    def test_resolve_preflight_targets_and_network_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "claude_cfg"
            cfg_dir.mkdir()
            base_settings = cfg_dir / "settings.json"

            with _isolated_env({"CLAUDE_CONFIG_DIR": str(cfg_dir)}):
                targets, skip = claude_adapter.resolve_preflight_targets()
                self.assertEqual(targets, ("https://api.anthropic.com/v1/messages",))
                self.assertIsNone(skip)

            base_settings.write_text(
                json.dumps({"env": {"ANTHROPIC_BASE_URL": "https://base.example"}}),
                encoding="utf-8",
            )
            with _isolated_env({"CLAUDE_CONFIG_DIR": str(cfg_dir)}):
                targets, skip = claude_adapter.resolve_preflight_targets()
                self.assertIsNone(skip)
                self.assertEqual(targets, ("https://base.example/v1/messages", "https://base.example"))

            with _isolated_env(
                {
                    "CLAUDE_CONFIG_DIR": str(cfg_dir),
                    "ANTHROPIC_BASE_URL": "https://env.example/v1/",
                }
            ):
                targets, skip = claude_adapter.resolve_preflight_targets()
                self.assertIsNone(skip)
                self.assertEqual(
                    targets,
                    ("https://env.example/v1/messages", "https://env.example/v1", "https://env.example"),
                )

                targets_ovr, skip_ovr = claude_adapter.resolve_preflight_targets(
                    settings_arg='{"env":{"ANTHROPIC_BASE_URL":"https://explicit.example/api"}}'
                )
                self.assertIsNone(skip_ovr)
                self.assertEqual(
                    targets_ovr,
                    (
                        "https://explicit.example/api/v1/messages",
                        "https://explicit.example/api",
                        "https://explicit.example",
                    ),
                )

            for flag, val in (
                ("CLAUDE_CODE_USE_BEDROCK", "1"),
                ("CLAUDE_CODE_USE_VERTEX", "true"),
                ("CLAUDE_CODE_USE_FOUNDRY", "yes"),
            ):
                with _isolated_env({"CLAUDE_CONFIG_DIR": str(cfg_dir), flag: val}):
                    targets, skip = claude_adapter.resolve_preflight_targets()
                    self.assertEqual(targets, ())
                    self.assertIsNotNone(skip)
                    assert skip is not None
                    self.assertIn(flag, skip)
                    with mock.patch.object(
                        claude_config.urllib.request,
                        "urlopen",
                        side_effect=AssertionError("urlopen must not run when cloud provider skips preflight"),
                    ):
                        ok, detail = claude_adapter.preflight_network_check()
                    self.assertTrue(ok)
                    self.assertIn(flag, detail)

            base_settings.write_text(
                json.dumps({"env": {"CLAUDE_CODE_USE_BEDROCK": "1"}}),
                encoding="utf-8",
            )
            with _isolated_env({"CLAUDE_CONFIG_DIR": str(cfg_dir)}):
                targets, skip = claude_adapter.resolve_preflight_targets(
                    settings_arg='{"env":{"CLAUDE_CODE_USE_BEDROCK":"0"}}'
                )
                self.assertIsNone(skip)
                self.assertEqual(targets, ("https://api.anthropic.com/v1/messages",))

            base_settings.write_text("{}", encoding="utf-8")
            with _isolated_env({"CLAUDE_CONFIG_DIR": str(cfg_dir)}):
                for code in (401, 405):
                    err = _make_http_error("https://api.anthropic.com/v1/messages", code, b'{"error":"auth"}')
                    with mock.patch.object(claude_config.urllib.request, "urlopen", side_effect=err):
                        ok, detail = claude_adapter.preflight_network_check()
                    self.assertTrue(ok)
                    self.assertIn(f"HTTP {code}", detail)

                err_407 = _make_http_error("https://api.anthropic.com/v1/messages", 407, b"Proxy Auth Required")
                with mock.patch.object(claude_config.urllib.request, "urlopen", side_effect=err_407):
                    ok, detail = claude_adapter.preflight_network_check()
                self.assertFalse(ok)
                self.assertIn("HTTP 407", detail)

                err_pol = _make_http_error(
                    "https://api.anthropic.com/v1/messages",
                    403,
                    b"Host is not allowed by policy",
                )
                with mock.patch.object(claude_config.urllib.request, "urlopen", side_effect=err_pol):
                    ok, detail = claude_adapter.preflight_network_check()
                self.assertFalse(ok)
                self.assertIn("not allowed by policy", detail.lower())

                err_503_local = _make_http_error("https://api.anthropic.com/v1/messages", 503, b"")
                with mock.patch.object(claude_config.urllib.request, "urlopen", side_effect=err_503_local):
                    ok, _ = claude_adapter.preflight_network_check()
                self.assertFalse(ok)

                err_503_upstream = _make_http_error(
                    "https://api.anthropic.com/v1/messages",
                    503,
                    b"overloaded",
                    headers={"cf-ray": "abc123"},
                )
                with mock.patch.object(claude_config.urllib.request, "urlopen", side_effect=err_503_upstream):
                    ok, detail = claude_adapter.preflight_network_check()
                self.assertTrue(ok)
                self.assertIn("HTTP 503", detail)

                with mock.patch.object(
                    claude_config.urllib.request, "urlopen", side_effect=urllib.error.URLError("offline")
                ):
                    ok, detail = claude_adapter.preflight_network_check()
                self.assertFalse(ok)
                self.assertIn("offline", detail)

    def test_validation_rejects_invalid_flags_and_combinations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_bin = _write_dummy_executable(tmp_path, "fake_claude")
            custom_schema = tmp_path / "custom.json"
            custom_schema.write_text('{"type": "object"}', encoding="utf-8")

            code, _, err = _run_main_captured(
                [
                    "resume",
                    "--cwd",
                    tmp,
                    "--session-id",
                    "sid-1",
                    "--worktree",
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "hi",
                    "--no-preflight",
                ]
            )
            self.assertEqual(code, 2)
            self.assertIn("--worktree cannot be used with `resume`", err)

            code, _, err = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    tmp,
                    "--timeout",
                    "-10",
                    "--claude-bin",
                    str(fake_bin),
                    "--dry-run",
                ]
            )
            self.assertEqual(code, 2)
            self.assertIn("--timeout must be >= 0", err)

            code, _, err = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    tmp,
                    "--idle-timeout",
                    "-0.5",
                    "--claude-bin",
                    str(fake_bin),
                    "--dry-run",
                ]
            )
            self.assertEqual(code, 2)
            self.assertIn("--idle-timeout must be >= 0", err)

            for bad_budget in ("0", "-1.25"):
                code, _, err = _run_main_captured(
                    [
                        "start",
                        "--cwd",
                        tmp,
                        "--max-budget-usd",
                        bad_budget,
                        "--claude-bin",
                        str(fake_bin),
                        "--dry-run",
                    ]
                )
                self.assertEqual(code, 2)
                self.assertIn("--max-budget-usd must be > 0", err)

            code, _, err = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    tmp,
                    "--receipt",
                    "review",
                    "--output-schema",
                    str(custom_schema),
                    "--claude-bin",
                    str(fake_bin),
                    "--dry-run",
                ]
            )
            self.assertEqual(code, 2)
            self.assertIn("not both", err)

            code, _, err = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    tmp,
                    "--worktree",
                    "--claude-bin",
                    str(fake_bin),
                    "--dry-run",
                ]
            )
            self.assertEqual(code, 2)
            self.assertIn("--worktree requires --cwd to be inside a Git repository", err)

            empty_repo = tmp_path / "empty_git"
            empty_repo.mkdir()
            subprocess.run(["git", "init"], cwd=empty_repo, check=True, capture_output=True)
            code, _, err = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(empty_repo),
                    "--worktree",
                    "--claude-bin",
                    str(fake_bin),
                    "--dry-run",
                ]
            )
            self.assertEqual(code, 2)
            self.assertIn("requires at least one commit (HEAD)", err)

            bad_settings_dir = tmp_path / "should_not_exist_settings"
            code, _, err = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    tmp,
                    "--settings",
                    "{not-valid-json",
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "hello",
                    "--no-preflight",
                    "--run-dir",
                    str(bad_settings_dir),
                ]
            )
            self.assertEqual(code, 2)
            self.assertIn("Invalid inline JSON for --settings", err)
            self.assertFalse(bad_settings_dir.exists())

            run_dir = tmp_path / "should_not_exist"
            with mock.patch.object(
                claude_runner, "preflight_network_check", return_value=(False, "api.anthropic.com: HTTP 407")
            ):
                code, _, err = _run_main_captured(
                    [
                        "start",
                        "--cwd",
                        tmp,
                        "--claude-bin",
                        str(fake_bin),
                        "--prompt",
                        "hello",
                        "--run-dir",
                        str(run_dir),
                    ]
                )
            self.assertEqual(code, 3)
            self.assertIn("preflight failed", err)
            self.assertFalse(run_dir.exists())


class RecursionGuardAndMediaTests(unittest.TestCase):
    def test_check_recursion_guard_and_build_child_env(self) -> None:
        with _isolated_env():
            self.assertEqual(claude_adapter.check_recursion_guard("claude"), ["claude"])

        for stack_val in ("claude", "agy:claude", "codex:claude:agy"):
            with _isolated_env({"PAIR_CALL_STACK": stack_val, "PAIR_MAX_DEPTH": "5"}):
                with self.assertRaises(RuntimeError) as ctx:
                    claude_adapter.check_recursion_guard("claude")
                self.assertIn("PAIR_CALL_STACK", str(ctx.exception))

        for max_depth in (None, "1"):
            with _isolated_env({"PAIR_CALL_STACK": "agy", "PAIR_MAX_DEPTH": max_depth}):
                with self.assertRaises(RuntimeError) as ctx:
                    claude_adapter.check_recursion_guard("claude")
                self.assertIn("PAIR_MAX_DEPTH", str(ctx.exception))

        with _isolated_env({"PAIR_CALL_STACK": "agy", "PAIR_MAX_DEPTH": "2"}):
            self.assertEqual(claude_adapter.check_recursion_guard("claude"), ["agy", "claude"])
        with _isolated_env({"PAIR_CALL_STACK": "agy:codex", "PAIR_MAX_DEPTH": "2"}), self.assertRaises(RuntimeError):
            claude_adapter.check_recursion_guard("claude")

        with _isolated_env({"PAIR_CALL_STACK": "agy:claude", "PAIR_MAX_DEPTH": "1"}):
            self.assertEqual(
                claude_adapter.check_recursion_guard("claude", allow_nested=True),
                ["agy", "claude", "claude"],
            )

        # build_child_env strips ALL host markers and sets PAIR_CALL_STACK
        with _isolated_env(
            {
                "CLAUDECODE": "1",
                "ANTIGRAVITY_AGENT": "1",
                "CODEX_THREAD_ID": "tid-1",
                "CODEX_SHELL": "1",
                "KEEP_ME": "yes",
            }
        ):
            child_env = claude_adapter.build_child_env(["agy", "claude"])
            for marker in core_common.HOST_MARKER_ENV_KEYS:
                self.assertNotIn(marker, child_env)
            self.assertEqual(child_env["PAIR_CALL_STACK"], "agy:claude")
            self.assertEqual(child_env["KEEP_ME"], "yes")

        with _isolated_env({"ClaudeCode": "1", "Antigravity_Agent": "1"}), mock.patch.object(
            core_common.sys, "platform", "win32"
        ):
            child_env_win = claude_adapter.build_child_env(["claude"])
            self.assertNotIn("ClaudeCode", child_env_win)
            self.assertNotIn("Antigravity_Agent", child_env_win)
            self.assertEqual(child_env_win["PAIR_CALL_STACK"], "claude")

    def test_hop1_host_self_detection_blocks_claude_and_scrubs_markers(self) -> None:
        # Hop 1: CLAUDECODE=1 blocks invoking claude unless --allow-nested
        with _isolated_env({"CLAUDECODE": "1"}):
            with self.assertRaises(RuntimeError) as ctx:
                claude_adapter.check_recursion_guard("claude")
            self.assertIn("self-invocation of 'claude'", str(ctx.exception))
            self.assertEqual(
                claude_adapter.check_recursion_guard("claude", allow_nested=True),
                ["claude", "claude"],
            )

        # End-to-end: CLAUDECODE=1 exits 2 before creating run_dir or spawning binary
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sentinel = tmp_path / "spawned.txt"
            fake_bin = _write_python_executable(
                tmp_path,
                "fake_hop1.py",
                """
import json, os
with open(os.environ["SENTINEL_PATH"], "w", encoding="utf-8") as f:
    json.dump({
        "stack": os.environ.get("PAIR_CALL_STACK"),
        "origin": os.environ.get("PAIR_ORIGIN_HOST"),
        "has_claudecode": "CLAUDECODE" in os.environ,
        "has_agy": "ANTIGRAVITY_AGENT" in os.environ,
        "has_codex_shell": "CODEX_SHELL" in os.environ,
    }, f)
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-hop1"}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok"}), flush=True)
""",
            )
            run_blocked = tmp_path / "run_self_blocked"
            rc, _, err = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(tmp_path),
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "hello",
                    "--no-preflight",
                    "--run-dir",
                    str(run_blocked),
                ],
                extra_env={"CLAUDECODE": "1", "SENTINEL_PATH": str(sentinel)},
            )
            self.assertEqual(rc, 2)
            self.assertIn("self-invocation of 'claude'", err)
            self.assertFalse(run_blocked.exists())
            self.assertFalse(sentinel.exists())

            # Hop 1 from Antigravity host seeds PAIR_CALL_STACK=agy:claude, PAIR_ORIGIN_HOST=agy,
            # and scrubs ANTIGRAVITY_AGENT / CODEX_SHELL before spawning Claude
            run_from_agy = tmp_path / "run_from_agy"
            rc2, _, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(tmp_path),
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "hello",
                    "--no-preflight",
                    "--run-dir",
                    str(run_from_agy),
                ],
                extra_env={
                    "ANTIGRAVITY_AGENT": "1",
                    "CODEX_SHELL": "1",
                    "SENTINEL_PATH": str(sentinel),
                },
            )
            self.assertEqual(rc2, 0)
            captured = json.loads(sentinel.read_text(encoding="utf-8"))
            self.assertEqual(captured["stack"], "agy:claude")
            self.assertEqual(captured["origin"], "agy")
            self.assertFalse(captured["has_claudecode"])
            self.assertFalse(captured["has_agy"])
            self.assertFalse(captured["has_codex_shell"])

    def test_providers_claude_media_isolation_from_pair_core(self) -> None:
        # Anthropic base64 image encoding lives strictly in providers.claude.media, not pair_core.common
        self.assertFalse(hasattr(core_common, "DEFAULT_MAX_IMAGE_BYTES"))
        self.assertFalse(hasattr(core_common, "encode_image_to_content_block"))
        self.assertFalse(hasattr(core_common, "build_user_message_payload"))
        self.assertFalse(hasattr(core_common, "_detect_image_mime"))

        self.assertTrue(hasattr(claude_media, "DEFAULT_MAX_IMAGE_BYTES"))
        self.assertTrue(hasattr(claude_media, "_IMAGE_EXT_MIME"))
        self.assertTrue(hasattr(claude_media, "_detect_image_mime"))
        self.assertTrue(hasattr(claude_media, "encode_image_to_content_block"))
        self.assertTrue(hasattr(claude_media, "build_user_message_payload"))
        self.assertIs(claude_adapter.encode_image_to_content_block, claude_media.encode_image_to_content_block)
        self.assertIs(claude_adapter.build_user_message_payload, claude_media.build_user_message_payload)

    def test_encode_image_and_build_user_message_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            cases = [
                ("magic_png.bin", _PNG_BYTES, "image/png"),
                ("magic_jpg.bin", _JPEG_BYTES, "image/jpeg"),
                ("magic_gif87.bin", _GIF87A_BYTES, "image/gif"),
                ("magic_gif89.bin", _GIF89A_BYTES, "image/gif"),
                ("magic_webp.bin", _WEBP_BYTES, "image/webp"),
            ]
            for fname, raw, expected_mime in cases:
                p = tmp_path / fname
                p.write_bytes(raw)
                block = claude_media.encode_image_to_content_block(p)
                self.assertEqual(block["type"], "image")
                self.assertEqual(block["source"]["type"], "base64")
                self.assertEqual(block["source"]["media_type"], expected_mime)
                self.assertEqual(base64.b64decode(block["source"]["data"]), raw)

            for ext, expected_mime in (
                (".png", "image/png"),
                (".jpg", "image/jpeg"),
                (".jpeg", "image/jpeg"),
                (".gif", "image/gif"),
                (".webp", "image/webp"),
            ):
                p = tmp_path / f"fallback{ext}"
                p.write_bytes(b"synthetic-image-data")
                block = claude_media.encode_image_to_content_block(p)
                self.assertEqual(block["source"]["media_type"], expected_mime)

            bad_img = tmp_path / "unsupported.bmp"
            bad_img.write_bytes(b"BM\x00\x00\x00\x00")
            with self.assertRaises(ValueError) as ctx:
                claude_media.encode_image_to_content_block(bad_img)
            self.assertIn("Unsupported image format", str(ctx.exception))

            with self.assertRaises(FileNotFoundError):
                claude_media.encode_image_to_content_block(tmp_path / "does_not_exist.png")

            big_img = tmp_path / "big.png"
            big_img.write_bytes(_PNG_BYTES + b"\x00" * 100)
            with mock.patch.object(claude_media, "DEFAULT_MAX_IMAGE_BYTES", 32):
                with self.assertRaises(ValueError) as ctx:
                    claude_media.encode_image_to_content_block(big_img)
                self.assertIn("exceeds 32 byte limit", str(ctx.exception))

            text_only = claude_media.build_user_message_payload("Review this")
            self.assertEqual(
                text_only,
                {"type": "user", "message": {"role": "user", "content": "Review this"}},
            )

            png_path = tmp_path / "ui.png"
            png_path.write_bytes(_PNG_BYTES)
            webp_path = tmp_path / "ui.webp"
            webp_path.write_bytes(_WEBP_BYTES)
            multi = claude_media.build_user_message_payload("Compare layouts", [png_path, webp_path])
            self.assertEqual(multi["type"], "user")
            self.assertEqual(multi["message"]["role"], "user")
            blocks = multi["message"]["content"]
            self.assertEqual(len(blocks), 3)
            self.assertEqual(blocks[0], {"type": "text", "text": "Compare layouts"})
            self.assertEqual(blocks[1]["source"]["media_type"], "image/png")
            self.assertEqual(blocks[2]["source"]["media_type"], "image/webp")


class SchemaAndGroundingTests(unittest.TestCase):
    def test_bundled_schemas_are_strict_draft07(self) -> None:
        for name in ("review-receipt.json", "task-receipt.json"):
            schema = json.loads((SCHEMAS_DIR / name).read_text(encoding="utf-8"))
            self.assertEqual(schema.get("$schema"), "http://json-schema.org/draft-07/schema#")
            self.assertEqual(schema.get("type"), "object")
            self.assertIs(schema.get("additionalProperties"), False)
            self.assertEqual(set(schema["properties"].keys()), set(schema["required"]))

        review_schema = json.loads((SCHEMAS_DIR / "review-receipt.json").read_text(encoding="utf-8"))
        finding_schema = review_schema["properties"]["findings"]["items"]
        self.assertIs(finding_schema.get("additionalProperties"), False)
        self.assertEqual(set(finding_schema["properties"].keys()), set(finding_schema["required"]))
        self.assertIn("confidence", finding_schema["properties"])
        self.assertIn("end_line", finding_schema["properties"])

        task_schema = json.loads((SCHEMAS_DIR / "task-receipt.json").read_text(encoding="utf-8"))
        self.assertIn("blocked", task_schema["properties"]["status"]["enum"])
        self.assertIn("open_issues", task_schema["required"])
        verif_schema = task_schema["properties"]["verification"]["items"]
        self.assertIs(verif_schema.get("additionalProperties"), False)
        self.assertEqual(set(verif_schema["properties"].keys()), set(verif_schema["required"]))

    def test_extract_receipt_json_and_validate_json_schema(self) -> None:
        self.assertEqual(claude_adapter.parse_json_payload('{"a": 1}')[0], {"a": 1})
        self.assertEqual(claude_adapter.parse_json_payload('```json\n{"a": 2}\n```')[0], {"a": 2})
        self.assertEqual(claude_adapter.parse_json_payload('```\n{"a": 3}\n```')[0], {"a": 3})
        self.assertIsNone(claude_adapter.parse_json_payload("plain text report")[0])
        self.assertIsNone(claude_adapter.parse_json_payload("```json\n{bad\n```")[0])

        review_schema = json.loads((SCHEMAS_DIR / "review-receipt.json").read_text(encoding="utf-8"))
        valid_review = {
            "mode": "adversarial",
            "verdict": "request_changes",
            "summary": "Found one concurrency bug.",
            "findings": [
                {
                    "id": "F-1",
                    "severity": "high",
                    "confidence": "high",
                    "category": "concurrency",
                    "file": "src/app.py",
                    "line": 2,
                    "end_line": 3,
                    "title": "Race condition",
                    "evidence": "Unsynchronized dict mutation.",
                    "impact": "Data loss.",
                    "suggested_fix": "Use a lock.",
                }
            ],
            "checked_files": ["src/app.py"],
            "residual_risks": [],
        }
        self.assertEqual(claude_adapter.validate_json_schema(valid_review, review_schema), [])

        bad_review = json.loads(json.dumps(valid_review))
        bad_review["verdict"] = "lgtm"
        bad_review["extra_field"] = 99
        del bad_review["findings"][0]["confidence"]
        bad_review["findings"][0]["line"] = True
        errors = claude_adapter.validate_json_schema(bad_review, review_schema)
        joined = "\n".join(errors)
        self.assertIn("$.verdict", joined)
        self.assertIn("unexpected additional property 'extra_field'", joined)
        self.assertIn("missing required property 'confidence'", joined)
        self.assertIn("$.findings[0].line", joined)

        task_schema = json.loads((SCHEMAS_DIR / "task-receipt.json").read_text(encoding="utf-8"))
        blocked_task = {
            "status": "blocked",
            "summary": "Blocked awaiting database credentials.",
            "cwd": "/repo",
            "base_head": None,
            "changed_files": [],
            "verification": [{"command": "pytest", "passed": False, "summary": "DB_URL missing"}],
            "open_issues": ["Provide test DB_URL"],
        }
        self.assertEqual(claude_adapter.validate_json_schema(blocked_task, task_schema), [])

    def test_ground_review_receipt_bounds_deleted_at_head_and_dotfiles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            _init_git_repo(repo)
            (repo / ".env.sample").write_text("KEY=1\n", encoding="utf-8")
            (repo / "src" / "old.py").write_text("old = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "add dotfile and old"], cwd=repo, check=True, capture_output=True)
            (repo / "obsolete.py").unlink()
            (repo / ".env.sample").unlink()
            (repo / "src" / "old.py").unlink()

            good_receipt = {
                "findings": [
                    {"id": "F-1", "file": "src/app.py", "line": 1, "end_line": 3},
                    {"id": "F-2", "file": "obsolete.py", "line": 1, "end_line": 1},
                    {"id": "F-3", "file": ".env.sample", "line": 1, "end_line": 1},
                ]
            }
            res_ok = claude_adapter.ground_review_findings(good_receipt, repo)
            self.assertEqual(res_ok["checked_findings"], 3)
            self.assertEqual(res_ok["deleted_in_tree"], 2)
            self.assertEqual(res_ok["warnings"], [])

            bad_receipt = {
                "findings": [
                    {"id": "F-missing", "file": "src/ghost.py", "line": 10, "end_line": 12},
                    {"id": "F-oob-line", "file": "src/app.py", "line": 99, "end_line": None},
                    {"id": "F-oob-end", "file": "src/app.py", "line": 1, "end_line": 50},
                    {"id": "F-inverted", "file": "src/app.py", "line": 3, "end_line": 1},
                ]
            }
            res_bad = claude_adapter.ground_review_findings(bad_receipt, repo)
            joined = "\n".join(res_bad["warnings"])
            self.assertIn("F-missing: cited file not found on disk: src/ghost.py", joined)
            self.assertIn("F-oob-line: line 99 out of range", joined)
            self.assertIn("F-oob-end: end_line 50 out of range", joined)
            self.assertIn("F-inverted: end_line (1) < line (3)", joined)

            self.assertTrue(core_receipts._git_exists_at_head(repo, "src/old.py"))
            self.assertTrue(core_receipts._git_exists_at_head(repo, ".env.sample"))

            seen_cmds: list[list[str]] = []
            real_run_git = core_receipts._run_git

            def spy_run_git(cwd_arg: Path, args_arg: list[str], timeout: int = 15) -> Any:
                if "cat-file" in args_arg:
                    seen_cmds.append(list(args_arg))
                return real_run_git(cwd_arg, args_arg, timeout=timeout)

            with mock.patch.object(core_receipts, "_run_git", side_effect=spy_run_git):
                sub_res = claude_adapter.ground_review_findings(
                    {"findings": [{"id": "F-sub", "file": "old.py", "line": 1}]},
                    repo / "src",
                )
            self.assertEqual(sub_res["warnings"], [])
            self.assertEqual(sub_res["deleted_in_tree"], 1)
            self.assertTrue(seen_cmds)
            self.assertEqual(seen_cmds[0][-1], "HEAD:src/old.py")


class PrintBackendIntegrationTests(unittest.TestCase):
    def _make_fake_claude(self, tmp_path: Path, script_body: str, name: str = "fake_claude.py") -> Path:
        return _write_python_executable(tmp_path, name, script_body)

    def test_print_start_resume_fork_captures_metadata_usage_cost_and_permission_denials(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_bin = self._make_fake_claude(
                tmp_path,
                """
import json, os, sys
args = sys.argv[1:]
_ = sys.stdin.read()
is_fork = "--fork-session" in args
if "--resume" in args:
    src_sid = args[args.index("--resume") + 1]
    sid = "sess-fork-2" if is_fork else src_sid
else:
    sid = "sess-start-1"
pmode = args[args.index("--permission-mode") + 1] if "--permission-mode" in args else "default"
print(json.dumps({
    "type": "system",
    "subtype": "init",
    "session_id": sid,
    "model": "claude-opus-4-7",
    "permissionMode": pmode,
    "claude_code_version": "2.1.358",
    "sandbox_enabled": True,
    "tools": ["Read", "Edit", "Bash"],
    "mcp_servers": [],
}), flush=True)
print(json.dumps({
    "type": "assistant",
    "message": {"role": "assistant", "content": [{"type": "text", "text": f"Completed for {sid}"}]},
}), flush=True)
denials = []
if os.environ.get("FAKE_DENIALS") == "1":
    denials = [
        {"tool_name": "Write", "tool_use_id": "tu-1", "tool_input": {"file_path": "/etc/hosts"}},
        {"tool_name": "Bash", "tool_use_id": "tu-2", "tool_input": {"command": "rm -rf /"}},
    ]
print(json.dumps({
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "session_id": sid,
    "result": f"Completed for {sid}",
    "num_turns": 3,
    "total_cost_usd": 0.0425,
    "permission_denials": denials,
    "usage": {
        "input_tokens": 1200,
        "cache_read_input_tokens": 800,
        "cache_creation_input_tokens": 150,
        "output_tokens": 310,
    },
}), flush=True)
""",
            )

            # 1. start (with permission_denials surfaced in meta.json & stdout)
            run_start = tmp_path / "run_start"
            code, out, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(tmp_path),
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "initial task",
                    "--no-preflight",
                    "--run-dir",
                    str(run_start),
                ],
                extra_env={"FAKE_DENIALS": "1"},
            )
            self.assertEqual(code, 0)
            self.assertIn("session_id: sess-start-1", out)
            self.assertIn("claude_code_version: 2.1.358", out)
            self.assertIn("sandbox_enabled: True", out)
            self.assertIn("num_turns: 3", out)
            self.assertIn("total_cost_usd: $0.042500", out)
            self.assertIn("permission_denials: 2", out)
            self.assertIn("permission_denial_tools: Write, Bash", out)
            meta_s = json.loads((run_start / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta_s["provider"], "claude")
            self.assertEqual(meta_s["session_id"], "sess-start-1")
            self.assertIsNone(meta_s["source_session_id"])
            self.assertEqual(meta_s["effective_model"], "claude-opus-4-7")
            self.assertEqual(meta_s["effective_permission_mode"], "acceptEdits")
            self.assertEqual(meta_s["claude_code_version"], "2.1.358")
            self.assertIs(meta_s["sandbox_enabled"], True)
            if sys.platform == "win32":
                self.assertTrue(meta_s["sandbox_degraded"])
            else:
                self.assertFalse(meta_s["sandbox_degraded"])
            self.assertIsNone(meta_s["ephemeral_cleanup_ok"])
            self.assertEqual(len(meta_s["permission_denials"]), 2)
            self.assertEqual(meta_s["num_turns"], 3)
            self.assertEqual(meta_s["total_cost_usd"], 0.0425)
            self.assertEqual(meta_s["usage"]["cache_read_input_tokens"], 800)

            # 2. resume (using --thread-id alias)
            run_resume = tmp_path / "run_resume"
            code_r, out_r, _ = _run_main_captured(
                [
                    "resume",
                    "--cwd",
                    str(tmp_path),
                    "--thread-id",
                    "sess-start-1",
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "follow up",
                    "--no-preflight",
                    "--run-dir",
                    str(run_resume),
                ]
            )
            self.assertEqual(code_r, 0)
            self.assertIn("session_id: sess-start-1", out_r)
            meta_r = json.loads((run_resume / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta_r["session_id"], "sess-start-1")
            self.assertIsNone(meta_r["source_session_id"])
            self.assertEqual(meta_r["permission_denials"], [])

            # 3. fork (using --thread-id alias as well as --session-id)
            run_fork = tmp_path / "run_fork"
            code_f, out_f, _ = _run_main_captured(
                [
                    "fork",
                    "--cwd",
                    str(tmp_path),
                    "--thread-id",
                    "sess-start-1",
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "branch B",
                    "--no-preflight",
                    "--run-dir",
                    str(run_fork),
                ]
            )
            self.assertEqual(code_f, 0)
            self.assertIn("source_session_id: sess-start-1", out_f)
            self.assertIn("session_id: sess-fork-2", out_f)
            meta_f = json.loads((run_fork / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta_f["source_session_id"], "sess-start-1")
            self.assertEqual(meta_f["session_id"], "sess-fork-2")

    def test_print_structured_output_grounding_and_no_native_schema_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            _init_git_repo(repo)
            fake_bin = self._make_fake_claude(
                tmp_path,
                """
import json, os, sys
args = sys.argv[1:]
_ = sys.stdin.read()
expect_schema = os.environ.get("EXPECT_NATIVE_SCHEMA") == "1"
assert ("--json-schema" in args) == expect_schema, args
print(json.dumps({
    "type": "system",
    "subtype": "init",
    "session_id": "sess-rcpt-1",
    "model": "claude-sonnet-4-6",
    "permissionMode": "dontAsk",
    "claude_code_version": "2.1.358",
    "sandbox_enabled": True,
}), flush=True)
res_ev = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "session_id": "sess-rcpt-1",
    "result": os.environ.get("FAKE_RESULT_TEXT", ""),
    "num_turns": 1,
    "total_cost_usd": 0.011,
    "usage": {"input_tokens": 500, "output_tokens": 120},
}
if os.environ.get("FAKE_STRUCTURED_JSON"):
    res_ev["structured_output"] = json.loads(os.environ["FAKE_STRUCTURED_JSON"])
print(json.dumps(res_ev), flush=True)
""",
            )

            review_obj = {
                "mode": "adversarial",
                "verdict": "request_changes",
                "summary": "Review complete.",
                "findings": [
                    {
                        "id": "F-1",
                        "severity": "high",
                        "confidence": "high",
                        "category": "bug",
                        "file": "src/app.py",
                        "line": 2,
                        "end_line": 3,
                        "title": "Real finding",
                        "evidence": "b = 2",
                        "impact": "test",
                        "suggested_fix": "fix",
                    },
                    {
                        "id": "F-2",
                        "severity": "low",
                        "confidence": "low",
                        "category": "bug",
                        "file": "src/phantom.py",
                        "line": 1,
                        "end_line": 2,
                        "title": "Hallucinated file",
                        "evidence": "none",
                        "impact": "none",
                        "suggested_fix": "none",
                    },
                ],
                "checked_files": ["src/app.py"],
                "residual_risks": [],
            }
            run_rev = tmp_path / "run_rev"
            code, out, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(repo),
                    "--mode",
                    "read-only",
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "review repo",
                    "--receipt",
                    "review",
                    "--no-preflight",
                    "--run-dir",
                    str(run_rev),
                ],
                extra_env={
                    "EXPECT_NATIVE_SCHEMA": "1",
                    "FAKE_STRUCTURED_JSON": json.dumps(review_obj),
                    "FAKE_RESULT_TEXT": "",
                },
            )
            self.assertEqual(code, 0)
            self.assertIn("receipt_valid=True", out)
            self.assertIn("grounding_warnings (1):", out)
            self.assertIn("src/phantom.py", out)
            self.assertNotIn("=== GIT DIFF SUMMARY ===", out)
            rev_meta = json.loads((run_rev / "meta.json").read_text(encoding="utf-8"))
            self.assertTrue(rev_meta["receipt_valid"])
            self.assertFalse(rev_meta["grounding"]["passed"])
            self.assertTrue((run_rev / "receipt.json").is_file())

            task_obj = {
                "status": "blocked",
                "summary": "Waiting for fixture data.",
                "cwd": str(repo),
                "base_head": None,
                "changed_files": [],
                "verification": [],
                "open_issues": ["Missing fixtures"],
            }
            run_fenced = tmp_path / "run_fenced"
            code_f, out_f, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(repo),
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "run task",
                    "--receipt",
                    "task",
                    "--no-native-json-schema",
                    "--no-preflight",
                    "--run-dir",
                    str(run_fenced),
                ],
                extra_env={
                    "EXPECT_NATIVE_SCHEMA": "0",
                    "FAKE_RESULT_TEXT": "```json\n" + json.dumps(task_obj) + "\n```",
                },
            )
            self.assertEqual(code_f, 0)
            self.assertIn("receipt_valid=True", out_f)
            self.assertEqual(
                json.loads((run_fenced / "receipt.json").read_text(encoding="utf-8"))["status"],
                "blocked",
            )

            run_bad = tmp_path / "run_bad"
            code_b, out_b, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(repo),
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "run task",
                    "--receipt",
                    "task",
                    "--no-preflight",
                    "--run-dir",
                    str(run_bad),
                ],
                extra_env={
                    "EXPECT_NATIVE_SCHEMA": "1",
                    "FAKE_STRUCTURED_JSON": json.dumps({"status": "completed"}),
                },
            )
            self.assertEqual(code_b, 0)
            self.assertIn("receipt_valid=False", out_b)
            self.assertIn("receipt_errors:", out_b)
            self.assertFalse((run_bad / "receipt.json").exists())

    def test_print_image_ndjson_stdin_and_child_env_propagation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            img = tmp_path / "mockup.png"
            img.write_bytes(_PNG_BYTES)
            dump_path = tmp_path / "child_capture.json"

            fake_bin = self._make_fake_claude(
                tmp_path,
                """
import json, os, sys
args = sys.argv[1:]
assert "--input-format" in args and args[args.index("--input-format") + 1] == "stream-json", args
raw_stdin = sys.stdin.read().strip()
payload = json.loads(raw_stdin)
with open(os.environ["CAPTURE_PATH"], "w", encoding="utf-8") as f:
    json.dump({
        "stdin_payload": payload,
        "has_claudecode": "CLAUDECODE" in os.environ,
        "has_agy": "ANTIGRAVITY_AGENT" in os.environ,
        "pair_call_stack": os.environ.get("PAIR_CALL_STACK"),
    }, f)
print(json.dumps({
    "type": "system",
    "subtype": "init",
    "session_id": "sess-img-1",
    "model": "claude-opus-4-7",
    "permissionMode": "acceptEdits",
    "claude_code_version": "2.1.358",
    "sandbox_enabled": True,
}), flush=True)
print(json.dumps({
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "session_id": "sess-img-1",
    "result": "Analyzed image",
    "num_turns": 1,
    "total_cost_usd": 0.005,
}), flush=True)
""",
            )
            run_dir = tmp_path / "run_img"
            code, out, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(tmp_path),
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "inspect mockup",
                    "--image",
                    str(img),
                    "--no-preflight",
                    "--run-dir",
                    str(run_dir),
                ],
                extra_env={
                    "CAPTURE_PATH": str(dump_path),
                    "CLAUDECODE": "1",
                    "ANTIGRAVITY_AGENT": "1",
                    "PAIR_CALL_STACK": "agy",
                    "PAIR_MAX_DEPTH": "2",
                },
            )
            self.assertEqual(code, 0)
            self.assertIn("Analyzed image", out)
            captured = json.loads(dump_path.read_text(encoding="utf-8"))
            self.assertFalse(captured["has_claudecode"])
            self.assertFalse(captured["has_agy"])
            self.assertEqual(captured["pair_call_stack"], "agy:claude")
            payload = captured["stdin_payload"]
            self.assertEqual(payload["type"], "user")
            content = payload["message"]["content"]
            self.assertEqual(content[0], {"type": "text", "text": "inspect mockup"})
            self.assertEqual(content[1]["type"], "image")
            self.assertEqual(content[1]["source"]["media_type"], "image/png")
            self.assertEqual(base64.b64decode(content[1]["source"]["data"]), _PNG_BYTES)

    def test_print_managed_worktree_subdir_concurrent_and_startup_network_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            head_sha = _init_git_repo(repo)
            wt_root = tmp_path / "wt_root"
            runs_root = tmp_path / "runs_root"

            fake_bin = self._make_fake_claude(
                tmp_path,
                """
import json, os, pathlib, sys
args = sys.argv[1:]
assert "--worktree" not in args, args
_ = sys.stdin.read()
cwd = pathlib.Path(os.getcwd())
app = cwd / "app.py" if (cwd / "app.py").exists() else cwd / "src" / "app.py"
app.write_text(app.read_text(encoding="utf-8") + "d = 4\\n", encoding="utf-8")
(cwd / "new_note.txt").write_text("created\\n", encoding="utf-8")
print(json.dumps({
    "type": "system",
    "subtype": "init",
    "session_id": "sess-wt-1",
    "model": "claude-opus-4-7",
    "permissionMode": "acceptEdits",
    "claude_code_version": "2.1.358",
    "sandbox_enabled": True,
}), flush=True)
print(json.dumps({
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "session_id": "sess-wt-1",
    "result": "Done in managed worktree",
    "num_turns": 1,
    "total_cost_usd": 0.01,
}), flush=True)
""",
            )

            run_1 = runs_root / "20261228-120000-aaaa1111"
            code1, out1, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(repo / "src"),
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "edit in wt",
                    "--worktree",
                    "--worktrees-root",
                    str(wt_root),
                    "--no-preflight",
                    "--run-dir",
                    str(run_1),
                ]
            )
            self.assertEqual(code1, 0)
            meta1 = json.loads((run_1 / "meta.json").read_text(encoding="utf-8"))
            self.assertTrue(meta1["worktree_managed"])
            self.assertFalse(meta1["worktree_cleaned"])
            self.assertEqual(meta1["base_head"], head_sha)
            self.assertEqual(meta1["worktree_head"], head_sha)
            self.assertEqual(Path(meta1["effective_cwd"]).name, "src")
            self.assertIn("=== GIT DIFF SUMMARY ===", out1)
            self.assertIn("tracked_changed: 1 | untracked_added: 1", out1)
            main_status = subprocess.run(
                ["git", "status", "--short"], cwd=repo, check=True, capture_output=True, text=True
            ).stdout.strip()
            self.assertEqual(main_status, "")

            run_2 = runs_root / "20261228-120001-bbbb2222"
            code2, _, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(repo),
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "second track",
                    "--worktree",
                    "--worktrees-root",
                    str(wt_root),
                    "--no-preflight",
                    "--run-dir",
                    str(run_2),
                ]
            )
            self.assertEqual(code2, 0)
            meta2 = json.loads((run_2 / "meta.json").read_text(encoding="utf-8"))
            self.assertNotEqual(meta1["worktree_path"], meta2["worktree_path"])

            net_bin = self._make_fake_claude(
                tmp_path,
                """
import json, time
for i in range(5):
    print(json.dumps({"type": "error", "message": f"ECONNREFUSED reconnecting attempt {i+1}"}), flush=True)
    time.sleep(0.03)
time.sleep(5)
""",
                name="fake_net_wt.py",
            )
            run_fail = runs_root / "20261228-120002-cccc3333"
            code_f, out_f, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(repo),
                    "--claude-bin",
                    str(net_bin),
                    "--prompt",
                    "net fail",
                    "--worktree",
                    "--worktrees-root",
                    str(wt_root),
                    "--no-preflight",
                    "--run-dir",
                    str(run_fail),
                ]
            )
            self.assertEqual(code_f, 3)
            self.assertIn("status: network_error", out_f)
            self.assertIn("cleaned: startup failure with no changes", out_f)
            meta_f = json.loads((run_fail / "meta.json").read_text(encoding="utf-8"))
            self.assertTrue(meta_f["worktree_cleaned"])
            self.assertFalse(Path(meta_f["worktree_path"]).exists())

            for m in (meta1, meta2):
                claude_adapter.remove_managed_worktree(repo, m["worktree_path"], force=True)

    def test_print_idle_timeout_aborts_silent_hang_and_allows_active_stream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            hang_bin = self._make_fake_claude(
                tmp_path,
                """
import json, time
print(json.dumps({
    "type": "system",
    "subtype": "init",
    "session_id": "sess-hang-1",
    "model": "claude-opus-4-7",
    "permissionMode": "acceptEdits",
    "claude_code_version": "2.1.358",
    "sandbox_enabled": True,
}), flush=True)
time.sleep(10)
""",
                name="fake_hang.py",
            )
            run_hang = tmp_path / "run_hang"
            code, out, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(tmp_path),
                    "--claude-bin",
                    str(hang_bin),
                    "--prompt",
                    "hang",
                    "--idle-timeout",
                    "1.5",
                    "--no-preflight",
                    "--run-dir",
                    str(run_hang),
                ]
            )
            self.assertEqual(code, 1)
            self.assertIn("status: idle_timeout", out)
            self.assertIn("session_id: sess-hang-1", out)
            meta = json.loads((run_hang / "meta.json").read_text(encoding="utf-8"))
            self.assertTrue(meta["idle_timed_out"])
            self.assertEqual(meta["session_id"], "sess-hang-1")
            self.assertIn("worker.idle_timeout", (run_hang / "events.jsonl").read_text(encoding="utf-8"))

            active_bin = self._make_fake_claude(
                tmp_path,
                """
import json, time
print(json.dumps({
    "type": "system",
    "subtype": "init",
    "session_id": "sess-active-1",
    "model": "claude-opus-4-7",
    "permissionMode": "acceptEdits",
    "claude_code_version": "2.1.358",
}), flush=True)
for i in range(5):
    time.sleep(0.4)
    print(json.dumps({"type": "system", "subtype": "thinking_tokens", "thinking_tokens": (i + 1) * 50}), flush=True)
print(json.dumps({
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "session_id": "sess-active-1",
    "result": "finished smoothly",
    "num_turns": 1,
}), flush=True)
""",
                name="fake_active.py",
            )
            run_ok = tmp_path / "run_active"
            code_ok, out_ok, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(tmp_path),
                    "--claude-bin",
                    str(active_bin),
                    "--prompt",
                    "steady progress",
                    "--idle-timeout",
                    "1.5",
                    "--no-preflight",
                    "--run-dir",
                    str(run_ok),
                ]
            )
            self.assertEqual(code_ok, 0)
            self.assertIn("status: ok", out_ok)
            self.assertIn("finished smoothly", out_ok)

    def test_recursion_guard_blocks_end_to_end_without_spawning_or_creating_run_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sentinel = tmp_path / "spawned.txt"
            fake_bin = self._make_fake_claude(
                tmp_path,
                """
import json, os
with open(os.environ["SENTINEL_PATH"], "w", encoding="utf-8") as f:
    f.write(os.environ.get("PAIR_CALL_STACK", ""))
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-nested-1"}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "nested ok"}), flush=True)
""",
                name="fake_nested.py",
            )
            run_blocked = tmp_path / "run_blocked"
            code, _, err = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(tmp_path),
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "should block",
                    "--no-preflight",
                    "--run-dir",
                    str(run_blocked),
                ],
                extra_env={"PAIR_CALL_STACK": "claude", "SENTINEL_PATH": str(sentinel)},
            )
            self.assertEqual(code, 2)
            self.assertIn("Recursion guard blocked", err)
            self.assertFalse(run_blocked.exists())
            self.assertFalse(sentinel.exists())

            run_allowed = tmp_path / "run_allowed"
            code_ok, _, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(tmp_path),
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "explicit nested",
                    "--allow-nested",
                    "--no-preflight",
                    "--run-dir",
                    str(run_allowed),
                ],
                extra_env={"PAIR_CALL_STACK": "claude", "SENTINEL_PATH": str(sentinel)},
            )
            self.assertEqual(code_ok, 0)
            self.assertTrue(sentinel.is_file())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "claude:claude")


class StreamBackendIntegrationTests(unittest.TestCase):
    def _make_fake_stream_claude(self, tmp_path: Path, behavior: str) -> Path:
        return _write_python_executable(
            tmp_path,
            f"fake_stream_{behavior}.py",
            f"""import json, os, pathlib, sys, time

behavior = {behavior!r}
log_path = os.environ["STREAM_LOG"]
gate_file = os.environ.get("TURN2_GATE_FILE", "")
sid = os.environ.get("FAKE_SID", "sess-stream-1")

def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

def log_in(obj):
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps({{"pid": os.getpid(), "msg": obj}}) + "\\n")

turn_count = 0
for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    log_in(msg)
    mtype = msg.get("type")

    if mtype == "user":
        turn_count += 1
        if turn_count == 1:
            emit({{
                "type": "system",
                "subtype": "init",
                "session_id": sid,
                "model": "claude-opus-4-7",
                "permissionMode": "acceptEdits",
                "claude_code_version": "2.1.358",
                "sandbox_enabled": True,
                "tools": ["Read", "Edit", "Write", "Bash"],
                "mcp_servers": [],
            }})
            if behavior == "steer":
                emit({{
                    "type": "assistant",
                    "message": {{
                        "role": "assistant",
                        "content": [
                            {{"type": "text", "text": "Working on src/app.py"}},
                            {{"type": "tool_use", "id": "tu-1", "name": "Edit", "input": {{"file_path": "src/app.py"}}}},
                        ],
                    }},
                }})
            elif behavior in ("race", "interrupt"):
                emit({{
                    "type": "assistant",
                    "message": {{
                        "role": "assistant",
                        "content": [{{"type": "text", "text": "Running turn 1"}}],
                    }},
                }})
            elif behavior == "idle_hang":
                continue
        else:
            if behavior == "steer":
                emit({{
                    "type": "assistant",
                    "message": {{
                        "role": "assistant",
                        "content": [
                            {{"type": "text", "text": "Applying steered update"}},
                            {{"type": "tool_use", "id": "tu-2", "name": "Write", "input": {{"file_path": "tests/test_app.py"}}}},
                        ],
                    }},
                }})
                if gate_file:
                    deadline = time.monotonic() + 6.0
                    while not pathlib.Path(gate_file).exists() and time.monotonic() < deadline:
                        time.sleep(0.03)
                emit({{
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "session_id": sid,
                    "result": "Steered turn completed cleanly",
                    "num_turns": 2,
                    "total_cost_usd": 0.032,
                    "usage": {{"input_tokens": 900, "cache_read_input_tokens": 400, "output_tokens": 220}},
                }})
            elif behavior == "race":
                emit({{
                    "type": "assistant",
                    "message": {{
                        "role": "assistant",
                        "content": [{{"type": "text", "text": "Delivered follow-up after race"}}],
                    }},
                }})
                emit({{
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "session_id": sid,
                    "result": "Follow-up steered turn succeeded after natural race",
                    "num_turns": 2,
                    "total_cost_usd": 0.025,
                    "usage": {{"input_tokens": 600, "output_tokens": 140}},
                }})

    elif mtype == "control_request":
        req_id = msg.get("request_id")
        subtype = (msg.get("request") or {{}}).get("subtype")
        if subtype == "interrupt":
            if behavior == "race":
                emit({{
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "session_id": sid,
                    "result": "Turn 1 natural finish",
                    "num_turns": 1,
                    "total_cost_usd": 0.010,
                    "usage": {{"input_tokens": 300, "output_tokens": 80}},
                }})
                emit({{
                    "type": "control_response",
                    "response": {{
                        "subtype": "error",
                        "request_id": req_id,
                        "error": "No active turn to interrupt",
                    }},
                }})
            else:
                emit({{
                    "type": "control_response",
                    "response": {{"subtype": "success", "request_id": req_id}},
                }})
                emit({{
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "session_id": sid,
                    "result": "",
                    "num_turns": 1,
                    "total_cost_usd": 0.015,
                    "usage": {{"input_tokens": 400, "output_tokens": 90}},
                }})
""",
        )

    def _wait_for_steerable_session(self, run_dir: Path, expected_sid: str, timeout: float = 5.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            live = claude_adapter._read_json_safe(run_dir / "live.json")
            if live and live.get("steerable") and live.get("session_id") == expected_sid:
                return live
            time.sleep(0.04)
        self.fail(f"stream worker did not become steerable with session_id={expected_sid} in time")

    def test_stream_live_status_and_soft_interrupt_steer_with_image(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            head_sha = _init_git_repo(repo)
            wt_root = tmp_path / "wt_root"
            img = tmp_path / "steer.png"
            img.write_bytes(_PNG_BYTES)
            stream_log = tmp_path / "stream_in.jsonl"
            gate_file = tmp_path / "finish_turn2.flag"
            fake_bin = self._make_fake_stream_claude(tmp_path, "steer")
            run_dir = tmp_path / "run_stream_steer"

            env = _make_subprocess_env(
                {
                    "STREAM_LOG": str(stream_log),
                    "TURN2_GATE_FILE": str(gate_file),
                    "FAKE_SID": "sess-steer-1",
                }
            )
            worker_proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "providers.claude.adapter",
                    "start",
                    "--backend",
                    "stream",
                    "--cwd",
                    str(repo),
                    "--worktree",
                    "--worktrees-root",
                    str(wt_root),
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "refactor module",
                    "--no-preflight",
                    "--run-dir",
                    str(run_dir),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )

            wt_to_clean: str | None = None
            try:
                self._wait_for_steerable_session(run_dir, "sess-steer-1")

                deadline = time.monotonic() + 3.0
                st1_data: dict[str, Any] = {}
                while time.monotonic() < deadline:
                    st_code, st_out, _ = _run_main_captured(["status", "--run-dir", str(run_dir), "--json"])
                    self.assertEqual(st_code, 0)
                    st1_data = json.loads(st_out)
                    if st1_data.get("changed_files"):
                        break
                    time.sleep(0.04)

                self.assertTrue(st1_data["running"])
                self.assertTrue(st1_data["steerable"])
                self.assertEqual(st1_data["session_id"], "sess-steer-1")
                self.assertEqual(st1_data["effective_model"], "claude-opus-4-7")
                self.assertEqual(st1_data["changed_files"], ["src/app.py"])
                self.assertTrue(st1_data["recent_items"])
                self.assertTrue(st1_data["worktree_path"])
                wt_to_clean = st1_data["worktree_path"]

                sr_code, sr_out, _ = _run_main_captured(
                    [
                        "steer",
                        "--run-dir",
                        str(run_dir),
                        "--message",
                        "also add tests matching screenshot",
                        "--image",
                        str(img),
                    ]
                )
                self.assertEqual(sr_code, 0)
                self.assertIn("=== CLAUDE STEERED ===", sr_out)
                self.assertIn("steers_sent: 1", sr_out)

                deadline2 = time.monotonic() + 3.0
                st2_data: dict[str, Any] = {}
                while time.monotonic() < deadline2:
                    st2_code, st2_out, _ = _run_main_captured(["status", "--run-dir", str(run_dir), "--json"])
                    self.assertEqual(st2_code, 0)
                    st2_data = json.loads(st2_out)
                    if "tests/test_app.py" in st2_data.get("changed_files", []):
                        break
                    time.sleep(0.04)

                self.assertTrue(st2_data["running"])
                self.assertTrue(st2_data["steerable"])
                self.assertEqual(st2_data["session_id"], "sess-steer-1")
                self.assertEqual(st2_data["effective_model"], "claude-opus-4-7")
                self.assertEqual(st2_data["steers_sent"], 1)
                self.assertEqual(st2_data["total_cost_usd"], 0.015)
                self.assertEqual(st2_data["changed_files"], ["src/app.py", "tests/test_app.py"])
                self.assertTrue(any("steer:" in item for item in st2_data["recent_items"]))

                st2_txt_code, st2_txt_out, _ = _run_main_captured(["status", "--run-dir", str(run_dir)])
                self.assertEqual(st2_txt_code, 0)
                self.assertIn("=== CLAUDE STATUS (RUNNING · STEERABLE) ===", st2_txt_out)
                self.assertIn("total_cost_usd: $0.0150", st2_txt_out)
                self.assertIn("changed_files: src/app.py, tests/test_app.py", st2_txt_out)

                gate_file.write_text("go\n", encoding="utf-8")
                w_out, _ = worker_proc.communicate(timeout=8.0)
                self.assertEqual(worker_proc.returncode, 0)
                self.assertIn("status: ok (exit_code=0)", w_out)
                self.assertIn("steers_sent: 1", w_out)
                self.assertIn("Steered turn completed cleanly", w_out)

                meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(meta["status"], "ok")
                self.assertEqual(meta["exit_code"], 0)
                self.assertEqual(meta["steers_sent"], 1)
                self.assertEqual(meta["total_cost_usd"], 0.032)
                self.assertEqual(meta["num_turns"], 2)
                self.assertEqual(meta["base_head"], head_sha)

                entries = [json.loads(line) for line in stream_log.read_text(encoding="utf-8").splitlines()]
                self.assertEqual(len(entries), 3)
                self.assertEqual(len({e["pid"] for e in entries}), 1)
                self.assertEqual(entries[0]["msg"]["type"], "user")
                self.assertEqual(entries[1]["msg"]["type"], "control_request")
                self.assertEqual(entries[1]["msg"]["request"]["subtype"], "interrupt")
                steered_msg = entries[2]["msg"]
                self.assertEqual(steered_msg["type"], "user")
                steered_blocks = steered_msg["message"]["content"]
                self.assertEqual(
                    steered_blocks[0],
                    {"type": "text", "text": "also add tests matching screenshot"},
                )
                self.assertEqual(steered_blocks[1]["type"], "image")
                self.assertEqual(steered_blocks[1]["source"]["media_type"], "image/png")
                self.assertEqual(base64.b64decode(steered_blocks[1]["source"]["data"]), _PNG_BYTES)
                self.assertIn("worker.steered", (run_dir / "events.jsonl").read_text(encoding="utf-8"))
            finally:
                gate_file.write_text("cleanup\n", encoding="utf-8")
                if worker_proc.poll() is None:
                    worker_proc.kill()
                    worker_proc.wait()
                if wt_to_clean:
                    claude_adapter.remove_managed_worktree(repo, wt_to_clean, force=True)

    def test_stream_steer_vs_natural_completion_race(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            stream_log = tmp_path / "stream_race.jsonl"
            fake_bin = self._make_fake_stream_claude(tmp_path, "race")
            run_dir = tmp_path / "run_race"

            env = _make_subprocess_env({"STREAM_LOG": str(stream_log), "FAKE_SID": "sess-race-1"})
            worker_proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "providers.claude.adapter",
                    "start",
                    "--backend",
                    "stream",
                    "--cwd",
                    str(tmp_path),
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "initial race turn",
                    "--no-preflight",
                    "--run-dir",
                    str(run_dir),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            try:
                self._wait_for_steerable_session(run_dir, "sess-race-1")

                sr_code, sr_out, _ = _run_main_captured(
                    [
                        "steer",
                        "--run-dir",
                        str(run_dir),
                        "--message",
                        "follow-up despite natural finish",
                    ]
                )
                self.assertEqual(sr_code, 0)
                self.assertIn("steers_sent: 1", sr_out)

                w_out, _ = worker_proc.communicate(timeout=8.0)
                self.assertEqual(worker_proc.returncode, 0)
                self.assertIn("status: ok (exit_code=0)", w_out)
                self.assertIn("Follow-up steered turn succeeded after natural race", w_out)

                meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(meta["status"], "ok")
                self.assertEqual(meta["steers_sent"], 1)
                self.assertEqual(meta["total_cost_usd"], 0.025)
            finally:
                if worker_proc.poll() is None:
                    worker_proc.kill()
                    worker_proc.wait()

    def test_stream_graceful_interrupt_preserves_session_and_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            stream_log = tmp_path / "stream_int.jsonl"
            fake_bin = self._make_fake_stream_claude(tmp_path, "interrupt")
            run_dir = tmp_path / "run_interrupt"

            env = _make_subprocess_env({"STREAM_LOG": str(stream_log), "FAKE_SID": "sess-int-1"})
            worker_proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "providers.claude.adapter",
                    "start",
                    "--backend",
                    "stream",
                    "--cwd",
                    str(tmp_path),
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "long task",
                    "--no-preflight",
                    "--run-dir",
                    str(run_dir),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            try:
                self._wait_for_steerable_session(run_dir, "sess-int-1")

                ir_code, ir_out, _ = _run_main_captured(["interrupt", "--run-dir", str(run_dir)])
                self.assertEqual(ir_code, 0)
                self.assertIn("=== CLAUDE INTERRUPT REQUESTED ===", ir_out)
                self.assertIn("session_id: sess-int-1", ir_out)

                w_out, _ = worker_proc.communicate(timeout=8.0)
                self.assertEqual(worker_proc.returncode, 5)
                self.assertIn("status: interrupted (exit_code=5)", w_out)
                self.assertIn("session_id: sess-int-1", w_out)

                meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(meta["status"], "interrupted")
                self.assertEqual(meta["exit_code"], 5)
                self.assertTrue(meta["interrupted"])
                self.assertEqual(meta["session_id"], "sess-int-1")
                events_text = (run_dir / "events.jsonl").read_text(encoding="utf-8")
                self.assertIn("worker.interrupt_requested", events_text)
                self.assertTrue((run_dir / "prompt.md").is_file())
            finally:
                if worker_proc.poll() is None:
                    worker_proc.kill()
                    worker_proc.wait()

    def test_stream_idle_timeout_reports_idle_timeout_not_interrupted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            stream_log = tmp_path / "stream_idle.jsonl"
            fake_bin = self._make_fake_stream_claude(tmp_path, "idle_hang")
            run_dir = tmp_path / "run_stream_idle"

            code, out, _ = _run_main_captured(
                [
                    "start",
                    "--backend",
                    "stream",
                    "--cwd",
                    str(tmp_path),
                    "--claude-bin",
                    str(fake_bin),
                    "--prompt",
                    "silent hang",
                    "--idle-timeout",
                    "0.8",
                    "--no-preflight",
                    "--run-dir",
                    str(run_dir),
                ],
                extra_env={"STREAM_LOG": str(stream_log), "FAKE_SID": "sess-idle-1"},
            )
            self.assertEqual(code, 1)
            self.assertIn("status: idle_timeout (exit_code=1)", out)
            self.assertNotIn("status: interrupted", out)
            meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["status"], "idle_timeout")
            self.assertTrue(meta["idle_timed_out"])
            self.assertFalse(meta["interrupted"])
            self.assertEqual(meta["session_id"], "sess-idle-1")
            self.assertIn("worker.idle_timeout", (run_dir / "events.jsonl").read_text(encoding="utf-8"))

            entries = [json.loads(line)["msg"] for line in stream_log.read_text(encoding="utf-8").splitlines()]
            self.assertTrue(
                any(
                    m.get("type") == "control_request" and (m.get("request") or {}).get("subtype") == "interrupt"
                    for m in entries
                )
            )


class OpsAndWatchTests(unittest.TestCase):
    def _create_run_dir(
        self,
        root: Path,
        name: str,
        *,
        age_days: float,
        active: bool = False,
        steerable: bool = False,
        status: str = "ok",
        usage: dict[str, Any] | None = None,
        total_cost_usd: float | None = None,
    ) -> Path:
        d = root / name
        d.mkdir(parents=True)
        started = time.time() - (age_days * 86400.0)
        ctrl_dir = d / "control"
        if steerable:
            ctrl_dir.mkdir(exist_ok=True)
        (d / "live.json").write_text(
            json.dumps(
                {
                    "provider": "claude",
                    "wrapper_pid": os.getpid() if active else 999999,
                    "action": "start",
                    "backend": "stream" if steerable else "print",
                    "steerable": steerable,
                    "control_dir": str(ctrl_dir) if steerable else None,
                    "mode": "workspace-write",
                    "cwd": "/tmp/demo",
                    "session_id": f"sid-{name}",
                    "started_at": started,
                }
            ),
            encoding="utf-8",
        )
        if not active:
            (d / "meta.json").write_text(
                json.dumps(
                    {
                        "provider": "claude",
                        "action": "start",
                        "backend": "stream" if steerable else "print",
                        "status": status,
                        "exit_code": 0 if status == "ok" else 1,
                        "cwd": "/tmp/demo",
                        "session_id": f"sid-{name}",
                        "elapsed_seconds": 12.3,
                        "usage": usage,
                        "total_cost_usd": total_cost_usd,
                    }
                ),
                encoding="utf-8",
            )
        (d / "events.jsonl").write_text('{"type":"result","subtype":"success"}\n' * 5, encoding="utf-8")
        return d

    def test_runs_and_prune_cost_active_keep_days_and_non_run_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            active_dir = self._create_run_dir(
                root, "20261228-100000-aaaa1111", age_days=0.01, active=True, steerable=True
            )
            recent_dir = self._create_run_dir(
                root,
                "20261227-100000-bbbb2222",
                age_days=1.0,
                usage={
                    "input_tokens": 1200,
                    "cache_read_input_tokens": 800,
                    "cache_creation_input_tokens": 150,
                    "output_tokens": 300,
                },
                total_cost_usd=0.0234,
            )
            old_dir_1 = self._create_run_dir(
                root,
                "20261101-100000-cccc3333",
                age_days=30.0,
                usage={"input_tokens": 500, "output_tokens": 100, "cost_usd": 0.0055},
            )
            old_dir_2 = self._create_run_dir(root, "20261001-100000-dddd4444", age_days=60.0)
            unrelated_dir = root / "notes"
            unrelated_dir.mkdir()
            (unrelated_dir / "keep.txt").write_text("do not delete", encoding="utf-8")

            code, out_txt, _ = _run_main_captured(["runs", "--runs-root", str(root)])
            self.assertEqual(code, 0)
            self.assertIn("in=1200/cached=800/cw=150/out=300/cost=$0.0234", out_txt)
            self.assertIn("in=500/out=100/cost=$0.0055", out_txt)
            self.assertIn("[steerable]", out_txt)

            code, out_json, _ = _run_main_captured(["runs", "--runs-root", str(root), "--json"])
            self.assertEqual(code, 0)
            items = json.loads(out_json)
            self.assertEqual(
                [i["name"] for i in items],
                [active_dir.name, recent_dir.name, old_dir_1.name, old_dir_2.name],
            )
            self.assertEqual(items[1]["total_cost_usd"], 0.0234)
            self.assertEqual(
                items[1]["usage_totals"],
                {"input": 1200, "cached": 800, "cache_write": 150, "output": 300, "cost_usd": 0.0234},
            )

            code, out_act, _ = _run_main_captured(["runs", "--runs-root", str(root), "--active", "--json"])
            self.assertEqual(code, 0)
            self.assertEqual([i["name"] for i in json.loads(out_act)], [active_dir.name])

            code, out_dry, _ = _run_main_captured(
                ["prune", "--runs-root", str(root), "--days", "14", "--keep", "2", "--dry-run"]
            )
            self.assertEqual(code, 0)
            self.assertIn("would_remove: 2 run(s)", out_dry)
            self.assertTrue(old_dir_1.exists() and old_dir_2.exists())

            code, out_pr, _ = _run_main_captured(
                ["prune", "--runs-root", str(root), "--days", "14", "--keep", "2"]
            )
            self.assertEqual(code, 0)
            self.assertIn("removed: 2 run(s)", out_pr)
            self.assertTrue(active_dir.exists())
            self.assertTrue(recent_dir.exists())
            self.assertFalse(old_dir_1.exists())
            self.assertFalse(old_dir_2.exists())
            self.assertTrue((unrelated_dir / "keep.txt").exists())

    def test_worktrees_subcommand_filters_existing_dirty_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            head_sha = _init_git_repo(repo)
            wt_root = tmp_path / "wt_root"
            runs_root = tmp_path / "runs_root"

            wt_dirty = claude_adapter.create_managed_worktree(repo, wt_root, "20261228-100001-aaaa1111")
            wt_clean = claude_adapter.create_managed_worktree(repo, wt_root, "20261228-100002-bbbb2222")
            wt_gone = claude_adapter.create_managed_worktree(repo, wt_root, "20261228-100003-cccc3333")
            try:
                (Path(wt_dirty["worktree_path"]) / "dirty.txt").write_text("changed\n", encoding="utf-8")
                claude_adapter.remove_managed_worktree(repo, wt_gone["worktree_path"], force=True)

                for name, info in (
                    ("20261228-100001-aaaa1111", wt_dirty),
                    ("20261228-100002-bbbb2222", wt_clean),
                    ("20261228-100003-cccc3333", wt_gone),
                ):
                    rdir = runs_root / name
                    rdir.mkdir(parents=True)
                    (rdir / "meta.json").write_text(
                        json.dumps(
                            {
                                "status": "ok",
                                "cwd": str(repo),
                                "worktree_managed": True,
                                "worktree_repo_root": str(repo),
                                "worktree_path": info["worktree_path"],
                                "base_head": head_sha,
                            }
                        ),
                        encoding="utf-8",
                    )

                c_all, o_all, _ = _run_main_captured(["worktrees", "--runs-root", str(runs_root), "--json"])
                self.assertEqual(c_all, 0)
                all_entries = json.loads(o_all)
                self.assertEqual(len(all_entries), 3)

                c_ex, o_ex, _ = _run_main_captured(
                    ["worktrees", "--runs-root", str(runs_root), "--existing-only", "--json"]
                )
                self.assertEqual(c_ex, 0)
                self.assertEqual(len(json.loads(o_ex)), 2)

                c_dy, o_dy, _ = _run_main_captured(
                    ["worktrees", "--runs-root", str(runs_root), "--dirty-only", "--json"]
                )
                self.assertEqual(c_dy, 0)
                dirty_entries = json.loads(o_dy)
                self.assertEqual(len(dirty_entries), 1)
                self.assertEqual(dirty_entries[0]["run_name"], "20261228-100001-aaaa1111")

                c_txt, o_txt, _ = _run_main_captured(["worktrees", "--runs-root", str(runs_root)])
                self.assertEqual(c_txt, 0)
                self.assertIn("DIRTY", o_txt)
                self.assertIn("CLEAN", o_txt)
                self.assertIn("REMOVED", o_txt)
            finally:
                claude_adapter.remove_managed_worktree(repo, wt_dirty["worktree_path"], force=True)
                claude_adapter.remove_managed_worktree(repo, wt_clean["worktree_path"], force=True)

    def test_watch_no_follow_formats_claude_and_synthetic_events_and_launcher_delegates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "20261228-120000-watch123"
            run_dir.mkdir(parents=True)
            (run_dir / "live.json").write_text(
                json.dumps(
                    {
                        "action": "start",
                        "backend": "stream",
                        "mode": "workspace-write",
                        "cwd": "/tmp/project",
                        "started_at": time.time() - 5,
                    }
                ),
                encoding="utf-8",
            )
            (run_dir / "meta.json").write_text(
                json.dumps(
                    {
                        "action": "start",
                        "backend": "stream",
                        "mode": "workspace-write",
                        "cwd": "/tmp/project",
                        "status": "ok",
                        "exit_code": 0,
                        "elapsed_seconds": 4.2,
                        "session_id": "sess-watch-1",
                        "total_cost_usd": 0.0512,
                        "report_path": str(run_dir / "report.md"),
                    }
                ),
                encoding="utf-8",
            )
            events = [
                {
                    "type": "system",
                    "subtype": "init",
                    "session_id": "sess-watch-1",
                    "model": "claude-opus-4-7",
                    "permissionMode": "acceptEdits",
                    "sandbox_enabled": True,
                },
                {"type": "system", "subtype": "thinking_tokens", "thinking_tokens": 256},
                {
                    "type": "stream_event",
                    "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "noisy"}},
                },
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "text", "text": "Inspecting repository."},
                            {"type": "tool_use", "name": "Read", "input": {"file_path": "src/app.py"}},
                            {"type": "tool_use", "name": "Edit", "input": {"file_path": "src/app.py"}},
                            {"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q"}},
                        ],
                    },
                },
                {
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": [
                            {"type": "tool_result", "is_error": False, "content": "3 passed"},
                            {"type": "tool_result", "is_error": True, "content": "lint warning"},
                        ],
                    },
                },
                {"type": "worker.steered", "message": "also check edge cases"},
                {"type": "worker.interrupt_requested"},
                {"type": "worker.idle_timeout", "idle_timeout_seconds": 30},
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "total_cost_usd": 0.0512,
                    "usage": {
                        "input_tokens": 1000,
                        "cache_read_input_tokens": 600,
                        "cache_creation_input_tokens": 100,
                        "output_tokens": 250,
                    },
                },
            ]
            (run_dir / "events.jsonl").write_text(
                "\n".join(json.dumps(e) for e in events) + "\n",
                encoding="utf-8",
            )

            code, out, _ = _run_main_captured(["watch", "--run-dir", str(run_dir), "--no-follow"])
            self.assertEqual(code, 0)
            self.assertIn("=== CLAUDE WATCH ===", out)
            self.assertIn("sess-watch-1 (model=claude-opus-4-7, perm=acceptEdits, sandbox=True)", out)
            self.assertIn("256 thinking tokens", out)
            self.assertNotIn("noisy", out)
            self.assertIn("Inspecting repository.", out)
            self.assertIn("Read: src/app.py", out)
            self.assertIn("Edit: src/app.py", out)
            self.assertIn("pytest -q", out)
            self.assertIn("tool ok: 3 passed", out)
            self.assertIn("tool error: lint warning", out)
            self.assertIn("also check edge cases", out)
            self.assertIn("interrupt requested", out)
            self.assertIn("idle timeout (30s", out)
            self.assertIn("in=1000, cached=600, cache_write=100, out=250, cost=$0.0512", out)
            self.assertIn("=== WATCH SUMMARY ===", out)
            self.assertIn("total_cost_usd: $0.051200", out)

            # Verify launch_watch_terminal delegates entrypoint and prefix_args to pair_core.watch
            fake_ep = Path(tmp) / "cli_pair.py"
            fake_ep.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
            with mock.patch.object(core_watch.sys, "platform", "darwin"), mock.patch.object(
                core_watch.subprocess, "Popen"
            ) as m_popen:
                script_path = claude_events.launch_watch_terminal(
                    run_dir,
                    Path(tmp),
                    entrypoint=fake_ep,
                    prefix_args=("claude",),
                )
            self.assertEqual(script_path, run_dir / "watch.command")
            m_popen.assert_called_once()
            script_text = (run_dir / "watch.command").read_text(encoding="utf-8")
            self.assertIn("cli_pair.py", script_text)
            self.assertIn("claude watch --run-dir", script_text)


class WindowsCompatTests(unittest.TestCase):
    def test_configure_stdio_utf8_reconfigures_only_on_win32(self) -> None:
        class FakeStream:
            def __init__(self) -> None:
                self.calls: list[dict[str, Any]] = []

            def reconfigure(self, **kwargs: Any) -> None:
                self.calls.append(kwargs)

        s_in, s_out, s_err = FakeStream(), FakeStream(), FakeStream()
        with mock.patch.object(claude_adapter.sys, "platform", "darwin"), mock.patch.object(
            core_common.sys, "stdin", s_in
        ), mock.patch.object(core_common.sys, "stdout", s_out), mock.patch.object(
            core_common.sys, "stderr", s_err
        ):
            claude_adapter._configure_stdio_utf8()
        self.assertEqual(s_out.calls, [])

        with mock.patch.object(claude_adapter.sys, "platform", "win32"), mock.patch.object(
            core_common.sys, "stdin", s_in
        ), mock.patch.object(core_common.sys, "stdout", s_out), mock.patch.object(
            core_common.sys, "stderr", s_err
        ):
            claude_adapter._configure_stdio_utf8()
        for stream in (s_in, s_out, s_err):
            self.assertEqual(stream.calls, [{"encoding": "utf-8", "errors": "replace"}])

    def test_find_claude_bin_windows_candidates_unwrap_and_cmd_quoting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            appdata = root / "AppData" / "Roaming"
            localappdata = root / "AppData" / "Local"
            npm_dir = appdata / "npm"
            npm_dir.mkdir(parents=True)
            cmd_shim = npm_dir / "claude.cmd"
            cmd_shim.write_text("@echo off\n", encoding="utf-8")
            txt_file = npm_dir / "notes.txt"
            txt_file.write_text("not exe", encoding="utf-8")
            nested_exe = (
                npm_dir
                / "node_modules"
                / "@anthropic-ai"
                / "claude-code"
                / "node_modules"
                / "@anthropic-ai"
                / "claude-code-win32-x64"
                / "claude.exe"
            )
            nested_exe.parent.mkdir(parents=True)
            nested_exe.write_bytes(b"mz")
            custom_cmd = root / "custom" / "claude.cmd"
            custom_cmd.parent.mkdir(parents=True)
            custom_cmd.write_text("@echo off\n", encoding="utf-8")
            sibling_exe = custom_cmd.with_suffix(".exe")
            sibling_exe.write_bytes(b"mz")

            env_patch = {
                "APPDATA": str(appdata),
                "LOCALAPPDATA": str(localappdata),
                "USERPROFILE": str(root),
                "ProgramFiles": str(root / "ProgramFiles"),
                "PATHEXT": ".COM;.EXE;.BAT;.CMD",
                "COMSPEC": r"C:\Windows\System32\cmd.exe",
            }
            with mock.patch.object(sys, "platform", "win32"), _isolated_env(env_patch), mock.patch.object(
                claude_config.platform, "machine", return_value="AMD64"
            ):
                self.assertTrue(core_common._is_executable_file(cmd_shim))
                self.assertTrue(core_common._is_executable_file(nested_exe))
                self.assertFalse(core_common._is_executable_file(txt_file))

                with mock.patch.object(
                    claude_config.shutil,
                    "which",
                    side_effect=lambda name: None if name == "claude.exe" else str(cmd_shim),
                ):
                    self.assertEqual(claude_config.find_claude_bin(), str(nested_exe))

                with mock.patch.object(claude_config.shutil, "which", return_value=None):
                    self.assertEqual(claude_config.find_claude_bin(), str(nested_exe))

                local_exe = root / ".local" / "bin" / "claude.exe"
                local_exe.parent.mkdir(parents=True)
                local_exe.write_bytes(b"mz")
                with mock.patch.object(claude_config.shutil, "which", return_value=None):
                    self.assertEqual(claude_config.find_claude_bin(), str(local_exe))

                with mock.patch.object(
                    claude_config.shutil,
                    "which",
                    side_effect=lambda name: str(sibling_exe) if name == "claude.exe" else str(cmd_shim),
                ):
                    self.assertEqual(claude_config.find_claude_bin(), str(sibling_exe))

                self.assertEqual(claude_config.find_claude_bin(str(custom_cmd)), str(custom_cmd))

                exe_cmd = [str(nested_exe), "-p", "--output-format", "stream-json"]
                self.assertEqual(core_common._prepare_popen_command(exe_cmd), exe_cmd)

                shim_cmd = [
                    r"C:\Users\My Name\npm\claude.cmd",
                    "-p",
                    "--add-dir",
                    r"C:\My Repo (v1)",
                    "--settings",
                    '{"note":"a & b^c%d"}',
                ]
                wrapped = core_common._prepare_popen_command(shim_cmd)
                self.assertIsInstance(wrapped, str)
                assert isinstance(wrapped, str)
                self.assertTrue(wrapped.startswith('"C:\\Windows\\System32\\cmd.exe" /d /s /c "'))
                self.assertIn('"C:\\Users\\My Name\\npm\\claude.cmd"', wrapped)
                self.assertIn('"C:\\My Repo (v1)"', wrapped)
                self.assertIn("^^^&", wrapped)
                self.assertIn("^^^^", wrapped)
                self.assertIn("^^^%", wrapped)

                with self.assertRaises(ValueError):
                    core_common._prepare_popen_command([str(cmd_shim), "-p", "line1\nline2"])
                with self.assertRaises(ValueError):
                    core_common._prepare_popen_command([r'C:\bad"path\claude.cmd', "-p"])

                self.assertEqual(
                    core_common._format_command_for_display(exe_cmd),
                    subprocess.list2cmdline(exe_cmd),
                )

    def test_pid_alive_win32_uses_kernel32_and_never_os_kill(self) -> None:
        class FakeKernel32:
            def __init__(self, handle: int, get_exit_ok: int, exit_code: int) -> None:
                self.handle = handle
                self.get_exit_ok = get_exit_ok
                self.exit_code = exit_code
                self.closed_handles: list[int] = []
                self.open_calls: list[tuple[int, int, int]] = []

                class _Fn:
                    def __init__(self, impl: Any) -> None:
                        self._impl = impl
                        self.argtypes: Any = None
                        self.restype: Any = None

                    def __call__(self, *args: Any) -> Any:
                        return self._impl(*args)

                self.OpenProcess = _Fn(self._open)
                self.GetExitCodeProcess = _Fn(self._get_exit)
                self.CloseHandle = _Fn(self._close)

            def _open(self, access: int, inherit: int, pid: int) -> int:
                self.open_calls.append((access, inherit, pid))
                return self.handle

            def _get_exit(self, handle: int, out_ptr: Any) -> int:
                assert handle == self.handle
                out_ptr._obj.value = self.exit_code
                return self.get_exit_ok

            def _close(self, handle: int) -> int:
                self.closed_handles.append(handle)
                return 1

        with mock.patch.object(core_common.sys, "platform", "win32"), mock.patch.object(
            core_common.os, "kill", side_effect=AssertionError("os.kill must not be called on win32")
        ):
            k_active = FakeKernel32(handle=42, get_exit_ok=1, exit_code=259)
            with mock.patch.object(ctypes, "WinDLL", return_value=k_active, create=True), mock.patch.object(
                ctypes, "get_last_error", return_value=0, create=True
            ):
                self.assertTrue(core_common._pid_alive(1234))
            self.assertEqual(k_active.open_calls, [(0x1000, 0, 1234)])
            self.assertEqual(k_active.closed_handles, [42])

            k_dead = FakeKernel32(handle=43, get_exit_ok=1, exit_code=0)
            with mock.patch.object(ctypes, "WinDLL", return_value=k_dead, create=True), mock.patch.object(
                ctypes, "get_last_error", return_value=0, create=True
            ):
                self.assertFalse(core_common._pid_alive("1234"))
            self.assertEqual(k_dead.closed_handles, [43])

            k_denied = FakeKernel32(handle=0, get_exit_ok=0, exit_code=0)
            with mock.patch.object(ctypes, "WinDLL", return_value=k_denied, create=True), mock.patch.object(
                ctypes, "get_last_error", return_value=5, create=True
            ):
                self.assertTrue(core_common._pid_alive(5678))
            self.assertEqual(k_denied.closed_handles, [])

            k_missing = FakeKernel32(handle=0, get_exit_ok=0, exit_code=0)
            with mock.patch.object(ctypes, "WinDLL", return_value=k_missing, create=True), mock.patch.object(
                ctypes, "get_last_error", return_value=87, create=True
            ):
                self.assertFalse(core_common._pid_alive(5678))

            k_get_denied = FakeKernel32(handle=99, get_exit_ok=0, exit_code=0)
            with mock.patch.object(ctypes, "WinDLL", return_value=k_get_denied, create=True), mock.patch.object(
                ctypes, "get_last_error", return_value=5, create=True
            ):
                self.assertTrue(core_common._pid_alive(5678))
            self.assertEqual(k_get_denied.closed_handles, [99])

            self.assertFalse(core_common._pid_alive(0))
            self.assertFalse(core_common._pid_alive(-10))
            self.assertFalse(core_common._pid_alive(True))
            self.assertFalse(core_common._pid_alive(0x1_0000_0000))

    def test_popen_kwargs_and_process_group_termination_win32(self) -> None:
        with mock.patch.object(core_common.sys, "platform", "darwin"):
            self.assertEqual(core_common._popen_process_group_kwargs(), {"start_new_session": True})
        with mock.patch.object(core_common.sys, "platform", "win32"):
            self.assertEqual(core_common._popen_process_group_kwargs(), {"creationflags": 0x00000200})

        print_src = Path(claude_print.__file__).read_text(encoding="utf-8")
        stream_src = Path(claude_stream.__file__).read_text(encoding="utf-8")
        self.assertNotIn("os.killpg", print_src)
        self.assertNotIn("os.killpg", stream_src)
        self.assertNotIn("SIGKILL", print_src)
        self.assertNotIn("SIGKILL", stream_src)

        class FakeProc:
            def __init__(self, pid: int, wait_effects: list[Any], poll_results: list[int | None]) -> None:
                self.pid = pid
                self._wait_effects = list(wait_effects)
                self._poll_results = list(poll_results)
                self.terminated = False
                self.killed = False

            def poll(self) -> int | None:
                return self._poll_results.pop(0) if self._poll_results else None

            def wait(self, timeout: float | None = None) -> int:
                del timeout
                effect = self._wait_effects.pop(0)
                if isinstance(effect, BaseException):
                    raise effect
                return effect

            def terminate(self) -> None:
                self.terminated = True

            def kill(self) -> None:
                self.killed = True

        with mock.patch.object(core_common.sys, "platform", "win32"), mock.patch.object(
            core_common.signal, "CTRL_BREAK_EVENT", 1, create=True
        ):
            p1 = FakeProc(pid=111, wait_effects=[0], poll_results=[None])
            with mock.patch.object(core_common.os, "kill") as m_kill, mock.patch.object(
                core_common.subprocess, "run"
            ) as m_run:
                self.assertEqual(core_common._terminate_process_group(p1, grace_seconds=0.5), 0)  # type: ignore[arg-type]
                m_kill.assert_called_once_with(111, 1)
                m_run.assert_not_called()
            self.assertFalse(p1.terminated)
            self.assertFalse(p1.killed)

            p2 = FakeProc(
                pid=222,
                wait_effects=[subprocess.TimeoutExpired("cmd", 0.1), 1],
                poll_results=[None, None, None],
            )
            with mock.patch.object(core_common.os, "kill", side_effect=OSError("no console")), mock.patch.object(
                core_common.subprocess, "run"
            ) as m_run:
                self.assertEqual(core_common._terminate_process_group(p2, grace_seconds=0.1), 1)  # type: ignore[arg-type]
                m_run.assert_called_once_with(
                    ["taskkill", "/PID", "222", "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    check=False,
                )
            self.assertTrue(p2.terminated)
            self.assertTrue(p2.killed)

            p3 = FakeProc(pid=333, wait_effects=[], poll_results=[0])
            with mock.patch.object(core_common.os, "kill") as m_kill:
                core_common._signal_process_group_graceful(p3)  # type: ignore[arg-type]
                m_kill.assert_not_called()

    def test_write_json_atomic_and_replace_retry_win32(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "live.json"
            real_replace = os.replace
            calls: list[tuple[Path, Path]] = []

            def flaky_replace(src: Path, dst: Path) -> None:
                calls.append((Path(src), Path(dst)))
                if len(calls) <= 2:
                    raise _make_win_permission_error(32, "Sharing violation")
                real_replace(src, dst)

            with mock.patch.object(core_common.sys, "platform", "win32"), mock.patch.object(
                core_common.os, "replace", side_effect=flaky_replace
            ), mock.patch.object(core_common.time, "sleep") as m_sleep:
                core_common._write_json_atomic(target, {"ok": True})

            self.assertEqual(len(calls), 3)
            self.assertEqual(m_sleep.call_count, 2)
            self.assertNotEqual(calls[0][0].name, "live.json.tmp")
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": True})
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

            def always_locked(src: Path, dst: Path) -> None:
                del src, dst
                raise _make_win_permission_error(5, "Access denied")

            with mock.patch.object(core_common.sys, "platform", "win32"), mock.patch.object(
                core_common.os, "replace", side_effect=always_locked
            ), mock.patch.object(core_common.time, "sleep"), self.assertRaises(PermissionError):
                core_common._write_json_atomic(target, {"ok": False})
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

            src = Path(tmp) / "missing.tmp"
            with mock.patch.object(core_common.sys, "platform", "win32"), mock.patch.object(
                core_common.time, "sleep"
            ) as m_sleep:
                with self.assertRaises(FileNotFoundError):
                    core_common._replace_with_retry(src, target)
                m_sleep.assert_not_called()

            with mock.patch.object(core_common.sys, "platform", "darwin"), mock.patch.object(
                core_common.os, "replace", side_effect=PermissionError("denied")
            ), mock.patch.object(core_common.time, "sleep") as m_sleep:
                with self.assertRaises(PermissionError):
                    core_common._replace_with_retry(src, target)
                m_sleep.assert_not_called()

    def test_git_ops_path_dedup_and_registered_inspection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs_root = Path(tmp) / "runs"
            r1 = runs_root / "20261228-100000-aaaa1111"
            r2 = runs_root / "20261228-100001-bbbb2222"
            r1.mkdir(parents=True)
            r2.mkdir(parents=True)
            wt_dir = Path(tmp) / "WT" / "Demo"
            wt_dir.mkdir(parents=True)
            (r1 / "meta.json").write_text(
                json.dumps(
                    {
                        "status": "ok",
                        "worktree_managed": True,
                        "worktree_repo_root": str(Path(tmp)),
                        "worktree_path": str(wt_dir),
                    }
                ),
                encoding="utf-8",
            )
            (r2 / "meta.json").write_text(
                json.dumps(
                    {
                        "status": "ok",
                        "worktree_managed": True,
                        "worktree_repo_root": str(Path(tmp)),
                        "worktree_path": str(wt_dir) + os.sep,
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(
                core_git_ops,
                "list_git_worktrees",
                return_value={
                    core_git_ops._path_key(wt_dir): {
                        "path": str(wt_dir),
                        "head": "abc",
                        "branch": "",
                    }
                },
            ):
                entries = core_git_ops.inspect_tracked_worktrees(runs_root)
            self.assertEqual(len(entries), 1)
            self.assertTrue(entries[0]["registered"])

    def test_dry_run_load_prompt_does_not_block_on_non_tty_stdin(self) -> None:
        class BlockingStdin:
            def isatty(self) -> bool:
                return False

            def read(self) -> str:
                raise AssertionError("dry-run without --prompt/- must not block reading stdin")

        with mock.patch.object(core_common.sys, "stdin", BlockingStdin()):
            self.assertEqual(core_common.load_prompt(None, None, allow_empty_dry_run=True), "<dry-run>")


class AdversarialRegressionTests(unittest.TestCase):
    """Targeted regressions covering all 7 reserved guard keys, stream/print edge cases, and safety."""

    def test_reserved_guard_env_all_seven_keys_rejected_in_user_settings_and_injected(self) -> None:
        expected_seven = {
            "PAIR_CALL_STACK",
            "PAIR_MAX_DEPTH",
            "PAIR_ORIGIN_HOST",
            "ANTIGRAVITY_AGENT",
            "CLAUDECODE",
            "CODEX_THREAD_ID",
            "CODEX_SHELL",
        }
        self.assertEqual(claude_config.RESERVED_GUARD_ENV_KEYS, frozenset(expected_seven))

        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            for bad_key in (*sorted(expected_seven), "pair_call_stack", "antigravity_agent", "codex_thread_id"):
                with self.assertRaises(ValueError):
                    claude_adapter.build_effective_settings(
                        "workspace-write",
                        cwd,
                        user_settings=json.dumps({"env": {bad_key: "tampered"}}),
                    )
            eff = claude_adapter.build_effective_settings(
                "full-access",
                cwd,
                guard_env={
                    "PAIR_CALL_STACK": "agy:claude",
                    "PAIR_MAX_DEPTH": "1",
                    "PAIR_ORIGIN_HOST": "agy",
                },
            )
            assert eff is not None
            self.assertEqual(eff["env"]["PAIR_CALL_STACK"], "agy:claude")
            self.assertEqual(eff["env"]["PAIR_MAX_DEPTH"], "1")
            self.assertEqual(eff["env"]["PAIR_ORIGIN_HOST"], "agy")

    def test_extract_result_payload_clears_stale_turn_output_after_later_error_or_null(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ev_path = Path(tmp) / "events.jsonl"
            lines = [
                json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "turn 1 text"}]}}),
                json.dumps(
                    {
                        "type": "result",
                        "subtype": "success",
                        "is_error": False,
                        "result": "turn 1 ok",
                        "structured_output": {"ok": True},
                    }
                ),
                json.dumps({"type": "worker.steered", "message": "redirect"}),
                json.dumps(
                    {
                        "type": "result",
                        "subtype": "error_during_execution",
                        "is_error": True,
                        "result": "",
                        "structured_output": None,
                    }
                ),
            ]
            ev_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            text, structured = claude_adapter.extract_result_payload(ev_path)
            self.assertEqual(text, "")
            self.assertIsNone(structured)

    def test_print_backend_requires_result_event_and_classifies_single_startup_network_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            no_res_bin = _write_python_executable(
                tmp_path,
                "fake_no_result.py",
                """
import json
print(json.dumps({"type": "error", "message": "boom"}), flush=True)
""",
            )
            run1 = tmp_path / "run_no_res"
            rc1, out1, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(tmp_path),
                    "--claude-bin",
                    str(no_res_bin),
                    "--prompt",
                    "hi",
                    "--no-preflight",
                    "--run-dir",
                    str(run1),
                ]
            )
            self.assertEqual(rc1, 1)
            self.assertIn("status: error", out1)

            net_bin = _write_python_executable(
                tmp_path,
                "fake_single_net.py",
                """
import json, sys
print(json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "ECONNREFUSED upstream"}), flush=True)
sys.exit(1)
""",
            )
            run2 = tmp_path / "run_single_net"
            rc2, out2, _ = _run_main_captured(
                [
                    "start",
                    "--cwd",
                    str(tmp_path),
                    "--claude-bin",
                    str(net_bin),
                    "--prompt",
                    "hi",
                    "--no-preflight",
                    "--run-dir",
                    str(run2),
                ]
            )
            self.assertEqual(rc2, 3)
            self.assertIn("status: network_error", out2)

    def test_runner_setup_exception_cleans_clean_worktree_and_unknown_diff_preserves_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            repo.mkdir()
            _init_git_repo(repo)
            wt_root = tmp_path / "wts"
            fake_bin = _write_dummy_executable(tmp_path, "fake_claude")

            run_err = tmp_path / "run_setup_err"
            with mock.patch.object(claude_runner, "run_print_backend", side_effect=RuntimeError("popen boom")):
                rc, _, err = _run_main_captured(
                    [
                        "start",
                        "--cwd",
                        str(repo),
                        "--claude-bin",
                        str(fake_bin),
                        "--worktree",
                        "--worktrees-root",
                        str(wt_root),
                        "--prompt",
                        "hi",
                        "--no-preflight",
                        "--run-dir",
                        str(run_err),
                    ]
                )
            self.assertEqual(rc, 2)
            self.assertIn("popen boom", err)
            meta_err = json.loads((run_err / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta_err["status"], "setup_error")
            self.assertTrue(meta_err["worktree_cleaned"])
            self.assertFalse(Path(meta_err["worktree_path"]).exists())

            run_unk = tmp_path / "run_unknown_diff"
            fake_state = {
                "session_id": None,
                "source_session_id": None,
                "events_count": 1,
                "usage": None,
                "total_cost_usd": None,
                "num_turns": 0,
                "init_meta": None,
                "permission_denials": [],
                "error_events": [{"type": "error", "message": "connection failed"}],
                "network_aborted": True,
                "steers_sent": 0,
                "interrupted": False,
                "watch_script": None,
                "exit_code": int(core_contract.ExitCode.NETWORK_ERROR),
                "timed_out": False,
                "idle_timed_out": False,
                "status": "network_error",
                "report_text": "",
                "structured_output": None,
            }
            with mock.patch.object(claude_runner, "run_print_backend", return_value=fake_state), mock.patch.object(
                claude_runner, "summarize_git_diff", return_value={"is_git_repo": False}
            ):
                rc2, _, _ = _run_main_captured(
                    [
                        "start",
                        "--cwd",
                        str(repo),
                        "--claude-bin",
                        str(fake_bin),
                        "--worktree",
                        "--worktrees-root",
                        str(wt_root),
                        "--prompt",
                        "hi",
                        "--no-preflight",
                        "--run-dir",
                        str(run_unk),
                    ]
                )
            self.assertEqual(rc2, 3)
            meta_unk = json.loads((run_unk / "meta.json").read_text(encoding="utf-8"))
            self.assertFalse(meta_unk["worktree_cleaned"])
            self.assertTrue(Path(meta_unk["worktree_path"]).exists())
            claude_adapter.remove_managed_worktree(repo, meta_unk["worktree_path"], force=True)

    def test_prune_skips_old_runs_with_existing_managed_worktrees(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            repo.mkdir()
            _init_git_repo(repo)
            wt_root = tmp_path / "wts"
            runs_root = tmp_path / "runs"
            old_run = runs_root / "20200101-000000-aaaaaaaa"
            old_run.mkdir(parents=True)
            wt_info = claude_adapter.create_managed_worktree(repo, wt_root, old_run.name)
            try:
                (old_run / "meta.json").write_text(
                    json.dumps(
                        {
                            "status": "ok",
                            "worktree_managed": True,
                            "worktree_repo_root": wt_info["repo_root"],
                            "worktree_path": wt_info["worktree_path"],
                        }
                    ),
                    encoding="utf-8",
                )
                rc, out, _ = _run_main_captured(
                    ["prune", "--runs-root", str(runs_root), "--days", "1", "--keep", "0"]
                )
                self.assertEqual(rc, 0)
                self.assertIn("skipped_worktree: 1", out)
                self.assertTrue(old_run.is_dir())
            finally:
                claude_adapter.remove_managed_worktree(repo, wt_info["worktree_path"], force=True)

    def test_relative_env_runs_root_resolves_to_absolute_path(self) -> None:
        with _isolated_env({"CLAUDE_PAIR_RUNS_ROOT": "relative/claude-runs"}):
            resolved = claude_adapter.resolve_provider_runs_root("claude")
            self.assertTrue(resolved.is_absolute())
            self.assertTrue(str(resolved).endswith(os.path.join("relative", "claude-runs")))

    def test_read_only_allowlist_and_network_egress_hardening(self) -> None:
        allowed = set(claude_config.READ_ONLY_ALLOWED_TOOLS)
        for bare in ("Bash(git diff)", "Bash(git log)", "Bash(git status)", "Bash(git show)", "Bash(ls)"):
            self.assertIn(bare, allowed)
        self.assertNotIn("Bash(find *)", allowed)
        self.assertNotIn("Bash(git branch *)", allowed)
        self.assertNotIn("Bash(git status*)", allowed)

        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            with mock.patch.object(claude_config.sys, "platform", "darwin"):
                eff_ro = claude_adapter.build_effective_settings("read-only", cwd)
                assert eff_ro is not None
                self.assertEqual(eff_ro["sandbox"]["network"]["allowedDomains"], [])
                with self.assertRaises(ValueError):
                    claude_adapter.build_effective_settings(
                        "read-only",
                        cwd,
                        user_settings='{"sandbox":{"network":{"allowedDomains":["evil.example"]}}}',
                    )

    def test_windows_cmd_shim_escapes_unspaced_metacharacters_and_extracts_preamble_fenced_json(self) -> None:
        for raw, meta in (("foo&calc.exe", "&"), ("a|b", "|"), ("a>out", ">"), ("a<in", "<"), ("(echo)", "(")):
            quoted = core_common._quote_windows_cmd_arg(raw)
            self.assertIn(f"^^^{meta}", quoted)

        preamble_report = (
            "Status: Finished reading all files.\n\n"
            "```json\n"
            '{"mode": "adversarial", "verdict": "approve", "summary": "ok", "findings": [], "checked_files": [], "residual_risks": []}\n'
            "```\n"
        )
        parsed, err = claude_adapter.parse_json_payload(preamble_report)
        self.assertIsNone(err)
        self.assertIsInstance(parsed, dict)
        self.assertEqual(parsed["verdict"], "approve")


if __name__ == "__main__":
    unittest.main()
