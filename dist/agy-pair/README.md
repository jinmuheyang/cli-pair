# agy-pair

[![CI](https://github.com/jinmuheyang/cli-pair/actions/workflows/ci.yml/badge.svg)](https://github.com/jinmuheyang/cli-pair/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/jinmuheyang/agy-pair)](https://github.com/jinmuheyang/agy-pair/releases)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B%20stdlib--only-3776ab.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](./LICENSE)

[GUIDE.md](./GUIDE.md) · [Monorepo 中文说明](https://github.com/jinmuheyang/cli-pair/blob/main/README_zh.md) · [Changelog](https://github.com/jinmuheyang/cli-pair/blob/main/CHANGELOG.md)

Pair your AI coding agent (Claude Code, Codex CLI, or any shell-capable host) with local **Antigravity CLI (`agy`)** — zero external dependencies, zero polling.

> **Using more than one CLI?** If you also pair with Codex CLI or Claude Code, check out the unified [`cli-pair`](https://github.com/jinmuheyang/cli-pair) skill to manage all three from a single installation.

## What You Can Do

- **Heavy coding & migrations**: Let your host agent explore the codebase and lock down the blueprint, then delegate multi-file edits to `agy` and verify the resulting diff and tests.
- **Test-guarded fix loops**: Hand failing tests to `agy` and iterate via `resume` until every check passes with assertions intact.
- **Independent read-only code reviews (`standard` or `adversarial`)**: Get a fresh, sandboxed read-only audit of code or diffs with schema-validated JSON findings and automatic file/line verification.
- **Blind peer collaboration**: Get an unanchored second opinion on architecture, RFCs, or agent rules — both models form independent views first, cross-examine substantive disagreements in at most one follow-up round, and synthesize consensus vs. trade-offs.
- **Isolated parallel Git worktrees**: Run side tracks or multi-wave dependent changes in managed detached worktrees without touching your main working tree until you approve.

## Example Prompts

Once installed, just ask your host agent in natural language:

- *"Use `agy-pair` to run a read-only adversarial review of my current branch diff and verify every finding against the source."*
- *"Lock the plan first, then delegate the implementation to Antigravity CLI in a `--worktree` and show me the diff before applying."*
- *"Do a blind peer review of `docs/rfc.md` with Antigravity CLI — think independently first, cross-examine disagreements, and summarize the options."*

## Key Features & Safety Defaults

- **Hardened `read-only` & sandboxed `workspace-write`**: Enforces OS terminal sandboxing, locks `read-only` runs against accidental shell or file writes, preserves your existing `permissions.deny` rules from `~/.gemini/antigravity-cli/settings.json`, and blocks headless MCP/browser access by default (opt in with `--allow-desktop`).
- **Transparent soft-denial reporting**: Headless `agy` can deny unapproved tool calls while still exiting `0`; `agy-pair` surfaces all `permission_denials` and sandbox degradations prominently so blocked runs never look silently green.
- **Structured receipts & per-run net-delta patches**: Supports `--receipt review`, `--receipt task`, or custom `--output-schema` via `agy --json-schema`, plus file/line review grounding and automatic zero-pollution `<run_dir>/net-delta.patch` + `=== GIT DIFF SUMMARY ===` on write and `--worktree` runs (excludes pre-existing uncommitted edits and writes nothing to `.git/`).
- **Managed worktrees, multimodal input & live interrupt**: Supports detached `--worktree` runs, repeatable `--image` attachments, live `status` / `watch`, graceful `SIGINT` `interrupt` (exit `5`, preserving the conversation for `resume`), and emulated `--ephemeral` cleanup (`agy conversations clean --yes`).
- **Recursion guard & shared state**: Blocks accidental self-calls from inside Antigravity unless `--allow-nested` is approved, and stores archives/worktrees under `~/.cli-pair/runs/agy` and `~/.cli-pair/worktrees/agy` (overridable via `--runs-root` / `--worktrees-root`, `AGY_PAIR_*`, `CLI_PAIR_*`, or `CLI_PAIR_HOME`).

### Known `agy` CLI Limits

- **No headless `fork`** (`/fork` is interactive TUI-only in `agy`) — `agy_run.py fork` exits immediately with code `2`.
- **No mid-turn `steer`** — `agy_run.py steer` exits immediately with code `2`; use `interrupt` followed by `resume` instead.

## Requirements

- **Python 3.9+** (standard library only; no `pip install` required)
- **Antigravity CLI (`agy`)** installed locally and authenticated (`agy login --status`)
- **Git** (optional; required only for `--worktree` workflows)

## Installation

**Ask your agent (fastest):**

> Read `https://raw.githubusercontent.com/jinmuheyang/agy-pair/main/INSTALL_FOR_AGENTS.md` (or local [`INSTALL_FOR_AGENTS.md`](./INSTALL_FOR_AGENTS.md)) and follow its steps to install and verify `agy-pair`.

**Or install directly:**

```bash
# Generic skills installer
npx skills add jinmuheyang/agy-pair --skill agy-pair

# Manual git clone into your host agent's skills directory
git clone https://github.com/jinmuheyang/agy-pair.git ~/.claude/skills/agy-pair  # Claude Code
git clone https://github.com/jinmuheyang/agy-pair.git ~/.codex/skills/agy-pair   # Codex CLI
```

Verify CLI discovery, config health, and flags read-only (no live execution, no files created):

```bash
python3 <skill_dir>/scripts/agy_run.py doctor
python3 <skill_dir>/scripts/agy_run.py start --cwd /tmp --dry-run
```

## Manual CLI Quick Reference

Your agent normally invokes these automatically, or you can inspect and manage runs yourself:

```bash
# Read-only health check (add --network for HTTPS preflight, --json for machine output)
python3 <skill_dir>/scripts/agy_run.py doctor

# Watch the latest active run live (0 tokens; Ctrl+C leaves the run alive)
python3 <skill_dir>/scripts/agy_run.py watch

# Check current status, active runs, or managed worktrees
python3 <skill_dir>/scripts/agy_run.py status
python3 <skill_dir>/scripts/agy_run.py runs --active
python3 <skill_dir>/scripts/agy_run.py worktrees --existing-only

# Gracefully interrupt a running task (conversation is preserved for resume)
python3 <skill_dir>/scripts/agy_run.py interrupt

# Preview pruning run archives older than 14 days (keeping the newest 20)
python3 <skill_dir>/scripts/agy_run.py prune --days 14 --keep 20 --dry-run
```

See [GUIDE.md](./GUIDE.md) for CLI examples, `agy` boundaries, and exit codes.

## Bundle Structure

- [SKILL.md](./SKILL.md) — Core skill definition and workflow
- [INSTALL_FOR_AGENTS.md](./INSTALL_FOR_AGENTS.md) — Agent-driven installation and verification steps
- [GUIDE.md](./GUIDE.md) — CLI quick guide and exit codes
- [references/](./references/) — Protocol guides (`review.md`, `peer.md`, `worktree.md`, `operations.md`)
- [schemas/](./schemas/) — JSON Schemas for structured `review` and `task` receipts
- [scripts/agy_run.py](./scripts/agy_run.py) — Executable CLI entrypoint (`start`, `resume`, `watch`, `status`, `interrupt`, `runs`, `worktrees`, `prune`, `doctor`)
- `scripts/pair_core/` & `scripts/providers/agy/` — Self-contained Python stdlib runtime

Built from the [`jinmuheyang/cli-pair`](https://github.com/jinmuheyang/cli-pair) monorepo (where the full test suite and build tooling live).

## License

Licensed under the [Apache License, Version 2.0](./LICENSE). See [NOTICE](./NOTICE) for attribution details.
