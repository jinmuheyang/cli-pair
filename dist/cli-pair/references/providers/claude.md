# Live Control, Maintenance & Recovery

On-demand reference for live inspection/control, run/worktree maintenance, sandbox-blocked visual QA, and failure recovery. Run `cli_pair.py claude <subcommand> --help` for full flags (both `--session-id` and `--thread-id` are accepted on `resume`/`fork`).

## Live Inspection & Mid-Turn Control

Use only when the user asks to check progress, redirect an active turn, or stop early:

- **Inspect progress** (works on `print`, `stream`, and completed runs): runs emit bounded live progress to `stderr` by default (`--progress compact|full|off`, env `CLI_PAIR_PROGRESS`) so host terminal panels stay live without truncating the final report; run `cli_pair.py claude status` or `cli_pair.py claude watch --no-follow` for snapshots (live `watch` blocks, so reserve interactive tailing for the user's terminal or approved cross-platform `--watch-terminal`).
- **Redirect mid-turn** (requires `--backend stream` at launch): `cli_pair.py claude steer --message "..."` (supports `--message-file` and repeatable `--image`).
- **Stop early** (requires `--backend stream` at launch): `cli_pair.py claude interrupt` — the interrupted run exits `5` while preserving `session_id` and logs for `resume`.

## Session, Worktree & Archive Maintenance

State defaults to `~/.cli-pair/{runs,worktrees}/claude`; see `cli_pair.py claude <subcommand> --help` for path/env overrides (legacy `~/.claude-pair` directories are never touched automatically).

- **Diagnose environment & config (read-only)**: `cli_pair.py claude doctor [--network] [--json]`
- **List sessions, usage & cost**: `cli_pair.py claude runs`
- **Audit lingering worktrees**: `cli_pair.py claude worktrees --existing-only` (remove via `worktree.md` Guardrail 4)
- **Clean old finished archives**: `cli_pair.py claude prune --dry-run` (active runs and runs with active managed worktrees are untouched)

## Sandbox-Blocked Render / Visual QA

When a render step is blocked by the sandbox (e.g., headless Chrome PDF export), keep Claude **headless**: have Claude produce the source artifact, run the render command from the host agent, then run `cli_pair.py claude resume --cwd <project> --session-id <UUID> --image <png> --prompt-file <file>` to close visual QA.

## Recovery

- **`StructuredOutput` rejection (`error_max_structured_output_retries` on custom gateways)**: rerun with `--no-native-json-schema` so `cli_pair.py claude` omits `--json-schema` and validates JSON from `report.md` instead. Because `--no-native-json-schema` does **not** inject the schema into the prompt, also instruct Claude in the prompt (or `--append-system-prompt`) to emit a single JSON block matching `schemas/<review|task>-receipt.json` (or your custom schema file).
- **`permission_denials` (in summary / `meta.json`)**: inspect which tool or command was denied under `read-only` or the OS sandbox; treat incomplete runs as blocked, narrow scope with `--allowed-tools` or `--add-dir` on `start`, and obtain explicit user approval before passing `--no-sandbox` or `--mode full-access`.
- **`sandbox_degraded=True` (OS sandbox inactive, e.g., Windows lacks POSIX sandbox)**: OS-level write isolation is not active; disclose this to the user and obtain explicit approval before continuing sensitive write runs.
- **Exit `1` (error, `timeout`, or `idle_timeout`)**: inspect `stderr.log` and `events.jsonl` in the run directory; `resume` with the preserved `session_id` (re-pass `--mode read-only` if the original run was read-only) or distill verified progress into a fresh `start`.
- **Exit `2` (usage/config error or recursion guard — no `run_dir` created)**: check stderr. If blocked by hop-1 self-detection (`CLAUDECODE`) or `PAIR_CALL_STACK` / `PAIR_MAX_DEPTH`, stop and obtain explicit user approval before passing `--allow-nested`.
- **Exit `3` (preflight / network error)**: preflight failures exit before creating a `run_dir` (direct Anthropic preflight auto-skips on Bedrock/Vertex/Foundry). Check connectivity/auth first; pass `--no-preflight` only for gateways that reject unauthenticated preflight probes.
- **Exit `5` (`interrupted`)**: graceful interrupt; `session_id` and logs are intact for `resume` (re-pass `--mode read-only` if the original run was read-only).
