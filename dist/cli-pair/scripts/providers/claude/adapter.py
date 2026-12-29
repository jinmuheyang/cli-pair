"""Claude Code CLI provider adapter: capabilities, CLI parser, ops config, and entrypoint."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from pair_core.common import (
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_MAX_INLINE_BYTES,
    DEFAULT_MODE,
    DEFAULT_TIMEOUT_SECONDS,
    _read_json_safe,
    build_child_env,
    check_recursion_guard,
    configure_utf8_stdio,
    find_latest_run_dir,
    load_prompt,
    receipt_presets,
    resolve_images,
    resolve_provider_runs_root,
    resolve_provider_worktrees_root,
    send_control_command,
    truncate_utf8_bytes,
)
from pair_core.contract import ExitCode, ProviderCapabilities
from pair_core.doctor import ProviderDoctorConfig, run_doctor
from pair_core.git_ops import (
    GitNetDeltaTracker,
    create_managed_worktree,
    format_net_delta_summary,
    inspect_tracked_worktrees,
    remove_managed_worktree,
    summarize_git_diff,
)
from pair_core.ops import (
    ProviderOpsConfig,
    collect_run_summary,
    run_interrupt,
    run_prune,
    run_runs,
    run_status,
    run_steer,
    run_worktrees,
)
from pair_core.receipts import (
    ground_review_findings,
    parse_json_payload,
    resolve_output_schema,
    validate_json_schema,
)

from .config import (
    CANDIDATE_CLAUDE_BINS,
    DEFAULT_BACKEND,
    HEADLESS_BLOCKED_TOOLS,
    PROVIDER,
    READ_ONLY_ALLOWED_TOOLS,
    READ_ONLY_DISALLOWED_TOOLS,
    build_effective_settings,
    find_claude_bin,
    inspect_config,
    load_claude_settings,
    preflight_network_check,
    resolve_preflight_targets,
)
from .events import (
    extract_init_metadata,
    extract_last_message_from_events,
    extract_result_payload,
    extract_session_id,
    format_event_line,
    normalize_usage_totals,
    run_watch,
)
from .media import (
    DEFAULT_MAX_IMAGE_BYTES,
    build_user_message_payload,
    encode_image_to_content_block,
)
from .print_backend import build_command, run_print_backend
from .runner import run_claude, run_execution
from .stream_backend import run_stream_backend

CAPABILITIES = ProviderCapabilities(
    name=PROVIDER,
    display_name="Claude",
    session_noun="session",
    wrapper_session_flag="--session-id",
    wrapper_session_aliases=("--thread-id",),
    cli_resume_flag="--resume",
    default_backend=DEFAULT_BACKEND,
    supported_backends=("print", "stream"),
    supports_fork=True,
    supports_mid_turn_steer=True,
    supports_interrupt=True,
    supports_native_ephemeral=True,
    entrypoint_name="claude_run.py",
    steerable_backend="stream",
)


def get_ops_config() -> ProviderOpsConfig:
    """Return shared lifecycle ops configuration for the Claude provider."""
    return ProviderOpsConfig(
        provider=PROVIDER,
        display_name="Claude",
        entrypoint_name=CAPABILITIES.entrypoint_name,
        default_backend=DEFAULT_BACKEND,
        steerable_backend="stream",
        supports_mid_turn_steer=True,
        supports_interrupt=True,
        session_key="session_id",
        source_session_key="source_session_id",
        extract_session_id=extract_session_id,
        format_event_line=format_event_line,
        normalize_usage_totals=normalize_usage_totals,
    )


def get_doctor_config() -> ProviderDoctorConfig:
    """Return shared `pair_core.doctor` configuration for Claude Code."""
    return ProviderDoctorConfig(
        provider=PROVIDER,
        display_name=CAPABILITIES.display_name,
        cli_name="claude",
        bin_flag="--claude-bin",
        find_bin=find_claude_bin,
        preflight_network=preflight_network_check,
        inspect_config=inspect_config,
        install_hint=(
            "Install Claude Code CLI (https://docs.anthropic.com/en/docs/claude-code), "
            "or pass --claude-bin / set CLAUDE_BIN."
        ),
    )


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    """Build the Claude provider CLI argument parser with dynamic default state roots."""
    default_runs_root = str(resolve_provider_runs_root(PROVIDER))
    default_worktrees_root = str(resolve_provider_worktrees_root(PROVIDER))
    receipt_choices = tuple(sorted(receipt_presets().keys()))

    parser = argparse.ArgumentParser(
        prog=prog,
        description="Run local Claude Code CLI non-interactively with zero polling.",
    )
    subparsers = parser.add_subparsers(dest="action", required=True)

    def add_common(sub: argparse.ArgumentParser, *, allow_worktree: bool) -> None:
        sub.add_argument("--cwd", default=os.getcwd(), help="Project root working directory for Claude.")
        sub.add_argument("--prompt", default=None, help="Prompt string (or '-' for stdin).")
        sub.add_argument(
            "--prompt-file",
            default=None,
            help="Path to UTF-8 markdown/text file containing prompt.",
        )
        sub.add_argument(
            "--backend",
            choices=("print", "stream"),
            default=DEFAULT_BACKEND,
            help=(
                "'print' (default) uses single-turn `claude -p --output-format stream-json`; "
                "'stream' uses persistent bidirectional `stream-json` for live mid-turn status/steer/interrupt."
            ),
        )
        sub.add_argument(
            "--mode",
            choices=("workspace-write", "read-only", "full-access"),
            default=DEFAULT_MODE,
            help=(
                "'workspace-write' (default) restricts writes to workspace via acceptEdits + OS sandbox; "
                "'read-only' enforces read-only tools + dontAsk + OS sandbox; "
                "'full-access' bypasses approvals and sandbox (use only when explicitly needed)."
            ),
        )
        sub.add_argument(
            "--model",
            default=None,
            help="Claude model alias or ID (defaults to ~/.claude/settings.json).",
        )
        sub.add_argument(
            "--effort",
            default=None,
            help="Reasoning effort level (low, medium, high, xhigh, max).",
        )
        sub.add_argument(
            "--fallback-model",
            default=None,
            help="Fallback Claude model if primary model is overloaded.",
        )
        sub.add_argument(
            "--max-budget-usd",
            type=float,
            default=None,
            help="Maximum API spend in USD (> 0) passed as --max-budget-usd.",
        )
        sub.add_argument(
            "--settings",
            default=None,
            help="Path to a Claude settings JSON file or inline JSON object string.",
        )
        sub.add_argument(
            "--mcp-config",
            action="append",
            default=[],
            help="Explicit MCP config file path or JSON string (repeatable).",
        )
        sub.add_argument(
            "--allowed-tools",
            action="append",
            default=[],
            help="Additional allowed tool rule(s) merged into --allowedTools (repeatable).",
        )
        sub.add_argument(
            "--disallowed-tools",
            action="append",
            default=[],
            help="Additional disallowed tool rule(s) merged into --disallowedTools (repeatable).",
        )
        sub.add_argument(
            "--append-system-prompt",
            default=None,
            help="Additional system prompt text appended via --append-system-prompt.",
        )
        sub.add_argument(
            "-i",
            "--image",
            action="append",
            default=[],
            help="Attach local image file(s) to the prompt (repeatable; max 20 MB each).",
        )
        sub.add_argument(
            "--claude-bin",
            default=None,
            help="Explicit path to claude CLI binary (defaults to CLAUDE_BIN / PATH / standard locations).",
        )
        if allow_worktree:
            sub.add_argument(
                "--worktree",
                action="store_true",
                help="Run Claude in a new wrapper-managed detached Git worktree (supported by print & stream).",
            )
            sub.add_argument(
                "--worktrees-root",
                default=default_worktrees_root,
                help=f"Root directory for wrapper-managed worktrees (default: {default_worktrees_root}).",
            )
        else:
            sub.add_argument(
                "--worktree",
                action="store_true",
                help=argparse.SUPPRESS,
            )
            sub.add_argument(
                "--worktrees-root",
                default=default_worktrees_root,
                help=argparse.SUPPRESS,
            )
        sub.add_argument(
            "--trust",
            action="store_true",
            help="Opt-in: load user,project,local setting sources (default isolates to `--setting-sources user`).",
        )
        sub.add_argument(
            "--allow-desktop",
            action="store_true",
            help=(
                "Opt-in: omit --no-chrome and default --strict-mcp-config so Claude can access "
                "desktop/Chrome integrations and user MCP servers."
            ),
        )
        sub.add_argument(
            "--no-sandbox",
            action="store_true",
            help="Opt-in: disable wrapper-injected OS sandbox settings in workspace-write / read-only modes.",
        )
        sub.add_argument(
            "--allow-nested",
            action="store_true",
            help="Opt-in: bypass hop-1 host self-detection and PAIR_CALL_STACK recursion depth guard.",
        )
        sub.add_argument(
            "--ephemeral",
            action="store_true",
            help="Run without persisting Claude session files (--no-session-persistence).",
        )
        sub.add_argument(
            "--receipt",
            choices=receipt_choices,
            default=None,
            help="Use a bundled structured JSON receipt schema ('review' or 'task') and save validated receipt.json.",
        )
        sub.add_argument(
            "--output-schema",
            default=None,
            help="Path to a custom JSON Schema file for structured final output (validated and saved as receipt.json).",
        )
        sub.add_argument(
            "--no-native-json-schema",
            action="store_true",
            help=(
                "Opt-in: do not pass --json-schema to Claude CLI; instead validate JSON extracted "
                "from the final report text."
            ),
        )
        sub.add_argument(
            "--dry-run",
            action="store_true",
            help="Print resolved binary and command without executing or creating run directories/worktrees.",
        )
        sub.add_argument(
            "--no-preflight",
            action="store_true",
            help="Skip preflight HTTPS network check before launching claude.",
        )
        sub.add_argument(
            "--watch-terminal",
            action="store_true",
            help="Auto-open a local terminal window (macOS Terminal / Windows Terminal / Linux terminal) to watch live progress (disabled by default).",
        )
        sub.add_argument(
            "--progress",
            choices=["compact", "full", "off"],
            default=None,
            help="Live progress stream on stderr for host terminal panels ('compact' default, 'full', or 'off'; env: CLI_PAIR_PROGRESS).",
        )
        sub.add_argument(
            "--timeout",
            type=int,
            default=DEFAULT_TIMEOUT_SECONDS,
            help=f"Wall-clock timeout in seconds (0 = unlimited; default: {DEFAULT_TIMEOUT_SECONDS}).",
        )
        sub.add_argument(
            "--idle-timeout",
            type=float,
            default=DEFAULT_IDLE_TIMEOUT_SECONDS,
            help="Abort if no events or stderr output arrive for N seconds (0 = disabled; default: 0).",
        )
        sub.add_argument("--run-dir", default=None, help="Directory to store run logs and report.")
        sub.add_argument(
            "--runs-root",
            default=None,
            help=f"Root directory for Claude run archives when --run-dir is omitted (default: {default_runs_root}).",
        )
        sub.add_argument(
            "--max-inline-bytes",
            type=int,
            default=DEFAULT_MAX_INLINE_BYTES,
            help=f"Safety cap for stdout report bytes (0 = no cap; default: {DEFAULT_MAX_INLINE_BYTES}).",
        )

    p_start = subparsers.add_parser("start", help="Start a new Claude session.")
    add_common(p_start, allow_worktree=True)
    p_start.add_argument(
        "--add-dir",
        action="append",
        default=[],
        help="Additional writable directory alongside primary workspace (repeatable; start only).",
    )

    p_resume = subparsers.add_parser("resume", help="Resume an existing Claude session by session_id.")
    add_common(p_resume, allow_worktree=False)
    p_resume.add_argument(
        "--session-id",
        "--thread-id",
        dest="session_id",
        required=True,
        help="Claude session UUID to resume (also accepts --thread-id alias).",
    )

    p_fork = subparsers.add_parser("fork", help="Fork an existing Claude session into a new session.")
    add_common(p_fork, allow_worktree=True)
    p_fork.add_argument(
        "--session-id",
        "--thread-id",
        dest="session_id",
        required=True,
        help="Source Claude session UUID to fork from (also accepts --thread-id alias).",
    )

    p_watch = subparsers.add_parser(
        "watch",
        help="Watch real-time Claude run progress in terminal (0 token cost).",
    )
    p_watch.add_argument(
        "--run-dir",
        default=None,
        help="Specific run directory to watch (defaults to latest under --runs-root).",
    )
    p_watch.add_argument(
        "--runs-root",
        default=default_runs_root,
        help=f"Root directory of Claude runs (default: {default_runs_root}).",
    )
    p_watch.add_argument(
        "--no-follow",
        action="store_true",
        help="Replay existing events and exit immediately without tailing.",
    )
    p_watch.add_argument(
        "--heartbeat",
        type=int,
        default=15,
        help="Seconds between idle heartbeat lines while running (0 disables; default: 15).",
    )

    p_status = subparsers.add_parser("status", help="Inspect compact status of a running or completed run.")
    p_status.add_argument("--run-dir", default=None, help="Specific run directory (defaults to latest).")
    p_status.add_argument(
        "--runs-root",
        default=default_runs_root,
        help=f"Root directory of Claude runs (default: {default_runs_root}).",
    )
    p_status.add_argument("--json", action="store_true", help="Output status as JSON.")

    p_steer = subparsers.add_parser(
        "steer",
        help="Inject mid-turn steering instructions into a running --backend stream session.",
    )
    p_steer.add_argument(
        "--run-dir",
        default=None,
        help="Target run directory (defaults to latest steerable run).",
    )
    p_steer.add_argument(
        "--runs-root",
        default=default_runs_root,
        help=f"Root directory of Claude runs (default: {default_runs_root}).",
    )
    p_steer.add_argument("--message", default=None, help="Steering instruction text (or '-' for stdin).")
    p_steer.add_argument(
        "--message-file",
        default=None,
        help="Path to UTF-8 file containing steering instruction.",
    )
    p_steer.add_argument(
        "-i",
        "--image",
        action="append",
        default=[],
        help="Attach local image file(s) to the steering message (repeatable).",
    )

    p_interrupt = subparsers.add_parser(
        "interrupt",
        help="Gracefully interrupt a running --backend stream turn while preserving session and logs.",
    )
    p_interrupt.add_argument(
        "--run-dir",
        default=None,
        help="Target run directory (defaults to latest steerable run).",
    )
    p_interrupt.add_argument(
        "--runs-root",
        default=default_runs_root,
        help=f"Root directory of Claude runs (default: {default_runs_root}).",
    )

    p_runs = subparsers.add_parser("runs", help="List active and recent Claude runs.")
    p_runs.add_argument(
        "--runs-root",
        default=default_runs_root,
        help=f"Root directory of Claude runs (default: {default_runs_root}).",
    )
    p_runs.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Maximum runs to display (0 = all; default: 20).",
    )
    p_runs.add_argument("--active", action="store_true", help="Show only currently running sessions.")
    p_runs.add_argument("--json", action="store_true", help="Output run list as JSON.")

    p_worktrees = subparsers.add_parser("worktrees", help="Audit tracked Git worktrees across runs.")
    p_worktrees.add_argument(
        "--runs-root",
        default=default_runs_root,
        help=f"Root directory of Claude runs (default: {default_runs_root}).",
    )
    p_worktrees.add_argument(
        "--existing-only",
        action="store_true",
        help="Show only worktrees that still exist on disk or remain registered in Git.",
    )
    p_worktrees.add_argument(
        "--dirty-only",
        action="store_true",
        help="Show only worktrees with uncommitted changes or HEAD movement.",
    )
    p_worktrees.add_argument("--json", action="store_true", help="Output worktree audit as JSON.")

    p_prune = subparsers.add_parser("prune", help="Delete old finished/orphaned run archive directories.")
    p_prune.add_argument(
        "--runs-root",
        default=default_runs_root,
        help=f"Root directory of Claude runs (default: {default_runs_root}).",
    )
    p_prune.add_argument(
        "--days",
        type=float,
        default=14.0,
        help="Remove finished runs older than N days (default: 14).",
    )
    p_prune.add_argument(
        "--keep",
        type=int,
        default=20,
        help="Always keep at least the N newest runs (default: 20).",
    )
    p_prune.add_argument("--dry-run", action="store_true", help="Preview runs to prune without deleting.")

    p_doctor = subparsers.add_parser(
        "doctor",
        help="Read-only check of Claude Code CLI binary, config, state roots, and optional network reachability.",
    )
    p_doctor.add_argument(
        "--claude-bin",
        default=None,
        help="Explicit path to claude CLI binary (defaults to CLAUDE_BIN / PATH / standard locations).",
    )
    p_doctor.add_argument("--network", action="store_true", help="Also run read-only HTTPS preflight check.")
    p_doctor.add_argument("--json", action="store_true", help="Output diagnostics as JSON.")

    return parser


def parse_args(argv: list[str], *, prog: str | None = None) -> argparse.Namespace:
    return build_parser(prog=prog).parse_args(argv)


def _configure_stdio_utf8() -> None:
    """Prevent UnicodeEncodeError/UnicodeDecodeError on legacy Windows pipe codepages."""
    if sys.platform != "win32":
        return
    configure_utf8_stdio()


def main(
    argv: list[str] | None = None,
    *,
    entrypoint: Path | None = None,
    prefix_args: tuple[str, ...] = (),
) -> int:
    _configure_stdio_utf8()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    base_name = entrypoint.name if entrypoint is not None else CAPABILITIES.entrypoint_name
    prog_name = " ".join([base_name, *prefix_args]) if prefix_args else base_name
    ops_cfg = get_ops_config()
    try:
        args = build_parser(prog=prog_name).parse_args(raw_argv)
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
                entrypoint=entrypoint,
                multi_provider=False,
            )
        return run_execution(args, entrypoint=entrypoint, prefix_args=prefix_args)
    except Exception as exc:
        print(f"{prog_name} error: {exc}", file=sys.stderr)
        return int(ExitCode.USAGE_OR_GUARD)


__all__ = [
    "CANDIDATE_CLAUDE_BINS",
    "CAPABILITIES",
    "DEFAULT_BACKEND",
    "DEFAULT_IDLE_TIMEOUT_SECONDS",
    "DEFAULT_MAX_IMAGE_BYTES",
    "DEFAULT_MAX_INLINE_BYTES",
    "DEFAULT_MODE",
    "DEFAULT_TIMEOUT_SECONDS",
    "GitNetDeltaTracker",
    "HEADLESS_BLOCKED_TOOLS",
    "PROVIDER",
    "READ_ONLY_ALLOWED_TOOLS",
    "READ_ONLY_DISALLOWED_TOOLS",
    "_configure_stdio_utf8",
    "_read_json_safe",
    "build_child_env",
    "build_command",
    "build_effective_settings",
    "build_parser",
    "build_user_message_payload",
    "check_recursion_guard",
    "collect_run_summary",
    "create_managed_worktree",
    "encode_image_to_content_block",
    "extract_init_metadata",
    "extract_last_message_from_events",
    "extract_result_payload",
    "extract_session_id",
    "find_claude_bin",
    "find_latest_run_dir",
    "format_event_line",
    "format_net_delta_summary",
    "get_doctor_config",
    "get_ops_config",
    "ground_review_findings",
    "inspect_config",
    "inspect_tracked_worktrees",
    "load_claude_settings",
    "load_prompt",
    "main",
    "normalize_usage_totals",
    "parse_args",
    "parse_json_payload",
    "preflight_network_check",
    "remove_managed_worktree",
    "resolve_images",
    "resolve_output_schema",
    "resolve_preflight_targets",
    "resolve_provider_runs_root",
    "resolve_provider_worktrees_root",
    "run_claude",
    "run_execution",
    "run_interrupt",
    "run_print_backend",
    "run_prune",
    "run_runs",
    "run_status",
    "run_steer",
    "run_stream_backend",
    "run_watch",
    "run_worktrees",
    "send_control_command",
    "summarize_git_diff",
    "truncate_utf8_bytes",
    "validate_json_schema",
]


if __name__ == "__main__":
    raise SystemExit(main())
