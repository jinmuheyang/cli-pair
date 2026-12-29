# claude-pair

Host-agnostic skill for pairing any orchestrator agent (Antigravity, Codex CLI, or other shell-capable hosts) with local **Claude Code CLI** (`claude -p` print and bidirectional `stream-json` modes) across **Delegation** (heavy coding, test-guarded fix loops, independent/adversarial code/diff reviews, `--worktree` isolation, two-tier multi-wave DAGs) and **Blind Peer Collaboration** (unanchored joint design, doc/rule co-review, and cross-examined second opinions) with zero polling.

## Highlights

- **Cross-host neutral & unified `~/.cli-pair/` state**: Works identically from Antigravity, Codex CLI, or generic agent hosts without hardcoded host paths. Default archives and worktrees live under `~/.cli-pair/runs/claude` and `~/.cli-pair/worktrees/claude` (overridable via `--runs-root` / `--worktrees-root`, backward-compatible `CLAUDE_PAIR_RUNS_ROOT` / `CLAUDE_PAIR_WORKTREES_ROOT`, unified `CLI_PAIR_RUNS_ROOT` / `CLI_PAIR_WORKTREES_ROOT`, or `CLI_PAIR_HOME`; any pre-existing legacy `~/.claude-pair/{runs,worktrees}` directories are kept untouched). Built-in hop-1 host self-detection (`CLAUDECODE`, `ANTIGRAVITY_AGENT`, `CODEX_THREAD_ID`/`CODEX_SHELL`) plus `PAIR_CALL_STACK` / `PAIR_MAX_DEPTH` block accidental Claude-in-Claude nesting unless explicitly authorized (`--allow-nested`).
- **Dual-mode collaboration**:
  - **Delegation mode**: The host agent handles exploration, blueprints (explicitly separating confirmed constraints from open assumptions with a `blocked` stop rule), exhaustive diff/test/coverage verification, and Git merging while dispatching heavy coding, test-guarded fix loops, `read-only` code/diff audits, and parallel `--worktree` tracks to Claude Code CLI.
  - **Blind Peer mode**: Treats Claude as an equal second model for joint design, doc/rule co-review, and open-ended trade-offs — persisting the host's independent draft before reading Claude's reply, sending an unanchored freeform prompt, running at most 1 anti-inertia `resume` cross-examination when substantive divergences emerge, fact-checking both divergent and shared premises, and synthesizing consensus, divergences, and next decisions.
- **Auto CLI discovery & cloud/gateway-aware config**: Finds `claude` via `--claude-bin`, `CLAUDE_BIN`, `PATH`, `~/.local/bin/claude`, Homebrew, or Windows install paths; inherits `~/.claude/settings.json` defaults while supporting `--model`, `--effort`, `--fallback-model`, `--max-budget-usd`, `--settings`, repeatable `--mcp-config`, `--allowed-tools`/`--disallowed-tools`, and multimodal `-i/--image` attachments (base64 over `stream-json`). Preflight checks `ANTHROPIC_BASE_URL` from env or `~/.claude/settings.json` and auto-skips when `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX`, or `CLAUDE_CODE_USE_FOUNDRY` is enabled.
- **Dual execution backends (`print` & `stream`) + wrapper-managed `--worktree` + `fork`**: Defaults to single-turn `print` (`claude -p --output-format stream-json --verbose`), and supports persistent bidirectional `stream` (`--input-format stream-json --output-format stream-json`) with a local atomic control channel for live mid-turn `status`, soft-interrupt `steer` (with optional `--image`), and `interrupt` (exit code `5`, session preserved). Supports `start`, `resume`, and `fork` (`--resume <id> --fork-session`, accepting both `--session-id` and `--thread-id` aliases), wrapper-managed detached Git worktrees, and `--idle-timeout` silence hang protection.
- **Native JSON Schema receipts, gateway fallback & grounding**: Supports `--receipt review` / `--receipt task` (or custom `--output-schema`) via Claude Code's native `--json-schema` (`structured_output`) with stdlib schema validation (`receipt_valid` + `receipt_errors`), a `--no-native-json-schema` text-extraction fallback for gateways/proxies that reject `StructuredOutput`, zero-token path/line grounding pre-checks on review findings (`grounding_warnings`), and automatic `=== GIT DIFF SUMMARY ===` on write/worktree runs.
- **Headless & sandboxed by default**: Defaults to `--setting-sources user` (opt-in `--trust` to load project/local `.claude/settings.json` hooks/permissions), disables Chrome/external desktop MCPs (opt-in `--allow-desktop`) and `EnterWorktree`/`ExitWorktree`, injects POSIX OS sandbox settings for `workspace-write` and `read-only` on macOS/Linux (Windows relies on `acceptEdits`/tool permission boundaries; opt-in `--no-sandbox`), rejects spoofing of all reserved recursion-guard env vars in `--settings`, and keeps macOS Terminal popups opt-in (`--watch-terminal`).

## Requirements

- **Python 3.9+** (standard library only; zero third-party pip packages)
- **Claude Code CLI** (`claude`) installed locally and authenticated
- **Git** (required only for `--worktree` and Tier 2 multi-wave orchestration)

## Installation

Install into your host's skills directory (or symlink from a shared clone):

```bash
# Antigravity
git clone https://github.com/jinmuheyang/claude-pair.git ~/.gemini/config/skills/claude-pair

# Codex CLI
git clone https://github.com/jinmuheyang/claude-pair.git ~/.codex/skills/claude-pair

# Generic skills installer / custom host directory
npx skills add jinmuheyang/claude-pair --skill claude-pair
# or clone directly to <host_skills_dir>/claude-pair
```

Verify CLI discovery and flags with a dry run:

```bash
<skill_dir>/scripts/claude_run.py start --cwd /tmp --dry-run
```

## Bundle Structure

- [SKILL.md](./SKILL.md) — Core skill definition, dispatch gate, session isolation, host dispatch adapter, and zero-polling workflow
- [references/peer.md](./references/peer.md) — Progressive-disclosure reference for blind peer collaboration (persisted independent draft, max-1-round anti-inertia cross-examination, shared-premise fact-check, dual-perspective synthesis)
- [references/review.md](./references/review.md) — Progressive-disclosure reference for standard & adversarial `read-only` code/diff reviews, baseline alignment, PoC verification, and targeted fix-diff re-review
- [references/worktree.md](./references/worktree.md) — Progressive-disclosure reference for `--worktree` guardrails and Tier 1 / Tier 2 multi-wave DAG orchestration
- [references/operations.md](./references/operations.md) — Progressive-disclosure reference for `--backend stream` live control (`status`/`steer`/`interrupt`), maintenance (`runs`/`worktrees`/`prune`/`watch`), and gateway/sandbox/recursion recovery
- [schemas/review-receipt.json](./schemas/review-receipt.json) — Strict JSON Schema for structured code review receipts (`confidence`, `line`/`end_line`, `residual_risks`)
- [schemas/task-receipt.json](./schemas/task-receipt.json) — Strict JSON Schema for structured coding/fix task receipts (`status: completed|partial|blocked`, `open_issues`)
- [GUIDE.md](./GUIDE.md) — Practical usage guide in Chinese (host installation, scenarios, defaults, pitfalls, and terminal quick reference)
- [scripts/claude_run.py](./scripts/claude_run.py) — Thin executable CLI entrypoint (`start`, `resume`, `fork`, `watch`, `status`, `steer`, `interrupt`, `runs`, `worktrees`, `prune`)
- `scripts/pair_core/` & `scripts/providers/claude/` — Self-contained stdlib-only runtime modules
