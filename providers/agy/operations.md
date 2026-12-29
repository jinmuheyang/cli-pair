# Live Control, Maintenance & Recovery

On-demand reference for live inspection, graceful interrupt, run/worktree maintenance, sandbox-blocked visual QA, and failure recovery. Run `{{DISPATCH_CMD}} <subcommand> --help` for full flags (`resume` accepts `--conversation-id`, `--conversation`, `--session-id`, or `--thread-id`).

## Live Inspection & Graceful Interrupt

Use only when the user asks to check progress or stop an active run early:

- **Inspect progress**: runs emit bounded live progress to `stderr` by default (`--progress compact|full|off`, env `CLI_PAIR_PROGRESS`) so host terminal panels stay live without truncating the final report; run `{{DISPATCH_CMD}} status [--run-dir <run_dir>]` or `{{DISPATCH_CMD}} watch [--run-dir <run_dir>] --no-follow` for snapshots (live `watch` blocks, so reserve interactive tailing for the user's terminal or approved cross-platform `--watch-terminal`).
- **Stop early**: `{{DISPATCH_CMD}} interrupt [--run-dir <run_dir>]` — sends graceful `SIGINT` (`CTRL_BREAK_EVENT` on Windows); the interrupted run exits `5` while preserving `conversation_id` and logs for `resume`.
- **Redirect a running task**: run `interrupt` followed by `resume` (re-pass `--mode read-only` if the original run was read-only); `steer` and headless `fork` exit `2`.

## Run, Worktree & Archive Maintenance

State defaults to `~/.cli-pair/{runs,worktrees}/agy`; see `{{DISPATCH_CMD}} <subcommand> --help` for path/env overrides.

- **Diagnose environment & config (read-only)**: `{{DISPATCH_CMD}} doctor [--network] [--json]`
- **List conversations & usage**: `{{DISPATCH_CMD}} runs`
- **Audit lingering worktrees**: `{{DISPATCH_CMD}} worktrees --existing-only` (remove via `worktree.md` Guardrail 4)
- **Clean old finished archives**: `{{DISPATCH_CMD}} prune --dry-run` (active runs and runs with active managed worktrees are untouched)

## Sandbox-Blocked Render / Visual QA

`{{DISPATCH_CMD}}` runs **headless** with `mcp(*)`, `execute_url(*)`, and `download_url(*)` denied by default. When a render or browser step is blocked, keep `agy` headless: have `agy` produce the source artifact, render or inspect UI in the host agent, then run `{{DISPATCH_CMD}} resume --cwd <project> --conversation-id <UUID> --image <png> --prompt-file <file>` to close visual QA (obtain explicit user approval before passing `--allow-desktop`).

## Recovery

- **Exit `0` with `permission_denials` or `sandbox_degraded=True`**: in headless mode, unapproved tools are **soft-denied** while `agy` still exits `0`. Treat soft-denied runs as incomplete/blocked: inspect `permission_denials` (`meta.json`), `events.jsonl`, and `stderr.log`, then narrow scope / pass `--add-dir` or obtain explicit user approval before relaxing permissions (`--no-sandbox` / `--mode full-access`). If `sandbox_degraded=True` in `workspace-write`, the host lacks an OS terminal sandbox and auto-denies shell commands — pause for approval before passing `--no-sandbox`. If an attached `--image` was denied by a user-global `permissions.deny` rule, resolve that rule and re-run rather than accepting a blind review.
- **Exit `1` (`error`, `timeout`, or `idle_timeout`)**: inspect `stderr.log` and `events.jsonl`; `resume` with the preserved `conversation_id` (re-pass `--mode read-only` if the original run was read-only) or distill verified progress into a fresh `start`.
- **Exit `2` (usage/config, capability, or guard blocked — no `run_dir` created)**: triggered by `fork`/`steer`, hop-1 self-invocation (`ANTIGRAVITY_AGENT`) or `PAIR_CALL_STACK` / `PAIR_MAX_DEPTH`, or fail-closed `read-only` conflicts (`toolPermission == "always-proceed"` or broad `command(*)` / `unsandboxed(*)` allow rules in `~/.gemini/antigravity-cli/settings.json`, or `--settings` setting `agentMode != ""`). On recursion guards, stop for explicit `--allow-nested` approval; on `settings.json` conflicts, ask the user to tighten the persistent setting rather than bypassing `read-only`.
- **Exit `3` (`network_error`)**: preflight HTTPS check failed (no `run_dir` created) or startup connection dropped (clean managed worktrees are auto-removed). Verify connectivity and `agy login --status` before retrying.
- **Exit `5` (`interrupted`)**: wrapper-requested graceful interrupt; `conversation_id` and logs are intact for `resume` (re-pass `--mode read-only` if the original run was read-only).
- **`--ephemeral` cleanup**: emulated post-run via `agy conversations clean --yes <id>`; check `ephemeral_cleanup_ok` in `meta.json` if debugging leftover conversations (cleanup failure never masks the primary exit code).
