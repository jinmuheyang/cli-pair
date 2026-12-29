# cli-pair

**Monorepo Single Source of Truth (SSOT)** for cross-CLI agent delegation across **OpenAI Codex CLI**, **Claude Code CLI**, and **Antigravity CLI (`agy`)** — Python 3.9+ stdlib-only, zero external dependencies.

## Architecture (Option 3A′)

This repository maintains **one canonical implementation** (`core/pair_core/`, `core/schemas/`, `core/protocols/`, `providers/{codex,claude,agy}/`, `orchestrator/cli_pair/`) and deterministically materializes **four self-contained, zero-dependency skill bundles** under `dist/` via `python3 tools/build_dist.py`:

| Generated Bundle | Target Audience | Entrypoint |
|---|---|---|
| [`dist/cli-pair/`](./dist/cli-pair/) | **Multi-CLI hosts** (Antigravity, Claude Code, Codex): 1× context load, zero routing collision, 1-hop dispatch + `.claude-plugin/plugin.json` + thin `*_run.py` shims | `scripts/cli_pair.py <codex\|claude\|agy> <action>` |
| [`dist/codex-pair/`](./dist/codex-pair/) | **Standalone single-CLI release** (100% self-contained, zero external deps; mirrors to `jinmuheyang/codex-pair`) | `scripts/codex_run.py <action>` |
| [`dist/claude-pair/`](./dist/claude-pair/) | **Standalone single-CLI release** (100% self-contained, zero external deps; mirrors to `jinmuheyang/claude-pair`) | `scripts/claude_run.py <action>` |
| [`dist/agy-pair/`](./dist/agy-pair/) | **Standalone single-CLI release** (100% self-contained, zero external deps; mirrors to `jinmuheyang/agy-pair`) | `scripts/agy_run.py <action>` |

## Key Features
- **Unified state root (`~/.cli-pair/{runs,worktrees}/<provider>`)** with 5-level precedence (`--runs-root` > `{PROVIDER}_PAIR_*` > `CLI_PAIR_*` > `CLI_PAIR_HOME` > default) and non-destructive coexistence with legacy directories.
- **Hop-1 host self-detection + hop-2+ recursion guard**: detects `ANTIGRAVITY_AGENT`, `CLAUDECODE`, `CODEX_THREAD_ID`/`CODEX_SHELL` to block accidental self-calls (exit `2`), scrubs all foreign host markers on child spawn, and tracks chains via `PAIR_CALL_STACK` (`:`).
- **Hardened `read-only` & headless isolation**: OS sandbox + explicit `agentMode: ""` pin on `agy`, `dontAsk` + POSIX sandbox on `claude`, `-s read-only` + desktop MCP/plugin disable on `codex`, and first-class `permission_denials[]` surfacing.
- **Structured receipts & zero-token review grounding**: Draft-07 validation (`schemas/{review,task}-receipt.json`) and deterministic cited file/line checks.
- **Managed detached Git worktrees & cross-provider maintenance**: `--worktree` isolation and `cli_pair.py <runs|worktrees|prune> --all`.

## Development & Verification

```bash
# Regenerate all 4 self-contained bundles under dist/
python3 tools/build_dist.py

# Verify zero SSOT -> dist drift
python3 tools/build_dist.py --check

# Run full unit & integration test suite (101 tests, stdlib unittest)
python3 -m unittest discover -s tests -v
```

See [`orchestrator/cli_pair/docs/GUIDE.md`](./orchestrator/cli_pair/docs/GUIDE.md) for installation and runtime usage.
