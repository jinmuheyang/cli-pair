---
name: agy-pair
description: >-
  Antigravity CLI (`agy`): heavy coding, test-guarded fix loops, read-only code/diff review, parallel worktrees, or blind peer design/co-review. Use when targeting Antigravity CLI.
---

# Antigravity Pair

## Dispatch Gate

Keep routine codebase exploration and small or ambiguous edits in the host agent. Route to local Antigravity CLI (`agy`) via `agy_run.py` for:

- **Heavy coding / migrations**: multi-file implementations or mechanical refactors once target files and interfaces are locked in a **blueprint**.
- **Test-guarded fix loops**: driving a failing test suite to **green** with assertions intact.
- **Code / diff review** (`standard` or `adversarial`): independent `read-only` audit of diffs or source files → read [`references/review.md`](references/review.md) before Step 1.
- **Parallel worktree tracks & multi-wave DAGs**: isolated side tasks or dependent wave execution → read [`references/worktree.md`](references/worktree.md) before Step 1.
- **Blind peer collaboration**: equal second-model perspective for joint design, doc/rule co-review, or open-ended trade-offs → read [`references/peer.md`](references/peer.md) before Step 1.

For live interrupt, conversation/worktree maintenance, sandbox-blocked visual QA, or failure recovery (non-zero exit, `permission_denials`, `sandbox_degraded`, or receipt failure), read [`references/operations.md`](references/operations.md).

## Conversation Isolation

**One task per conversation.**

- **`start`** (**fresh conversation**): every new task, every independent review or **blind** peer session, and any **tight loop** that stalls or drifts after 2–3 rounds (distill current state into a fresh **blueprint** first).
- **`resume`** (**tight loop** / cross-examination): targeted follow-ups on the same task (1–3 rounds max for fix loops; see [`references/peer.md`](references/peer.md) for peer cross-examination).

## Workflow

### 1. Lock the setup (host agent)

Inspect target code or source files directly in the host agent first:

- *Coding / fixes* (including `--worktree`): lock a **blueprint** naming target files, interfaces/signatures, edge cases, confirmed constraints, any remaining open assumptions (resolve direction-changing assumptions with the user before dispatching), and exact verification commands. For non-worktree `workspace-write`, run `git status --short` and confirm target files have no conflicting uncommitted user edits (confirm with the user or isolate via `--worktree` if dirty); for `--worktree` or multi-wave work, follow [`references/worktree.md`](references/worktree.md).
- *Code / diff review* or *peer*: follow the branch's loaded reference file.

**Done when** the **blueprint**, verified workspace/worktree plan, and resolved direction-changing assumptions (or the active branch's setup) are locked.

### 2. Write the prompt file

Write a self-contained prompt to the host's scratch directory (e.g., `<Artifact Directory Path>/scratch/<task>_prompt.md` on Antigravity, or `/tmp/agy-pair-prompts/<task>_prompt.md` on other hosts) using **sparse pointers** (exact file paths, line ranges, spec notes, commit SHAs) so Antigravity reads source files directly. For coding/fix tasks, separate confirmed constraints from open assumptions and instruct Antigravity to stop and report `blocked` (listing specific questions in `open_issues` when using `--receipt task`) on any undefined constraint that changes direction.

**Done when** the prompt file is written with the complete **blueprint** (including the `blocked` stop rule for coding/fixes), review scope, or **blind** peer framing via **sparse pointers**.

### 3. Dispatch asynchronously

Resolve `<skill_dir>/scripts/agy_run.py` relative to this skill's installed directory ([agy_run.py](./scripts/agy_run.py); on Windows run `python <skill_dir>/scripts/agy_run.py`). Pass `--cwd <project_or_common_dir>` so Antigravity CLI loads project rules and workspace context cleanly.

```bash
<skill_dir>/scripts/agy_run.py start --cwd /abs/project --prompt-file /abs/prompt.md
<skill_dir>/scripts/agy_run.py resume --cwd /abs/project --conversation-id <UUID> --prompt-file /abs/followup.md
```

**Host Dispatch Adapter**:
- **Claude Code / Codex / generic shell hosts**: launch asynchronously as a background task (e.g., `Bash` with `run_in_background: true`) with network and `~/.gemini/antigravity-cli` access authorized, and wait passively.
- **Nested Antigravity hosts**: `agy_run.py` blocks hop-1 self-invocation (`ANTIGRAVITY_AGENT`) with exit `2` unless the user explicitly approves `--allow-nested`.

Runtime policy (run `agy_run.py <subcommand> --help` for full flags):
- **Inherit defaults**: leave `--model`, `--effort`, and `--agent` unset to inherit `~/.gemini/antigravity-cli/settings.json` unless overriding.
- **Explicit approval gates**: obtain explicit user authorization before passing `--mode full-access`, `--allow-desktop` (`agy_run.py` runs **headless** by default with `--no-server --disable-slash-commands` and MCP/browser deny rules), `--no-sandbox`, `--allow-nested`, or `--watch-terminal`.
- **Visual & receipt flags**: attach local screenshots, mockups, or diagrams via repeatable `--image <file>` when visual context matters (passes absolute path pointers + `read_file(<abs>)` allow rules); pass `--receipt task` (or `--output-schema <file>`) when structured coding receipts help (review and peer branches specify their own flags).
- **Long / hang-prone runs**: `agy` supports live `status` and graceful `interrupt` (wrapper-triggered `SIGINT`), but does **not** support mid-turn `steer` or headless `fork`; pass `--idle-timeout <sec>` on hang-prone runs.

Send a one-sentence acknowledgment (same for parallel intermediate wakeups), then end the turn and wait passively for completion (if the user asks to check or stop an active run while waiting, read [`references/operations.md`](references/operations.md)).

**Done when** every triggered approval gate is approved, the background run is launched via the Host Dispatch Adapter, a one-sentence acknowledgment is sent, and the turn ends passively awaiting completion.

### 4. Verify exhaustively

Once the run finishes: on non-zero exit, `permission_denials`, `sandbox_degraded`, receipt failure, or sandbox-blocked render/visual QA, read [`references/operations.md`](references/operations.md) and inspect `stderr.log` / `events.jsonl`. Otherwise treat `report.md` and `receipt.json` as **claims, not proof** (when `--receipt` or `--output-schema` was used, confirm `receipt_valid=true`; on failure inspect `receipt_errors` and `report.md`).

- *Coding / fixes* (including `--worktree`): check `=== GIT DIFF SUMMARY ===`, inspect the full `git diff` (or every changed file outside Git) against every **blueprint** requirement, run verification commands directly with assertions intact, and confirm those checks exercise every new or changed acceptance criterion (record any uncovered gap); follow [`references/worktree.md`](references/worktree.md) for patch apply, Tier 2 merges, and pruning. If gaps remain, enter a **tight loop** via `resume` (or start fresh per Conversation Isolation). If Antigravity returned `blocked`, verify the cited gap and prepare concrete questions for the user.
- *Code / diff review* or *peer*: run the verification procedure in the branch's reference file.

**Done when** every requirement, acceptance criterion, test assertion, or factual claim is verified against actual files/tests (with any coverage gaps recorded), and either all coding checks are **green** or a verified `blocked` state with concrete questions is ready for the user.

### 5. Report outcome

Send an **outcome-only reply** covering: (1) what changed (or verified findings / dual-perspective synthesis), (2) key files, (3) independent verification results, and (4) any open decisions or coverage gaps. Keep orchestration metadata (run/prompt/worktree paths, `conversation_id`, exit codes, timings, usage) internal unless debugging an error or explicitly asked.

**Done when** the **outcome-only reply** covers all four items above with internal orchestration metadata omitted.
