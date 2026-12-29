# cli-pair

[![CI](https://github.com/jinmuheyang/cli-pair/actions/workflows/ci.yml/badge.svg)](https://github.com/jinmuheyang/cli-pair/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/jinmuheyang/cli-pair)](https://github.com/jinmuheyang/cli-pair/releases)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B%20stdlib--only-3776ab.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](./LICENSE)

[简体中文说明](https://github.com/jinmuheyang/cli-pair/blob/main/README_zh.md) · [Changelog](https://github.com/jinmuheyang/cli-pair/blob/main/CHANGELOG.md)

One skill for pairing your AI coding agent with **OpenAI Codex CLI**, **Claude Code CLI**, and **Antigravity CLI (`agy`)** — Python 3.9+ stdlib-only, zero external dependencies.

> Only need a single CLI? Standalone single-provider repositories are also available at [`codex-pair`](https://github.com/jinmuheyang/codex-pair), [`claude-pair`](https://github.com/jinmuheyang/claude-pair), and [`agy-pair`](https://github.com/jinmuheyang/agy-pair). Source and tests live in [`jinmuheyang/cli-pair`](https://github.com/jinmuheyang/cli-pair).

## What You Can Do

- **Heavy coding & migrations**: Lock the plan and interfaces in your main agent, delegate multi-file edits to a peer CLI, and verify the resulting diff and tests.
- **Test-guarded fix loops**: Drive failing test suites to green across iterative `resume` rounds without weakening assertions.
- **Independent read-only code reviews (`standard` or `adversarial`)**: Audit diffs or modules in a sandboxed read-only session with schema-validated JSON findings and file/line verification.
- **Blind peer collaboration**: Get an unanchored second opinion on architecture, RFCs, or agent rules — each model writes its independent view first, cross-examines substantive disagreements in at most one round, and synthesizes consensus vs. open decisions.
- **Parallel multi-provider fan-out (`fanout`)**: Dispatch a single `read-only` prompt to 2–3 peer CLIs at once (`--providers auto` excludes the current host), stream bounded multiplexed progress to `stderr`, and get deterministic `--receipt review` location-overlap comparison across models.
- **Isolated parallel Git worktrees & per-run net-delta patches**: Run parallel tasks or multi-wave dependent changes in managed detached worktrees, or collaborate in-place on an already-dirty workspace with automatic zero-pollution `<run_dir>/net-delta.patch` extraction (excludes pre-existing uncommitted edits and writes nothing to `.git/`).

## Example Prompts

You don't need to run scripts manually — just ask your host agent in natural language:

- *"Ask Codex to run a read-only adversarial review on my current diff and verify every finding against the source."*
- *"Lock the blueprint first, then use `cli-pair` to have Claude fix the failing tests without relaxing any assertions."*
- *"Run a blind peer review of `docs/rfc.md` with Antigravity CLI, cross-examine disagreements, and summarize the options."*
- *"Fan out a read-only adversarial review of this diff to Codex and Claude in parallel, verify every overlap and unique finding, and summarize real bugs."*
- *"Run tasks A and B in parallel `--worktree` sessions with Codex and show me both diffs before applying."*

## Supported CLIs & Capabilities

| Feature | Codex (`codex`) | Claude Code (`claude`) | Antigravity (`agy`) |
|---|---|---|---|
| `start` & `resume` | Yes (`--thread-id`) | Yes (`--session-id`) | Yes (`--conversation-id`) |
| Session `fork` | Yes | Yes | No (TUI-only in `agy`) |
| Live `status` & `interrupt` | Yes (`--backend app-server`) | Yes (`--backend stream`) | Yes (graceful `SIGINT`) |
| Mid-turn `steer` | Yes (`--backend app-server`) | Yes (`--backend stream`) | No (use `interrupt` + `resume`) |
| `--ephemeral` runs | Native | Native | Emulated (`conversations clean`) |
| Multimodal `--image` | Yes | Yes | Yes |
| Managed `--worktree` | Yes | Yes | Yes |
| Structured receipts (`review` / `task`) | Yes | Yes | Yes |

## Requirements

- **Python 3.9+** (standard library only; zero `pip` dependencies)
- **At least one local CLI** installed and signed in (`codex`, `claude`, or `agy`)
- **Git** (required only for `--worktree` workflows)

## Installation

### 1. Ask your agent (fastest)

Paste this into Antigravity, Claude Code, or Codex CLI:

> Read `https://raw.githubusercontent.com/jinmuheyang/cli-pair/main/INSTALL_FOR_AGENTS.md` (or local [`INSTALL_FOR_AGENTS.md`](./INSTALL_FOR_AGENTS.md)) and follow its steps to install and verify `cli-pair` for my local agent host(s).

### 2. One-click CLI install + `doctor`

```bash
# Preferred (zero clone via uvx)
uvx --from git+https://github.com/jinmuheyang/cli-pair.git cli-pair install

# macOS / Linux (downloads and SHA-256 verifies release bundle)
curl -fsSL https://raw.githubusercontent.com/jinmuheyang/cli-pair/main/install.sh | bash
```

```powershell
# Windows (PowerShell)
irm https://raw.githubusercontent.com/jinmuheyang/cli-pair/main/install.ps1 -OutFile $env:TEMP\cli-pair-install.ps1
& $env:TEMP\cli-pair-install.ps1
```

<details>
<summary>3. Manual install (copy or symlink this bundle)</summary>

Copy or symlink this `cli-pair/` directory into each host agent's skills folder:

```bash
# Antigravity
ln -s /path/to/cli-pair ~/.gemini/config/skills/cli-pair

# Claude Code
ln -s /path/to/cli-pair ~/.claude/skills/cli-pair

# Codex CLI
ln -s /path/to/cli-pair ~/.codex/skills/cli-pair
```

</details>

> **Upgrading from standalone `codex-pair`, `claude-pair`, or `agy-pair`?** Remove or disable the standalone sibling directories in the same `skills/` folder so your agent only routes through `cli-pair`.

Verify the installation read-only without running any live tasks:

```bash
python3 scripts/cli_pair.py doctor
python3 scripts/cli_pair.py providers
python3 scripts/cli_pair.py codex start --cwd /tmp --dry-run
```

## Safety & Shared State

- **Headless & sandboxed by default**: Desktop/browser automation tools stay off unless you explicitly approve `--allow-desktop`; elevated flags (`--mode full-access`, `--trust`, `--no-sandbox`, `--allow-nested`, `--watch-terminal`) require explicit approval.
- **Recursion & self-call guard**: Blocks accidental self-invocation (e.g., Claude calling Claude) unless `--allow-nested` is explicitly approved.
- **Unified state directory**: Run logs and managed worktrees live under `~/.cli-pair/{runs,worktrees}/<provider>` (overridable via `--runs-root`, `--worktrees-root`, provider/unified env vars, or `CLI_PAIR_HOME`). Existing legacy directories are never moved or deleted.

## Manual CLI Quick Reference

```bash
# Run read-only environment & config diagnostics (add --provider <name>, --network, or --json)
python3 scripts/cli_pair.py doctor

# Fan out a read-only review across 2-3 peer CLIs in parallel (auto excludes current host)
python3 scripts/cli_pair.py fanout --providers auto --cwd /abs/project --receipt review --prompt-file /abs/prompt.md

# Run or resume a task directly
python3 scripts/cli_pair.py codex start --cwd /abs/project --mode read-only --receipt review --prompt-file /abs/prompt.md
python3 scripts/cli_pair.py claude start --cwd /abs/project --worktree --receipt task --prompt-file /abs/prompt.md
python3 scripts/cli_pair.py agy start --cwd /abs/project --mode read-only --ephemeral --prompt-file /abs/prompt.md

# Watch live progress or inspect/clean up across all providers
python3 scripts/cli_pair.py codex watch   # or claude / agy
python3 scripts/cli_pair.py runs --all
python3 scripts/cli_pair.py worktrees --all --existing-only
python3 scripts/cli_pair.py prune --all --days 14 --keep 20 --dry-run
```

For backward compatibility with single-provider scripts, `scripts/codex_run.py`, `scripts/claude_run.py`, and `scripts/agy_run.py` forward transparently to `cli_pair.py <provider> ...`.

## Bundle Structure

- [SKILL.md](./SKILL.md) — Unified multi-CLI skill definition and workflow
- [INSTALL_FOR_AGENTS.md](./INSTALL_FOR_AGENTS.md) — Step-by-step agent-driven installation and verification guide
- [GUIDE.md](./GUIDE.md) — Setup details, state root precedence, recursion guard, and exit codes
- [references/](./references/) — Protocol guides (`review.md`, `peer.md`, `worktree.md`, `fanout.md`) and per-provider operations (`providers/{codex,claude,agy}.md`)
- [schemas/](./schemas/) — JSON Schemas for `review` and `task` receipts
- [scripts/cli_pair.py](./scripts/cli_pair.py) — Unified CLI runner (`fanout`, `doctor`, `providers`, `<codex|claude|agy>`, `<runs|worktrees|prune> --all`, plus compatibility wrappers `codex_run.py`, `claude_run.py`, `agy_run.py`)

## License

Licensed under the [Apache License, Version 2.0](./LICENSE). See [NOTICE](./NOTICE) for attribution details.
