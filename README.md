# cli-pair

[![CI](https://github.com/jinmuheyang/cli-pair/actions/workflows/ci.yml/badge.svg)](https://github.com/jinmuheyang/cli-pair/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/jinmuheyang/cli-pair)](https://github.com/jinmuheyang/cli-pair/releases)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B%20stdlib--only-3776ab.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](./LICENSE)

**English** | [简体中文](./README_zh.md) · [Changelog](./CHANGELOG.md)

Pair your AI coding agent with **OpenAI Codex CLI**, **Claude Code CLI**, and **Antigravity CLI (`agy`)** from a single, zero-dependency skill.

Delegate multi-file implementations and test-guarded fix loops, get independent read-only adversarial code reviews, fan out one review prompt across 2–3 models in parallel, run blind second-opinion design discussions, or isolate parallel tasks in managed Git worktrees — all asynchronously with zero polling and no third-party Python packages.

![cli-pair fanout live progress and structured review comparison](./docs/assets/demo-fanout.svg)

## Choose Your Package

Install the unified `cli-pair` skill if you use more than one CLI, or pick a standalone repository if you only want a single CLI:

| Package | Best For | Where to Get It |
|---|---|---|
| **`cli-pair`** (unified) | Multi-CLI hosts (Antigravity, Claude Code, Codex CLI) — one skill to install and maintain | [`dist/cli-pair/`](./dist/cli-pair/) in this repository |
| **`codex-pair`** | Pairing with OpenAI Codex CLI only | [`jinmuheyang/codex-pair`](https://github.com/jinmuheyang/codex-pair) |
| **`claude-pair`** | Pairing with Claude Code CLI only | [`jinmuheyang/claude-pair`](https://github.com/jinmuheyang/claude-pair) |
| **`agy-pair`** | Pairing with Antigravity CLI (`agy`) only | [`jinmuheyang/agy-pair`](https://github.com/jinmuheyang/agy-pair) |

All four packages share the same runtime directory (`~/.cli-pair/`), so switching between standalone packages and unified `cli-pair` requires no data migration.

## How It Works

```mermaid
flowchart LR
    Host["Host Agent<br/>(Antigravity / Claude Code / Codex)"] --> Router["cli-pair<br/>Recursion Guard · Headless Sandbox"]

    Router --> Single["Single-CLI Delegation<br/>(--worktree or in-place)"]
    Router --> Fanout["Read-Only Fan-Out<br/>(2-3 Peer CLIs in Parallel)"]
    Router --> Peer["Blind Peer Review<br/>(Independent Views + 1 Cross-Exam)"]

    Single --> Providers["Local Peer CLIs<br/>codex · claude · agy"]
    Fanout --> Providers
    Peer --> Providers

    Providers --> Stderr["stderr: Live Progress<br/>(1-Cell Monochrome · Bounded · Redacted)"]
    Providers --> Stdout["stdout: Structured Output<br/>(JSON Receipts · Overlap Diff · net-delta.patch)"]
```

## What You Can Do

- **Heavy coding & migrations**: Let your main agent explore the codebase and lock down the blueprint, then delegate large multi-file edits to another CLI and verify the final diff and tests.
- **Test-guarded fix loops**: Send failing test suites to a peer CLI and iterate automatically via `resume` until every check passes without weakening assertions.
- **Independent read-only code reviews (`standard` or `adversarial`)**: Get a fresh, sandboxed second pair of eyes on diffs or modules with schema-validated JSON findings and automatic file/line verification.
- **Blind peer collaboration**: Discuss architecture, RFCs, or agent rules with a second model without anchoring bias — each model forms its own view first, cross-examines disagreements in at most one follow-up round, and summarizes consensus vs. open trade-offs.
- **Parallel multi-provider fan-out (`fanout`)**: Send one `read-only` prompt to 2–3 peer CLIs simultaneously (`--providers auto` excludes the current host), watch bounded multiplexed progress on `stderr`, and compare structured `--receipt review` findings across models.
- **Isolated parallel Git worktrees & per-run net-delta patches**: Run side tracks or multi-wave dependent changes in managed detached worktrees without touching your main working tree until you review and approve, or delegate in-place on an already-dirty workspace with automatic zero-pollution `<run_dir>/net-delta.patch` extraction (isolated temporary Git index/objects; zero writes to `.git/`).

## How to Use It

Once installed, just ask your host agent in plain language — you don't need to memorize CLI flags:

- *"Ask Codex to run a read-only adversarial review on my current branch diff, verify every finding, and summarize only real bugs."*
- *"Lock the interface plan first, then use `cli-pair` to have Claude implement the migration and drive the test suite to green."*
- *"Do a blind peer review of `docs/architecture.md` with Antigravity CLI — think independently first, cross-examine any disagreements, and give me the trade-offs."*
- *"Use `cli-pair fanout` to have Codex and Claude run an adversarial review on this diff in parallel, verify every finding, and highlight where both agree."*
- *"Split tasks A and B into parallel `--worktree` runs with Codex and wait for my approval before applying either patch."*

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
| Per-run `net-delta.patch` | Yes (zero `.git/` writes) | Yes (zero `.git/` writes) | Yes (zero `.git/` writes) |
| Structured receipts (`review` / `task`) | Yes | Yes | Yes |

## How `cli-pair` Compares

Different tools optimize for different workflows. Here is how `cli-pair` compares with other popular multi-CLI tools so you can pick the right fit:

| Dimension | `cli-pair` | [`openai/codex-plugin-cc`](https://github.com/openai/codex-plugin-cc) | [`keli-wen/cospan`](https://github.com/keli-wen/cospan) | [`aarondfrancis/counselors`](https://github.com/aarondfrancis/counselors) |
|---|---|---|---|---|
| **Form factor** | Pure cross-host Agent Skill + CLI (no edits to host settings/hooks; installs only the skill link/copy) | Official Claude Code plugin (`/codex:*`) | CLI + multi-host plugins + MCP + IDE sidebar | Standalone multi-CLI prompt fan-out CLI |
| **Runtime & install** | **Python 3.9+ stdlib only** (0 external packages; `uvx`, `install.sh`/`install.ps1`, or `git clone`) | Node.js 18.18+ (Claude Code `/plugin marketplace`) | Node.js (`npm install -g`) | Standalone binary (Homebrew / install script) or Node.js (`npm`) |
| **Supported CLIs & direction** | Bidirectional across **Codex, Claude Code, Antigravity (`agy`)** + standalone single-CLI repos | **Claude Code → Codex** | Multi-harness (Claude, Codex, Antigravity, DeepSeek, Grok, etc.) | Fan-out to local CLIs (Claude, Codex, Gemini, Amp, custom) |
| **Signature workflows** | Coding, fix loops, schema-validated & line-grounded reviews, blind peer, read-only `fanout`, managed `--worktree`, zero-pollution `net-delta.patch` | Native `/codex:review`, `/codex:adversarial-review`, `/codex:rescue`, session transfer | Async orchestration, programmable `.mjs` `cospan-flow` pipelines, shared worktree sidebar | Fast parallel opinion/review fan-out into a unified output folder |
| **Best fit when…** | You want one zero-dependency skill that works identically across Antigravity, Claude Code, and Codex with strict sandboxing and clean diff/patch artifacts | You live exclusively in Claude Code and want OpenAI's official `/codex:*` slash commands | You want programmable pipelines, MCP/sidebar UI, or broader model harnesses | You primarily want lightweight parallel second opinions across many local CLIs |

## Requirements

- **Python 3.9+** (standard library only; no `pip install` required)
- **At least one supported CLI** installed locally and signed in (`codex`, `claude`, or `agy`)
- **Git** (optional; required only for `--worktree` and `net-delta.patch`)

## Installation

### 1. Ask your agent (fastest)

Paste this into Antigravity, Claude Code, or Codex CLI:

> Read `https://raw.githubusercontent.com/jinmuheyang/cli-pair/main/INSTALL_FOR_AGENTS.md` and follow its steps to install and verify `cli-pair` for my local agent host(s).

(If you already cloned this repo, point your agent at [`INSTALL_FOR_AGENTS.md`](./INSTALL_FOR_AGENTS.md).)

### 2. One-click CLI install + `doctor`

Use `uvx` (zero clone, installs the skill and runs read-only `doctor` automatically):

```bash
uvx --from git+https://github.com/jinmuheyang/cli-pair.git cli-pair install
```

Or run the standalone installer script (Python 3.9+ stdlib-only, verifies GitHub Release SHA-256 checksums):

```bash
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/jinmuheyang/cli-pair/main/install.sh | bash
```

```powershell
# Windows (PowerShell)
irm https://raw.githubusercontent.com/jinmuheyang/cli-pair/main/install.ps1 -OutFile $env:TEMP\cli-pair-install.ps1
& $env:TEMP\cli-pair-install.ps1
```

Pass `--hosts antigravity,claude,codex` to choose exact targets, `--dry-run` to preview, or `--uninstall` to remove skill links/bundle (runtime logs and worktrees under `~/.cli-pair/{runs,worktrees}` are never touched).

<details>
<summary>3. Manual install (git clone + symlink)</summary>

Clone this repository, then symlink or copy `dist/cli-pair` into each host agent's skills directory (or run `python3 install.py` from inside the clone):

```bash
git clone https://github.com/jinmuheyang/cli-pair.git ~/cli-pair

# Link (or copy) dist/cli-pair into each host you use:
ln -s ~/cli-pair/dist/cli-pair ~/.gemini/config/skills/cli-pair   # Antigravity
ln -s ~/cli-pair/dist/cli-pair ~/.claude/skills/cli-pair          # Claude Code
ln -s ~/cli-pair/dist/cli-pair ~/.codex/skills/cli-pair           # Codex CLI
```

</details>

> **Upgrading from standalone `codex-pair`, `claude-pair`, or `agy-pair`?** Remove or disable the standalone skill folders in the same `skills/` directory so your host agent only triggers `cli-pair`.

### Verify Installation

```bash
# Read-only health check for Python, git, Codex/Claude/Antigravity CLIs, configs, and state roots
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py doctor
# Optional: include read-only HTTPS reachability checks or JSON output
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py doctor --network --json

# Check capability matrix or dry-run any installed provider (no network call, no files created)
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py providers
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py codex start --cwd /tmp --dry-run
```

## Safety & Defaults

- **Sandboxed & headless by default**: Background runs isolate desktop/browser tools so they never hijack your cursor or active browser window (opt in explicitly with `--allow-desktop`).
- **Explicit approval for high-impact flags**: Flags like `--mode full-access`, `--trust`, `--no-sandbox`, `--allow-desktop`, `--allow-nested`, and `--watch-terminal` require explicit user confirmation.
- **No accidental self-loops**: Built-in host detection and call-stack depth guards prevent a CLI from calling itself recursively.
- **Secret-safe & clean terminal output**: Live `stderr` progress and `watch` outputs strip terminal control sequences, redact secrets (URL credentials, bearer tokens, API keys, structured tool-input secrets), and degrade gracefully to ASCII on legacy consoles while keeping `stdout` strictly structured.
- **Clean shared state**: Logs and managed worktrees live under `~/.cli-pair/{runs,worktrees}/<provider>` (overridable via `--runs-root`, `--worktrees-root`, `CLI_PAIR_*`, or `CLI_PAIR_HOME`). Existing legacy folders (`~/.gemini/codex-pair-*`, `~/.claude-pair/*`) are left untouched.

## Manual CLI Quick Reference

Your agent normally runs these for you, or you can inspect and clean up runs directly in a terminal:

```bash
# Run read-only diagnostics across all installed CLIs (add --network to test HTTPS reachability)
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py doctor

# Fan out a read-only prompt or structured review across 2-3 peer CLIs in parallel
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py fanout --providers auto --cwd /abs/project --receipt review --prompt-file /abs/prompt.md

# Watch a running task live (0 tokens, Ctrl+C leaves the run alive)
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py codex watch   # or claude / agy

# Inspect active runs, managed worktrees, and prune old logs across all CLIs
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py runs --all
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py worktrees --all --existing-only
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py prune --all --days 14 --keep 20 --dry-run
```

For full configuration, environment overrides, exit codes, and detailed usage guides:
- Unified guide: [`dist/cli-pair/GUIDE.md`](./dist/cli-pair/GUIDE.md)
- Provider guides: [Codex](./dist/codex-pair/GUIDE.md) · [Claude Code](./dist/claude-pair/GUIDE.md) · [Antigravity CLI](./dist/agy-pair/GUIDE.md)
- Release history: [`CHANGELOG.md`](./CHANGELOG.md)

---

## Development & Contributing

This repository is the Single Source of Truth (SSOT) for all four generated skill bundles under `dist/`. Edit only `core/`, `providers/`, `orchestrator/cli_pair/`, `cli_pair_pkg/`, `install.py`, `tools/`, and `tests/` — never edit files inside `dist/` by hand.

```mermaid
flowchart LR
    subgraph SSOT["SSOT Sources"]
        Core["core/<br/>pair_core · protocols · schemas"]
        Prov["providers/<br/>codex · claude · agy"]
        Orch["orchestrator/cli_pair/<br/>cli_pair.py · fanout.py"]
    end

    Build["tools/build_dist.py<br/>(deterministic · 0 drift)"]

    SSOT --> Build
    Build --> D1["dist/cli-pair/<br/>(unified bundle)"]
    Build --> D2["dist/codex-pair/<br/>→ jinmuheyang/codex-pair"]
    Build --> D3["dist/claude-pair/<br/>→ jinmuheyang/claude-pair"]
    Build --> D4["dist/agy-pair/<br/>→ jinmuheyang/agy-pair"]
```

```bash
# 1. Rebuild all 4 self-contained bundles under dist/
python3 tools/build_dist.py

# 2. Verify zero drift between SSOT sources and dist/
python3 tools/build_dist.py --check

# 3. Run the stdlib test suite (Python 3.9+ compatible)
python3 -m unittest discover -s tests -v

# 4. Lint (optional)
ruff check --select E,F,W,B --ignore E402,E501 core providers orchestrator tools tests cli_pair_pkg install.py
```

To preview mirroring a built bundle to a local standalone repository (dry-run by default; add `--apply` only when ready):

```bash
python3 tools/sync_public_repos.py --bundle codex-pair --dest /path/to/codex-pair
```

## License

Licensed under the [Apache License, Version 2.0](./LICENSE). See [NOTICE](./NOTICE) for attribution details.
