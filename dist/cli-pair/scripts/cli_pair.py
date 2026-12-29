#!/usr/bin/env python3
"""Unified Option 3A′ multi-CLI orchestrator (`cli_pair.py <codex|claude|agy> <action>` + `--all` ops)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent


def _bootstrap_import_paths() -> None:
    """Support execution from both materialized `dist/cli-pair/scripts/` and monorepo `orchestrator/cli_pair/`."""
    candidates: list[Path] = [_HERE]
    repo_root = _HERE.parent.parent
    if (repo_root / "core" / "pair_core").is_dir():
        candidates.extend([repo_root / "core", repo_root])
    for cand in candidates:
        s = str(cand)
        if cand.is_dir() and s not in sys.path:
            sys.path.insert(0, s)


_bootstrap_import_paths()

from pair_core.common import configure_utf8_stdio  # noqa: E402
from pair_core.contract import ExitCode  # noqa: E402
from pair_core.doctor import ProviderDoctorConfig, run_doctor  # noqa: E402
from pair_core.ops import (  # noqa: E402
    ProviderOpsConfig,
    run_worktrees_all,
)
from fanout import (  # noqa: E402
    run_fanout,
    run_prune_all_with_fanout,
    run_runs_all_with_fanout,
)
from providers.agy import adapter as agy_adapter  # noqa: E402
from providers.claude import adapter as claude_adapter  # noqa: E402
from providers.codex import adapter as codex_adapter  # noqa: E402

PROVIDER_ADAPTERS: dict[str, Any] = {
    "codex": codex_adapter,
    "claude": claude_adapter,
    "agy": agy_adapter,
}


def detect_sibling_pair_skills(entrypoint: Path) -> list[str]:
    """Detect co-installed standalone `*-pair` sibling skill dirs (supporting symlinked installs)."""
    # Inspect the logical invocation path BEFORE resolving symlinks so symlinked installs
    # like `~/.claude/skills/cli-pair -> .../dist/cli-pair` still detect siblings beside the symlink.
    logical_entry = Path(os.path.abspath(str(entrypoint)))
    candidates: list[Path] = [logical_entry.parent.parent]
    resolved_bundle = entrypoint.resolve().parent.parent
    if resolved_bundle not in candidates:
        candidates.append(resolved_bundle)

    found: list[str] = []
    for bundle_dir in candidates:
        if bundle_dir.name != "cli-pair":
            continue
        skills_parent = bundle_dir.parent
        # Skip ONLY the monorepo's own build output directory `<repo>/dist/`
        if skills_parent.name == "dist" and (skills_parent.parent / "tools" / "build_dist.py").is_file():
            continue
        for name in ("codex-pair", "claude-pair", "agy-pair"):
            if (skills_parent / name / "SKILL.md").is_file() and name not in found:
                found.append(name)
        if found:
            break
    return found


def _maybe_warn_sibling_skills(entrypoint: Path) -> None:
    if os.environ.get("CLI_PAIR_SILENCE_SIBLING_WARNING", "").strip() in ("1", "true", "yes"):
        return
    siblings = detect_sibling_pair_skills(entrypoint)
    if siblings:
        print(
            f"cli_pair.py warning: standalone sibling skill(s) detected alongside cli-pair ({', '.join(siblings)}). "
            "Disable or remove standalone siblings when using unified cli-pair to avoid duplicate routing triggers.",
            file=sys.stderr,
        )


def _all_ops_configs() -> dict[str, ProviderOpsConfig]:
    return {name: mod.get_ops_config() for name, mod in PROVIDER_ADAPTERS.items()}


def _all_doctor_configs() -> dict[str, ProviderDoctorConfig]:
    return {name: mod.get_doctor_config() for name, mod in PROVIDER_ADAPTERS.items()}


def _run_doctor_cmd(
    argv: list[str],
    *,
    logical_entry: Path,
    eff_entry: Path,
) -> int:
    parser = argparse.ArgumentParser(
        prog="cli_pair.py doctor",
        description="Read-only environment, CLI binary, config, and state root diagnostics.",
    )
    parser.add_argument(
        "--provider",
        choices=tuple(PROVIDER_ADAPTERS.keys()),
        default=None,
        help="Check only a single provider instead of all providers.",
    )
    parser.add_argument(
        "--network",
        action="store_true",
        help="Also run read-only HTTPS preflight checks for found provider CLIs.",
    )
    parser.add_argument("--json", action="store_true", help="Output diagnostics as JSON.")
    args = parser.parse_args(argv)
    siblings = detect_sibling_pair_skills(logical_entry)
    return run_doctor(
        args,
        _all_doctor_configs(),
        entrypoint=eff_entry,
        multi_provider=(args.provider is None),
        sibling_conflicts=siblings,
    )


def _run_providers_info(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="cli_pair.py providers")
    parser.add_argument("--json", action="store_true", help="Output capability matrix as JSON.")
    args = parser.parse_args(argv)
    rows: list[dict[str, Any]] = []
    for mod in PROVIDER_ADAPTERS.values():
        cap = mod.CAPABILITIES
        rows.append(
            {
                "name": cap.name,
                "display_name": cap.display_name,
                "session_noun": cap.session_noun,
                "wrapper_session_flag": cap.wrapper_session_flag,
                "cli_resume_flag": cap.cli_resume_flag,
                "default_backend": cap.default_backend,
                "supported_backends": list(cap.supported_backends),
                "supports_fork": cap.supports_fork,
                "supports_mid_turn_steer": cap.supports_mid_turn_steer,
                "supports_interrupt": cap.supports_interrupt,
                "supports_native_ephemeral": cap.supports_native_ephemeral,
            }
        )
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    print("=== CLI-PAIR PROVIDERS ===")
    for r in rows:
        print(
            f"{r['name']:<7} | flag={r['wrapper_session_flag']:<17} | cli={r['cli_resume_flag']:<14} "
            f"| fork={r['supports_fork']} | steer={r['supports_mid_turn_steer']} "
            f"| interrupt={r['supports_interrupt']} | native_ephemeral={r['supports_native_ephemeral']}"
        )
    return 0


def _run_cross_provider_maintenance(action: str, argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog=f"cli_pair.py {action}")
    parser.add_argument("--all", action="store_true", required=True, help="Operate across all providers.")
    parser.add_argument(
        "--runs-root",
        default=None,
        help="Optional parent directory overriding per-provider runs roots as <dir>/<provider>.",
    )
    if action == "runs":
        parser.add_argument("--active", action="store_true", help="Show only currently running tasks.")
        parser.add_argument("--limit", type=int, default=20, help="Maximum combined runs to show.")
        parser.add_argument("--json", action="store_true", help="Output JSON.")
        args = parser.parse_args(argv)
        return run_runs_all_with_fanout(args, _all_ops_configs())
    if action == "worktrees":
        parser.add_argument("--existing-only", action="store_true", help="Show only existing or Git-registered worktrees.")
        parser.add_argument("--dirty-only", action="store_true", help="Show only dirty or HEAD-changed worktrees.")
        parser.add_argument("--json", action="store_true", help="Output JSON.")
        args = parser.parse_args(argv)
        return run_worktrees_all(args, _all_ops_configs())
    if action == "prune":
        parser.add_argument("--days", type=float, default=14.0, help="Remove runs older than N days.")
        parser.add_argument("--keep", type=int, default=20, help="Always keep the newest N runs per provider.")
        parser.add_argument("--dry-run", action="store_true", help="Preview deletions without deleting files.")
        args = parser.parse_args(argv)
        return run_prune_all_with_fanout(args, _all_ops_configs())
    raise ValueError(f"Unsupported cross-provider action: {action}")


def _print_top_help() -> None:
    print(
        """usage: cli_pair.py <provider> <action> [options...]
       cli_pair.py fanout --cwd <dir> [--providers auto|p1,p2] [--receipt review] [options...]
       cli_pair.py doctor [--provider <codex|claude|agy>] [--network] [--json]
       cli_pair.py <runs|worktrees|prune> --all [options...]
       cli_pair.py providers [--json]

Unified cross-CLI delegation and maintenance runner.

Providers:
  codex      OpenAI Codex CLI (exec / app-server; fork, steer, interrupt, native ephemeral)
  claude     Claude Code CLI (print / stream; fork, steer, interrupt, native ephemeral)
  agy        Antigravity CLI (print / stream; interrupt, emulated ephemeral; no fork/steer)

Multi-provider & diagnostics:
  fanout           Run one read-only prompt across 2-3 peer CLIs in parallel (with review comparison)
  doctor           Read-only check of Python, git, provider CLIs, configs, and state roots
  runs --all       List runs across all providers and fanout (prints each resolved root)
  worktrees --all  Audit tracked worktrees across all providers
  prune --all      Prune stale run logs across all providers and fanout (use --dry-run first)
  providers        Inspect supported providers and capability matrix

Run `cli_pair.py <provider> --help` or `cli_pair.py fanout --help` for full flags."""
    )


def main(
    argv: list[str] | None = None,
    *,
    entrypoint: Path | None = None,
) -> int:
    configure_utf8_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    logical_entry = Path(os.path.abspath(str(entrypoint or Path(__file__))))
    eff_entry = logical_entry.resolve()

    if not raw_argv or raw_argv[0] in ("-h", "--help"):
        _print_top_help()
        return int(ExitCode.OK)

    head = raw_argv[0]
    rest = raw_argv[1:]

    if head != "doctor":
        _maybe_warn_sibling_skills(logical_entry)

    if head == "doctor":
        try:
            return _run_doctor_cmd(rest, logical_entry=logical_entry, eff_entry=eff_entry)
        except SystemExit as exc:
            code = exc.code
            return code if isinstance(code, int) else int(ExitCode.USAGE_OR_GUARD)
        except Exception as exc:
            print(f"cli_pair.py error: {exc}", file=sys.stderr)
            return int(ExitCode.USAGE_OR_GUARD)

    if head == "providers":
        try:
            return _run_providers_info(rest)
        except Exception as exc:
            print(f"cli_pair.py error: {exc}", file=sys.stderr)
            return int(ExitCode.USAGE_OR_GUARD)

    if head in ("runs", "worktrees", "prune"):
        if "--all" not in rest and "-h" not in rest and "--help" not in rest:
            print(
                f"cli_pair.py error: pass `<provider> {head}` for a single provider, or `{head} --all` for all providers.",
                file=sys.stderr,
            )
            return int(ExitCode.USAGE_OR_GUARD)
        try:
            return _run_cross_provider_maintenance(head, rest)
        except Exception as exc:
            print(f"cli_pair.py error: {exc}", file=sys.stderr)
            return int(ExitCode.USAGE_OR_GUARD)

    if head == "fanout":
        try:
            return run_fanout(rest, PROVIDER_ADAPTERS, entrypoint=eff_entry)
        except Exception as exc:
            if "--json" in rest:
                print(
                    json.dumps(
                        {
                            "status": "error",
                            "exit_code": int(ExitCode.ERROR),
                            "error": str(exc),
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                print(f"cli_pair.py fanout error: {exc}", file=sys.stderr)
            return int(ExitCode.ERROR)

    adapter_mod = PROVIDER_ADAPTERS.get(head)
    if adapter_mod is not None:
        # When invoked via compatibility shim `scripts/<provider>_run.py`, omit provider prefix in watch commands
        is_shim = eff_entry.name == f"{head}_run.py"
        prefix = () if is_shim else (head,)
        return adapter_mod.main(rest, entrypoint=eff_entry, prefix_args=prefix)

    print(
        f"cli_pair.py error: unknown provider or command {head!r}. "
        f"Expected one of: {', '.join(PROVIDER_ADAPTERS)}, fanout, doctor, runs, worktrees, prune, providers.",
        file=sys.stderr,
    )
    return int(ExitCode.USAGE_OR_GUARD)


if __name__ == "__main__":
    raise SystemExit(main())
