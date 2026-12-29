---
name: cli-pair
description: >-
  Multi-CLI orchestrator for Codex, Claude Code, and Antigravity CLI: route heavy
  coding, test-guarded fix loops, read-only adversarial reviews, blind peer
  collaboration, or parallel worktrees across local CLIs from one unified skill.
---

# CLI Pair

> **Upgrade note**: If this host previously installed standalone `codex-pair`, `claude-pair`, or `agy-pair`, disable or remove those standalone siblings so routing stays single-entry. All bundles share `~/.cli-pair/{runs,worktrees}/<provider>`.

## Dispatch Gate

Keep routine codebase exploration and small or ambiguous edits in the host agent. Route to a local peer CLI via `cli_pair.py <codex|claude|agy>` for:

- **Heavy coding / migrations**: multi-file implementations or mechanical refactors once target files and interfaces are locked in a **blueprint**.
- **Test-guarded fix loops**: driving a failing test suite to **green** with assertions intact.
- **Code / diff review** (`standard` or `adversarial`): independent `read-only` audit of diffs or source files → read [`references/review.md`](references/review.md) before Step 1.
- **Parallel worktree tracks & multi-wave DAGs**: isolated side tasks or dependent wave execution → read [`references/worktree.md`](references/worktree.md) before Step 1.
- **Blind peer collaboration**: equal second-model perspective for joint design, doc/rule co-review, or open-ended trade-offs → read [`references/peer.md`](references/peer.md) before Step 1.

Never invoke your own host CLI on hop 1 (`cli_pair.py` blocks self-calls via `ANTIGRAVITY_AGENT` / `CLAUDECODE` / `CODEX_THREAD_ID` / `CODEX_SHELL` with exit `2` unless `--allow-nested` is explicitly approved).

## Provider Delta (1-Hop Common Path)

| Provider | Command Prefix & Session Flag | Capabilities & Defaults | Approval Gates & Ops Recovery |
|---|---|---|---|
| **`codex`** | `cli_pair.py codex <start\|resume\|fork>` (`--thread-id` / `--session-id`; add `--skip-git-repo-check` outside Git) | `exec` default, `app-server` for live `steer`/`interrupt`; native `--ephemeral`; inherits `~/.codex/config.toml` | Approval gates: `--mode full-access`, `--trust`, `--allow-desktop`, `--allow-nested`, `--watch-terminal`. Ops/recovery: [`references/providers/codex.md`](references/providers/codex.md) |
| **`claude`** | `cli_pair.py claude <start\|resume\|fork>` (`--session-id` / `--thread-id`) | `print` default, `stream` for live `steer`/`interrupt`; native `--ephemeral`; inherits `~/.claude/settings.json` (`--max-budget-usd` optional) | Approval gates: `--mode full-access`, `--trust`, `--allow-desktop`, `--no-sandbox`, `--allow-nested`, `--watch-terminal`. Ops/recovery: [`references/providers/claude.md`](references/providers/claude.md) |
| **`agy`** | `cli_pair.py agy <start\|resume>` (`--conversation-id` / `--conversation` / `--session-id`) | `print`/`stream` (sequential); **no headless `fork` or mid-turn `steer`** (exits `2`); live `SIGINT` `interrupt` (exit `5`); emulated `--ephemeral`; inherits `~/.gemini/antigravity-cli/settings.json` | Approval gates: `--mode full-access`, `--allow-desktop`, `--no-sandbox`, `--allow-nested`, `--watch-terminal`. Ops/recovery: [`references/providers/agy.md`](references/providers/agy.md) |

Load `references/providers/<provider>.md` **only** for mid-turn control, maintenance, sandbox-blocked visual QA, or failure recovery (non-zero exit, `permission_denials`, `sandbox_degraded`, or receipt failure).

## Session Isolation

**One task per session.**

- **`start`** (**fresh session**): every new task, every independent review or **blind** peer run, and any **tight loop** that stalls or drifts after 2–3 rounds (distill verified state into a fresh **blueprint** first).
- **`resume`** (**tight loop** / cross-examination): targeted follow-ups on the same task (1–3 rounds max for fix loops; see [`references/peer.md`](references/peer.md) for peer cross-examination).
- **`fork`** (`codex` and `claude` only): branch an existing session to test an alternative approach or fork into `--worktree` without mutating the source session.

## Workflow

### 1. Lock the setup (host agent)

Inspect target code or source files directly in the host agent first and choose target `<provider>` (`codex`, `claude`, or `agy` — never self unless explicitly authorized):

- *Coding / fixes* (including `--worktree`): lock a **blueprint** naming target files, interfaces/signatures, edge cases, confirmed constraints, any remaining open assumptions (resolve direction-changing assumptions with the user before dispatching), and exact verification commands. For non-worktree `workspace-write`, run `git status --short` and confirm target files have no conflicting uncommitted user edits (confirm with the user or isolate via `--worktree` if dirty); for `--worktree` or multi-wave work, follow [`references/worktree.md`](references/worktree.md).
- *Code / diff review* or *peer*: follow the branch's loaded reference file.

**Done when** the target `<provider>`, **blueprint**, verified workspace/worktree plan, and resolved direction-changing assumptions (or the active branch's setup) are locked.

### 2. Write the prompt file

Write a self-contained prompt to the host's scratch directory (e.g., `<Artifact Directory Path>/scratch/<task>_prompt.md` on Antigravity, or `/tmp/cli-pair-prompts/<task>_prompt.md` on other hosts) using **sparse pointers** (exact file paths, line ranges, spec notes, commit SHAs) so the target CLI reads source files directly. For coding/fix tasks, separate confirmed constraints from open assumptions and instruct the worker to stop and report `blocked` (listing specific questions in `open_issues` when using `--receipt task`) on any undefined constraint that changes direction.

**Done when** the prompt file is written with the complete **blueprint** (including the `blocked` stop rule for coding/fixes), review scope, or **blind** peer framing via **sparse pointers**.

### 3. Dispatch asynchronously

Resolve `<skill_dir>/scripts/cli_pair.py` relative to this skill's installed directory ([cli_pair.py](./scripts/cli_pair.py); thin compatibility shims `scripts/{codex,claude,agy}_run.py` also delegate here). Pass `--cwd <project_or_common_dir>`.

```bash
<skill_dir>/scripts/cli_pair.py <codex|claude|agy> start --cwd /abs/project --prompt-file /abs/prompt.md
<skill_dir>/scripts/cli_pair.py <codex|claude|agy> resume --cwd /abs/project --session-id <UUID> --prompt-file /abs/followup.md
<skill_dir>/scripts/cli_pair.py <runs|worktrees|prune> --all
```

**Host Dispatch Adapter**:
- **Antigravity**: run via `run_command` with `BypassSandbox: true`, `WaitMsBeforeAsync: 500`, and `NotificationTimeoutSeconds: 600`–`900` (higher for large migrations), then end the turn with no further tool calls.
- **Claude Code / Codex / generic shell hosts**: launch asynchronously as a background task (e.g., `Bash` with `run_in_background: true`) with network and target CLI config access authorized, and wait passively.

Runtime policy (run `cli_pair.py <provider> <subcommand> --help` for full flags):
- **Inherit defaults**: leave `--model`, `--effort`, and provider profile/agent unset unless overriding.
- **Explicit approval gates**: obtain explicit user authorization before passing any approval-gated flag listed in the Provider Delta table above.
- **Visual & receipt flags**: attach local images via repeatable `--image <file>`; pass `--receipt task` (or `--output-schema <file>`) for structured coding receipts (review and peer branches set their own flags).
- **Long / hang-prone runs**: pass `--idle-timeout <sec>` on hang-prone runs; pass `--backend app-server` (`codex`) or `--backend stream` (`claude`) when mid-turn `steer` helps.

Send a one-sentence acknowledgment (same for parallel intermediate wakeups), then end the turn and wait passively for completion (if the user asks to check, steer, or stop an active run while waiting, read `references/providers/<provider>.md`).

**Done when** every triggered approval gate is approved, the background run is launched via the Host Dispatch Adapter, a one-sentence acknowledgment is sent, and the turn ends passively awaiting completion.

### 4. Verify exhaustively

Once the run finishes: on non-zero exit, `permission_denials`, `sandbox_degraded`, receipt failure, or sandbox-blocked render/visual QA, read `references/providers/<provider>.md` and inspect `stderr.log` / `events.jsonl`. Otherwise treat `report.md` and `receipt.json` as **claims, not proof** (when `--receipt` or `--output-schema` was used, confirm `receipt_valid=true`; on failure inspect `receipt_errors` and `report.md`).

- *Coding / fixes* (including `--worktree`): check `=== GIT DIFF SUMMARY ===`, inspect the full `git diff` (or every changed file outside Git) against every **blueprint** requirement, run verification commands directly with assertions intact, and confirm those checks exercise every new or changed acceptance criterion (record any uncovered gap); follow [`references/worktree.md`](references/worktree.md) for patch apply, Tier 2 merges, and pruning. If gaps remain, enter a **tight loop** via `resume` (or start fresh per Session Isolation). If the worker returned `blocked`, verify the cited gap and prepare concrete questions for the user.
- *Code / diff review* or *peer*: run the verification procedure in the branch's reference file.

**Done when** every requirement, acceptance criterion, test assertion, or factual claim is verified against actual files/tests (with any coverage gaps recorded), and either all coding checks are **green** or a verified `blocked` state with concrete questions is ready for the user.

### 5. Report outcome

Send an **outcome-only reply** covering: (1) what changed (or verified findings / dual-perspective synthesis), (2) key files, (3) independent verification results, and (4) any open decisions or coverage gaps. Keep orchestration metadata (run/prompt/worktree paths, session/thread/conversation IDs, exit codes, timings, usage/costs) internal unless debugging an error or explicitly asked.

**Done when** the **outcome-only reply** covers all four items above with internal orchestration metadata omitted.
