# agy-pair

Standalone, zero-dependency skill for delegating heavy coding, test-guarded fix loops, independent `read-only` adversarial reviews, blind peer collaboration, and managed Git worktree tracks to local **Antigravity CLI (`agy`)** from Claude Code, Codex CLI, or other shell-capable agents.

## Key Capabilities
- **Hardened `read-only` containment**: pins `agentMode: ""`, `toolPermission: "request-review"`, `--sandbox`, `allowNonWorkspaceAccess: false`, and denies `write_file(*)`, `mcp(*)`, `execute_url(*)`, `download_url(*)`, and `read_url(*)` (preserving user-configured `permissions.deny` rules).
- **Headless soft-denial surfacing**: parses `agy` headless auto-denials from `step_update` and `stderr.log` into `permission_denials[]` so exit-`0` soft-denials never pass silently.
- **Native structured receipts (`--receipt review|task`)**: uses `agy --json-schema` + Draft-07 validation + zero-token review file/line grounding.
- **Managed detached worktrees & cross-CWD resume**: `--worktree` isolates writes and resumes cleanly via `agy --conversation <id>`.
- **Emulated `--ephemeral` & graceful `SIGINT` interrupt**: cleans up conversations via `agy conversations clean --yes <id>` and supports live `status` / `interrupt` (exit `5`).
- **Unified state roots**: stores runs/worktrees under `~/.cli-pair/{runs,worktrees}/agy` (overridable via `AGY_PAIR_*`, `CLI_PAIR_*`, or `CLI_PAIR_HOME`).

## Quick Start
```bash
python3 scripts/agy_run.py start --cwd /abs/project --mode read-only --receipt review --prompt-file /abs/prompt.md
python3 scripts/agy_run.py resume --cwd /abs/project --conversation-id <UUID> --prompt-file /abs/followup.md
```
See [GUIDE.md](./GUIDE.md) for full CLI flags, exit codes, and multi-host usage.
