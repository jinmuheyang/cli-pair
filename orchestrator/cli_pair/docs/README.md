# cli-pair

Unified multi-CLI orchestration skill and zero-dependency Python runtime for delegating heavy coding, test-guarded fix loops, independent `read-only` adversarial reviews, blind peer collaboration, and managed detached Git worktrees across **Codex CLI**, **Claude Code CLI**, and **Antigravity CLI (`agy`)**.

## Why `cli-pair` (Option 3A′)?
- **1× context load, zero routing collision**: one unified `SKILL.md` replaces installing three overlapping skills on multi-CLI hosts, with a compact 1-hop Provider Delta table inline and provider ops docs loaded only on recovery/control.
- **Unified state root (`~/.cli-pair/`)**: all runs and managed worktrees live under `~/.cli-pair/{runs,worktrees}/<provider>` (non-destructive toward legacy `~/.gemini/codex-pair-*` and `~/.claude-pair/*` folders).
- **Provider-scoped CLI + cross-provider maintenance**:
  ```bash
  python3 scripts/cli_pair.py codex start --cwd /abs/project --mode read-only --receipt review --prompt-file /abs/prompt.md
  python3 scripts/cli_pair.py claude start --cwd /abs/project --worktree --receipt task --prompt-file /abs/prompt.md
  python3 scripts/cli_pair.py agy start --cwd /abs/project --mode read-only --ephemeral --prompt-file /abs/prompt.md
  python3 scripts/cli_pair.py runs --all
  python3 scripts/cli_pair.py worktrees --all --existing-only
  python3 scripts/cli_pair.py prune --all --days 14 --keep 20 --dry-run
  ```
- **Backward-compatible shims**: `scripts/{codex,claude,agy}_run.py` forward transparently to `cli_pair.py <provider> ...`.
- **Cross-host packaging**: works out-of-the-box on Antigravity, Claude Code (`.claude-plugin/plugin.json`), and OpenAI Codex CLI (Python 3.9+ stdlib-only).

See [GUIDE.md](./GUIDE.md) for installation, host setup, environment overrides, and exit-code details.
