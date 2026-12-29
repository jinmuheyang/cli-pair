# claude-pair

[![CI](https://github.com/jinmuheyang/cli-pair/actions/workflows/ci.yml/badge.svg)](https://github.com/jinmuheyang/cli-pair/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/jinmuheyang/claude-pair)](https://github.com/jinmuheyang/claude-pair/releases)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B%20stdlib--only-3776ab.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](./LICENSE)

[中文指南 (GUIDE.md)](./GUIDE.md) · [Monorepo 中文说明](https://github.com/jinmuheyang/cli-pair/blob/main/README_zh.md) · [Changelog](https://github.com/jinmuheyang/cli-pair/blob/main/CHANGELOG.md)

Pair your AI coding agent (Antigravity, Codex CLI, or any shell-capable host) with local **Claude Code CLI** — zero external dependencies, zero polling.

> **Using more than one CLI?** If you also pair with Codex CLI or Antigravity CLI, check out the unified [`cli-pair`](https://github.com/jinmuheyang/cli-pair) skill to manage all three from a single installation.

## What You Can Do

- **Heavy coding & migrations**: Let your host agent explore the codebase and lock down the blueprint, then delegate multi-file edits to Claude Code and verify the diff, tests, and acceptance criteria.
- **Test-guarded fix loops**: Hand failing tests to Claude Code and iterate via `resume` until everything passes with assertions intact.
- **Independent read-only code reviews (`standard` or `adversarial`)**: Get a fresh, sandboxed read-only audit of code or diffs with schema-validated JSON findings and automatic file/line verification.
- **Blind peer collaboration**: Get an unanchored second opinion on architecture, RFCs, or agent rules — both models write independent views first, cross-examine substantive disagreements in at most one follow-up round, and synthesize consensus vs. trade-offs.
- **Isolated parallel Git worktrees**: Run side tracks or multi-wave dependent changes in managed detached worktrees without touching your main working tree until you approve.

## Example Prompts

Once installed, just ask your host agent in natural language:

- *"Lock the plan and interfaces first, then use `claude-pair` to have Claude implement the changes and drive the tests to green."*
- *"Use `claude-pair` to run a read-only adversarial review on my current diff and verify every finding against the source."*
- *"Do a blind peer review of `docs/design.md` with Claude — think independently first, cross-examine disagreements, and give me the trade-offs."*
- *"Split tasks A and B into parallel `--worktree` Claude runs and wait for my approval before applying either patch."*

## Key Features & Safety Defaults

- **Automatic CLI & cloud/gateway-aware config**: Finds `claude` via `PATH`, `~/.local/bin/claude`, Homebrew, or Windows install paths (or `--claude-bin` / `CLAUDE_BIN`), inherits `~/.claude/settings.json`, supports `--model`, `--effort`, `--fallback-model`, `--max-budget-usd`, `--image`, and handles custom gateways plus Bedrock, Vertex, and Foundry setups cleanly.
- **Full session lifecycle**: Supports `start`, `resume`, and `fork` (`--session-id` or `--thread-id`), plus optional `--backend stream` for live mid-turn `status`, soft-interrupt `steer` (with optional `--image`), and graceful `interrupt` (exit `5`).
- **Native structured receipts, proxy fallback & net-delta patches**: Uses Claude Code's native `--json-schema` for `--receipt review`, `--receipt task`, or custom `--output-schema`, with automatic file/line review grounding, zero-pollution `<run_dir>/net-delta.patch` + `=== GIT DIFF SUMMARY ===` on write and `--worktree` runs (excludes pre-existing uncommitted edits), and `--no-native-json-schema` fallback for proxies that reject `StructuredOutput`.
- **Headless & sandboxed by default**: Loads only user settings by default (opt-in `--trust` for project hooks/settings), disables Chrome and desktop MCPs (opt-in `--allow-desktop`), enables OS sandboxing on macOS/Linux for `read-only` and `workspace-write`, surfaces tool `permission_denials` cleanly, and blocks accidental self-nesting unless `--allow-nested` is approved.
- **Clean shared state**: Archives and managed worktrees default to `~/.cli-pair/runs/claude` and `~/.cli-pair/worktrees/claude` (overridable via `--runs-root` / `--worktrees-root`, `CLAUDE_PAIR_*`, `CLI_PAIR_*`, or `CLI_PAIR_HOME`). Existing legacy `~/.claude-pair/*` directories are never moved or deleted.

## Requirements

- **Python 3.9+** (standard library only; no `pip install` required)
- **Claude Code CLI** (`claude`) installed locally and authenticated
- **Git** (optional; required only for `--worktree` workflows)

## Installation

**Ask your agent (fastest):**

> Read `https://raw.githubusercontent.com/jinmuheyang/claude-pair/main/INSTALL_FOR_AGENTS.md` (or local [`INSTALL_FOR_AGENTS.md`](./INSTALL_FOR_AGENTS.md)) and follow its steps to install and verify `claude-pair`.

**Or install directly:**

```bash
# Generic skills installer
npx skills add jinmuheyang/claude-pair --skill claude-pair

# Manual git clone into your host agent's skills directory
git clone https://github.com/jinmuheyang/claude-pair.git ~/.gemini/config/skills/claude-pair  # Antigravity
git clone https://github.com/jinmuheyang/claude-pair.git ~/.codex/skills/claude-pair          # Codex CLI
```

Verify CLI discovery, config health, and flags read-only (no live execution, no files created):

```bash
python3 <skill_dir>/scripts/claude_run.py doctor
python3 <skill_dir>/scripts/claude_run.py start --cwd /tmp --dry-run
```

## Manual CLI Quick Reference

Your agent normally invokes these automatically, or you can inspect and manage runs yourself:

```bash
# Read-only health check (add --network for HTTPS preflight, --json for machine output)
python3 <skill_dir>/scripts/claude_run.py doctor

# Watch the latest active run live (0 tokens; Ctrl+C leaves the run alive)
python3 <skill_dir>/scripts/claude_run.py watch

# Check current status, active runs (with token/cost info), or managed worktrees
python3 <skill_dir>/scripts/claude_run.py status
python3 <skill_dir>/scripts/claude_run.py runs --active
python3 <skill_dir>/scripts/claude_run.py worktrees --existing-only

# Steer or gracefully interrupt a running --backend stream task
python3 <skill_dir>/scripts/claude_run.py steer --message "Keep the public API signature unchanged"
python3 <skill_dir>/scripts/claude_run.py interrupt

# Preview pruning run archives older than 14 days (keeping the newest 20)
python3 <skill_dir>/scripts/claude_run.py prune --days 14 --keep 20 --dry-run
```

See [GUIDE.md](./GUIDE.md) for the full usage guide (in Chinese), including detailed scenarios, defaults, troubleshooting, and exit codes.

## Bundle Structure

- [SKILL.md](./SKILL.md) — Core skill definition and workflow
- [INSTALL_FOR_AGENTS.md](./INSTALL_FOR_AGENTS.md) — Agent-driven installation and verification steps
- [GUIDE.md](./GUIDE.md) — Detailed practical usage guide (Chinese)
- [references/](./references/) — Protocol guides (`review.md`, `peer.md`, `worktree.md`, `operations.md`)
- [schemas/](./schemas/) — JSON Schemas for structured `review` and `task` receipts
- [scripts/claude_run.py](./scripts/claude_run.py) — Executable CLI entrypoint (`start`, `resume`, `fork`, `watch`, `status`, `steer`, `interrupt`, `runs`, `worktrees`, `prune`, `doctor`)
- `scripts/pair_core/` & `scripts/providers/claude/` — Self-contained Python stdlib runtime

Built from the [`jinmuheyang/cli-pair`](https://github.com/jinmuheyang/cli-pair) monorepo (where the full test suite and build tooling live).

## License

Licensed under the [Apache License, Version 2.0](./LICENSE). See [NOTICE](./NOTICE) for attribution details.
