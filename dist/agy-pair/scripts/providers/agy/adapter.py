"""CLI parser, capability descriptor, and entrypoint for the Antigravity CLI (`agy`) provider."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pair_core.common import (
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_MAX_INLINE_BYTES,
    DEFAULT_MODE,
    DEFAULT_TIMEOUT_SECONDS,
    build_child_env,
    check_recursion_guard,
    configure_utf8_stdio,
    resolve_provider_runs_root,
    resolve_provider_worktrees_root,
)
from pair_core.contract import ExitCode, ProviderCapabilities
from pair_core.doctor import ProviderDoctorConfig, run_doctor
from pair_core.git_ops import GitNetDeltaTracker, format_net_delta_summary
from pair_core.ops import (
    ProviderOpsConfig,
    run_interrupt,
    run_prune,
    run_runs,
    run_status,
    run_steer,
    run_worktrees,
)
from pair_core.receipts import ground_review_findings, validate_json_schema

from .config import (
    DEFAULT_BACKEND,
    PROVIDER,
    SUPPORTED_BACKENDS,
    build_effective_settings,
    find_agy_bin,
    inspect_config,
    preflight_network_check,
)
from .events import (
    extract_conversation_id,
    format_event_line,
    normalize_usage_totals,
    run_watch,
)
from .print_backend import build_command
from .runner import run_execution

CAPABILITIES = ProviderCapabilities(
    name=PROVIDER,
    display_name="Antigravity",
    session_noun="conversation",
    wrapper_session_flag="--conversation-id",
    wrapper_session_aliases=("--conversation", "--session-id", "--thread-id"),
    cli_resume_flag="--conversation",
    default_backend=DEFAULT_BACKEND,
    supported_backends=SUPPORTED_BACKENDS,
    supports_fork=False,
    supports_mid_turn_steer=False,
    supports_interrupt=True,
    supports_native_ephemeral=False,
    entrypoint_name="agy_run.py",
    steerable_backend=None,
)


def get_ops_config() -> ProviderOpsConfig:
    return ProviderOpsConfig(
        provider=PROVIDER,
        display_name="AGY",
        entrypoint_name="agy_run.py",
        default_backend=DEFAULT_BACKEND,
        steerable_backend=None,
        supports_mid_turn_steer=False,
        supports_interrupt=True,
        session_key="conversation_id",
        source_session_key="source_conversation_id",
        extract_session_id=extract_conversation_id,
        format_event_line=format_event_line,
        normalize_usage_totals=normalize_usage_totals,
    )


def get_doctor_config() -> ProviderDoctorConfig:
    """Return shared `pair_core.doctor` configuration for Antigravity CLI (`agy`)."""
    return ProviderDoctorConfig(
        provider=PROVIDER,
        display_name=CAPABILITIES.display_name,
        cli_name="agy",
        bin_flag="--agy-bin",
        find_bin=find_agy_bin,
        preflight_network=preflight_network_check,
        inspect_config=inspect_config,
        install_hint=(
            "Install Antigravity CLI (`agy`) and sign in (`agy login --status`), "
            "or pass --agy-bin / set AGY_BIN."
        ),
    )


def _add_execution_arguments(sub: argparse.ArgumentParser, *, is_start: bool) -> None:
    sub.add_argument("--cwd", required=True, help="Project root working directory for `agy`.")
    sub.add_argument("--prompt", default=None, help="Prompt string (or '-' for stdin).")
    sub.add_argument("--prompt-file", default=None, help="Path to UTF-8 markdown/text file containing prompt.")
    sub.add_argument(
        "--backend",
        choices=list(SUPPORTED_BACKENDS),
        default=DEFAULT_BACKEND,
        help="'print' (default) uses `agy -p`; 'stream' uses `agy --input-format stream-json --output-format stream-json`.",
    )
    sub.add_argument(
        "--mode",
        choices=["workspace-write", "read-only", "full-access"],
        default=DEFAULT_MODE,
        help="Execution containment mode ('workspace-write', 'read-only', or approval-gated 'full-access').",
    )
    sub.add_argument("--model", default=None, help="Antigravity model slug (defaults to settings.json).")
    sub.add_argument("--effort", default=None, help="Reasoning effort level (low|medium|high|xhigh|max).")
    sub.add_argument("--agent", default=None, help="Custom agent name (`agy agents`).")
    sub.add_argument("-i", "--image", action="append", default=[], help="Attach local image path(s) via read_file allowlist (repeatable).")
    sub.add_argument("--agy-bin", default=None, help="Explicit path to `agy` CLI binary (defaults to AGY_BIN / PATH).")
    sub.add_argument("--settings", default=None, help="Optional extra JSON object or JSON file merged into effective_settings.json.")
    sub.add_argument("--add-dir", action="append", default=[], help="Additional workspace directory (repeatable).")
    if is_start:
        sub.add_argument("--worktree", action="store_true", help="Run `agy` inside a wrapper-managed detached Git worktree.")
        sub.add_argument("--worktrees-root", default=None, help="Override managed worktrees root directory.")
    sub.add_argument("--allow-desktop", action="store_true", help="Opt-in: omit default headless MCP/browser deny rules.")
    sub.add_argument("--no-sandbox", action="store_true", help="Opt-in: disable `--sandbox` / `enableTerminalSandbox`.")
    sub.add_argument("--allow-nested", action="store_true", help="Opt-in: bypass hop-1 host self-detection / PAIR_CALL_STACK guard.")
    sub.add_argument("--ephemeral", action="store_true", help="Emulate ephemeral run via post-run `agy conversations clean --yes <id>`.")
    sub.add_argument("--receipt", choices=["review", "task"], default=None, help="Bind bundled structured JSON receipt schema.")
    sub.add_argument("--output-schema", default=None, help="Path to custom JSON Schema file for structured output.")
    sub.add_argument("--dry-run", action="store_true", help="Print resolved command and effective settings summary without executing.")
    sub.add_argument("--no-preflight", action="store_true", help="Skip preflight HTTPS reachability check.")
    sub.add_argument(
        "--watch-terminal",
        action="store_true",
        help="Opt-in: auto-open a local terminal window (macOS Terminal / Windows Terminal / Linux terminal) to tail progress.",
    )
    sub.add_argument(
        "--progress",
        choices=["compact", "full", "off"],
        default=None,
        help="Live progress stream on stderr for host terminal panels ('compact' default, 'full', or 'off'; env: CLI_PAIR_PROGRESS).",
    )
    sub.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS, help="Wall-clock timeout in seconds (0 = unlimited).")
    sub.add_argument("--idle-timeout", type=float, default=DEFAULT_IDLE_TIMEOUT_SECONDS, help="Abort after N idle seconds (0 = disabled).")
    sub.add_argument("--run-dir", default=None, help="Explicit directory to store run logs and report.")
    sub.add_argument("--runs-root", default=None, help="Override runs root directory.")
    sub.add_argument("--max-inline-bytes", type=int, default=DEFAULT_MAX_INLINE_BYTES, help="Max UTF-8 bytes of report printed inline.")


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog or "agy_run.py",
        description="Structured wrapper for local Antigravity CLI (`agy`) delegation, review, peer collaboration, and worktrees.",
    )
    subparsers = parser.add_subparsers(dest="action", required=True)

    p_start = subparsers.add_parser("start", help="Start a fresh Antigravity conversation.")
    _add_execution_arguments(p_start, is_start=True)

    p_resume = subparsers.add_parser("resume", help="Resume an existing Antigravity conversation by ID.")
    p_resume.add_argument(
        "--conversation-id",
        "--conversation",
        "--session-id",
        "--thread-id",
        dest="conversation_id",
        required=True,
        help="Existing conversation ID to resume (underlying CLI uses `--conversation <id>`).",
    )
    _add_execution_arguments(p_resume, is_start=False)

    # Explicit `fork` stub so callers get clean exit code 2 (unsupported capability) instead of argparse confusion
    p_fork = subparsers.add_parser("fork", help="Unsupported in headless `agy` (`/fork` is TUI-only; exits 2).")
    p_fork.add_argument("--conversation-id", "--conversation", "--session-id", "--thread-id", dest="conversation_id", default=None)

    p_watch = subparsers.add_parser("watch", help="Tail live progress of an active `agy` run.")
    p_watch.add_argument("--run-dir", default=None, help="Target run directory (defaults to latest).")
    p_watch.add_argument("--runs-root", default=None, help="Override runs root directory.")
    p_watch.add_argument("--no-follow", action="store_true", help="Replay existing events and exit.")
    p_watch.add_argument("--heartbeat", type=float, default=20.0, help="Heartbeat interval in seconds (0 = disabled).")

    p_status = subparsers.add_parser("status", help="Inspect current status of an active or finished `agy` run.")
    p_status.add_argument("--run-dir", default=None, help="Target run directory (defaults to latest).")
    p_status.add_argument("--runs-root", default=None, help="Override runs root directory.")
    p_status.add_argument("--json", action="store_true", help="Output JSON.")

    p_steer = subparsers.add_parser("steer", help="Unsupported in `agy` (exits 2; use `interrupt` + `resume`).")
    p_steer.add_argument("--run-dir", default=None)
    p_steer.add_argument("--runs-root", default=None)
    p_steer.add_argument("--message", default=None)
    p_steer.add_argument("--message-file", default=None)
    p_steer.add_argument("-i", "--image", action="append", default=[])

    p_interrupt = subparsers.add_parser("interrupt", help="Send graceful SIGINT interrupt to an active `agy` run.")
    p_interrupt.add_argument("--run-dir", default=None, help="Target run directory (defaults to latest active).")
    p_interrupt.add_argument("--runs-root", default=None, help="Override runs root directory.")

    p_runs = subparsers.add_parser("runs", help="List recorded `agy` runs.")
    p_runs.add_argument("--runs-root", default=None, help="Override runs root directory.")
    p_runs.add_argument("--active", action="store_true", help="Show only currently running tasks.")
    p_runs.add_argument("--limit", type=int, default=20, help="Max runs to display.")
    p_runs.add_argument("--json", action="store_true", help="Output JSON.")

    p_wt = subparsers.add_parser("worktrees", help="Audit tracked `agy` Git worktrees.")
    p_wt.add_argument("--runs-root", default=None, help="Override runs root directory.")
    p_wt.add_argument("--existing-only", action="store_true", help="Show only existing or Git-registered worktrees.")
    p_wt.add_argument("--dirty-only", action="store_true", help="Show only dirty or HEAD-changed worktrees.")
    p_wt.add_argument("--json", action="store_true", help="Output JSON.")

    p_prune = subparsers.add_parser("prune", help="Prune stale `agy` run log directories (preserves active & worktree-backed runs).")
    p_prune.add_argument("--runs-root", default=None, help="Override runs root directory.")
    p_prune.add_argument("--days", type=float, default=14.0, help="Remove runs older than N days.")
    p_prune.add_argument("--keep", type=int, default=20, help="Always keep the newest N runs.")
    p_prune.add_argument("--dry-run", action="store_true", help="Preview deletions without removing files.")

    p_doctor = subparsers.add_parser(
        "doctor",
        help="Read-only check of Antigravity CLI (`agy`) binary, config, state roots, and optional network reachability.",
    )
    p_doctor.add_argument(
        "--agy-bin",
        default=None,
        help="Explicit path to `agy` CLI binary (defaults to AGY_BIN / PATH / standard locations).",
    )
    p_doctor.add_argument("--network", action="store_true", help="Also run read-only HTTPS preflight check.")
    p_doctor.add_argument("--json", action="store_true", help="Output diagnostics as JSON.")

    return parser


def main(
    argv: list[str] | None = None,
    *,
    entrypoint: Path | None = None,
    prefix_args: tuple[str, ...] = (),
) -> int:
    configure_utf8_stdio()
    prog = " ".join([entrypoint.name, *prefix_args]) if entrypoint is not None else None
    parser = build_parser(prog=prog)
    # Allow `fork` to pass arbitrary extra flags cleanly before returning exit 2
    if argv is not None and argv and argv[0] == "fork":
        print(
            "agy_run.py error: Antigravity CLI (`agy`) does not support headless fork (`/fork` is TUI-only). "
            "Use `start` for a fresh conversation or `resume --conversation-id <id>`.",
            file=sys.stderr,
        )
        return int(ExitCode.USAGE_OR_GUARD)

    args = parser.parse_args(argv)
    if getattr(args, "runs_root", None) is None:
        args.runs_root = str(resolve_provider_runs_root(PROVIDER))

    ops_cfg = get_ops_config()
    eff_entry = entrypoint or Path(__file__).resolve()

    try:
        if args.action in ("start", "resume", "fork"):
            return run_execution(args, entrypoint=eff_entry, prefix_args=prefix_args)
        if args.action == "watch":
            return run_watch(args)
        if args.action == "status":
            return run_status(args, ops_cfg)
        if args.action == "steer":
            return run_steer(args, ops_cfg)
        if args.action == "interrupt":
            return run_interrupt(args, ops_cfg)
        if args.action == "runs":
            return run_runs(args, ops_cfg)
        if args.action == "worktrees":
            return run_worktrees(args, ops_cfg)
        if args.action == "prune":
            return run_prune(args, ops_cfg)
        if args.action == "doctor":
            return run_doctor(
                args,
                {PROVIDER: get_doctor_config()},
                entrypoint=eff_entry,
                multi_provider=False,
            )
        raise ValueError(f"Unknown action: {args.action}")
    except Exception as exc:
        print(f"agy_run.py error: {exc}", file=sys.stderr)
        return int(ExitCode.USAGE_OR_GUARD)


__all__ = [
    "CAPABILITIES",
    "GitNetDeltaTracker",
    "build_child_env",
    "build_command",
    "build_effective_settings",
    "build_parser",
    "check_recursion_guard",
    "find_agy_bin",
    "format_net_delta_summary",
    "get_doctor_config",
    "get_ops_config",
    "ground_review_findings",
    "inspect_config",
    "main",
    "preflight_network_check",
    "resolve_provider_runs_root",
    "resolve_provider_worktrees_root",
    "validate_json_schema",
]
