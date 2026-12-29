# CLI Pair (`cli-pair`) User Guide

## Installing on Multi-CLI Hosts
Install into your host's skills directory via `uvx --from git+https://github.com/jinmuheyang/cli-pair.git cli-pair install`, `install.sh` / `install.ps1` / `install.py`, an agent following [`INSTALL_FOR_AGENTS.md`](./INSTALL_FOR_AGENTS.md), or a manual copy/symlink into `~/.gemini/config/skills/cli-pair`, `~/.claude/skills/cli-pair`, or `~/.codex/skills/cli-pair`.

Verify your setup read-only at any time with:
```bash
python3 scripts/cli_pair.py doctor [--provider codex|claude|agy] [--network] [--json]
```

> **Upgrading from standalone `codex-pair` / `claude-pair` / `agy-pair`**: Remove or disable the standalone sibling directories in the same `skills/` folder to prevent duplicate skill triggers (`cli_pair.py` and `doctor` emit a non-blocking warning if sibling skills remain).

## State Root Precedence
For each provider (`codex`, `claude`, `agy`), runs and worktrees roots resolve in this exact order:
1. Explicit CLI flag (`--runs-root` / `--worktrees-root`)
2. Provider-specific env var (`CODEX_PAIR_*_ROOT`, `CLAUDE_PAIR_*_ROOT`, `AGY_PAIR_*_ROOT`)
3. Unified env var (`CLI_PAIR_RUNS_ROOT` / `CLI_PAIR_WORKTREES_ROOT` → `<root>/<provider>`)
4. Unified home env var (`CLI_PAIR_HOME` → `<home>/{runs,worktrees}/<provider>`)
5. Default: `~/.cli-pair/{runs,worktrees}/<provider>`

Legacy `~/.gemini/codex-pair-*` and `~/.claude-pair/*` directories are **never modified or deleted automatically**; `runs` and `worktrees` print a read-only hint if non-empty legacy roots exist.

## Recursion & Host Self-Detection Guard
- Hop 1 detects `ANTIGRAVITY_AGENT` (`agy`), `CLAUDECODE` (`claude`), and `CODEX_THREAD_ID`/`CODEX_SHELL` (`codex`) and blocks self-invocation with exit `2` unless `--allow-nested` is approved.
- `build_child_env()` strips all four host markers before spawning a child CLI and tracks chains via `PAIR_CALL_STACK` (`:` separator) and `PAIR_ORIGIN_HOST` against `PAIR_MAX_DEPTH` (default `1`).

## Parallel Multi-Provider Fan-Out (`fanout`)
- Dispatch one `read-only` prompt to 2–3 peer CLIs in parallel via `cli_pair.py fanout --cwd <dir> --prompt-file <file> [--providers auto|codex,claude] [--receipt review] [--provider-model p=m] [--provider-effort p=e] [--provider-budget-usd claude=usd] [--json]`.
- Fan-out artifacts are stored as self-contained units under `~/.cli-pair/runs/fanout/<fanout_id>/` (with `meta.json`, `comparison.json`, `report.md`, and `members/<provider>/`), and are automatically listed by `runs --all` and atomically cleaned by `prune --all`.
- On `--receipt review`, any member with `receipt_valid=false` marks the fan-out as failed (exit `1`) while still returning full reports and comparison for valid members.

## Canonical Exit Codes
- `0`: Completed (`ok`) — verify `receipt_valid`, `permission_denials`, and `sandbox_degraded`!
- `1`: Execution failure, `timeout`, or `idle_timeout`.
- `2`: Usage/config error, unsupported capability (e.g. `agy fork`/`steer`), or recursion/self-call guard blocked.
- `3`: Network preflight failure or startup connection error (`network_error`).
- `4`: Codex desktop lock (`locked_by_desktop`).
- `5`: Wrapper-requested graceful `interrupt` (`interrupted`).
