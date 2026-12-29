# Live Control, Maintenance & Recovery

On-demand reference for mid-turn `--backend stream` control, run/worktree maintenance, sandbox-blocked visual QA, and failure recovery. Run `claude_run.py <subcommand> --help` for exact flags.

## Mid-Turn Control (`--backend stream`)

Use only when the user asks to check progress, redirect an active turn, or stop early (requires launching with `--backend stream`):

- **Inspect progress**: `claude_run.py status`
- **Redirect mid-turn**: `claude_run.py steer --message "..."` (supports `--message-file` and repeatable `--image`)
- **Stop early**: `claude_run.py interrupt` — the `interrupt` command itself returns `0` on success / `1` on failure; the original interrupted `start`/`resume`/`fork` process exits with code `5` while preserving `session_id` and logs for `resume` (accepts `--session-id` or `--thread-id` alias).

## Session, Worktree & Archive Maintenance

Default state directories live under `~/.cli-pair/runs/claude` and `~/.cli-pair/worktrees/claude` (override precedence: `--runs-root` / `--worktrees-root` → `CLAUDE_PAIR_RUNS_ROOT` / `CLAUDE_PAIR_WORKTREES_ROOT` → `CLI_PAIR_RUNS_ROOT` / `CLI_PAIR_WORKTREES_ROOT` → `CLI_PAIR_HOME`). Existing legacy `~/.claude-pair/{runs,worktrees}` directories are never deleted or moved automatically; pass `CLAUDE_PAIR_RUNS_ROOT=~/.claude-pair/runs` to inspect or prune legacy archives.

- **List sessions, usage & cost**: `claude_run.py runs`
- **Audit lingering worktrees**: `claude_run.py worktrees`
- **Clean old finished archives**: `claude_run.py prune` (preview with `--dry-run`; active runs and runs with active managed worktrees are untouched)
- **Live event viewer**: `claude_run.py watch` (zero token cost)

## Sandbox-Blocked Render / Visual QA

When a render step is blocked by the sandbox (e.g., headless Chrome PDF export), keep Claude **headless**: have Claude produce the source artifact, run the render command from the host agent, then `resume --image <png>` to close visual QA.

## Recovery

- **Custom gateway / `StructuredOutput` rejection (`error_max_structured_output_retries` or `receipt_valid=false`)**: rerun with `--no-native-json-schema` so `claude_run.py` omits Claude CLI's `--json-schema` flag and validates JSON extracted from `report.md` instead.
- **Permission denials (`permission_denials` in summary / `meta.json`)**: inspect which tool or command was denied under `read-only` or the POSIX OS sandbox; add narrow `--allowed-tools` (or `--add-dir` on `start`), and obtain explicit user approval before passing `--no-sandbox` or `--mode full-access`.
- **Recursion / self-invocation guard blocked (exit code `2`)**: hop-1 host self-detection (`CLAUDECODE` blocks invoking `claude`) and hop-2+ `PAIR_CALL_STACK` / `PAIR_MAX_DEPTH` prevent nested Claude calls by default. Stop and obtain explicit user approval before passing `--allow-nested`.
- **Preflight / network failure (exit code `3`)**: `claude_run.py` resolves `ANTHROPIC_BASE_URL` from env or `~/.claude/settings.json` and auto-skips direct Anthropic preflight when Bedrock, Vertex, or Foundry cloud flags are enabled. Check connectivity/auth first; pass `--no-preflight` only for custom non-HTTPS or special gateway setups.
- **Idle hang (`--idle-timeout`, exit code `1`)**: aborts cleanly after silent seconds while preserving `session_id` and logs; inspect `stderr.log` and `events.jsonl` before deciding to `resume` or `start` fresh.
