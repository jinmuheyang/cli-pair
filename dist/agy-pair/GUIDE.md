# Antigravity Pair (`agy-pair`) Guide

## Prerequisites
- Local `agy` CLI installed and authenticated (`agy login --status`).
- Python 3.9+ (stdlib only, zero third-party packages).

## Core Commands
```bash
# 1. Start a workspace-write coding task inside an isolated detached worktree
python3 scripts/agy_run.py start --cwd /abs/project --worktree --receipt task --prompt-file /abs/prompt.md

# 2. Start a hardened read-only adversarial review
python3 scripts/agy_run.py start --cwd /abs/project --mode read-only --receipt review --prompt-file /abs/review.md

# 3. Resume an existing conversation (accepts --conversation-id, --conversation, --session-id, --thread-id)
python3 scripts/agy_run.py resume --cwd /abs/project --conversation-id <UUID> --prompt-file /abs/followup.md

# 4. Inspect or interrupt an active run
python3 scripts/agy_run.py status [--run-dir <run_dir>]
python3 scripts/agy_run.py watch [--run-dir <run_dir>]
python3 scripts/agy_run.py interrupt [--run-dir <run_dir>]

# 5. Audit runs, worktrees, and prune old archives
python3 scripts/agy_run.py runs --limit 20
python3 scripts/agy_run.py worktrees --existing-only
python3 scripts/agy_run.py prune --days 14 --keep 20 --dry-run
```

## Known `agy` CLI Boundaries
- **No headless `fork`** (`/fork` is TUI-only) → `agy_run.py fork` exits `2`.
- **No mid-turn `steer`** (`control_request` exits `2` in `agy`) → `agy_run.py steer` exits `2`; use `interrupt` + `resume`.
- **Emulated `--ephemeral`** → runs `agy conversations clean --yes <id>` with `stdin=DEVNULL` in `finally`.

## Exit Codes
- `0`: Completed (`ok`) — still check `permission_denials`, `sandbox_degraded`, and `receipt_valid`!
- `1`: Execution failure, `timeout`, or `idle_timeout`.
- `2`: Usage/config error, unsupported capability (`fork`/`steer`), hop-1 self-call (`ANTIGRAVITY_AGENT`), `PAIR_CALL_STACK` guard, or unsafe user `settings.json` conflict in `read-only` mode.
- `3`: Preflight HTTPS failure or startup connection error (`network_error`).
- `5`: Wrapper-requested graceful `SIGINT` interrupt (`interrupted`).
