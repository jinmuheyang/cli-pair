---
name: cli-pair
description: >-
  Delegate to local Codex, Claude Code, or Antigravity CLI (agy). Use for heavy
  coding, test-guarded fix loops, read-only code/diff reviews (standard or
  adversarial), blind peer collaboration, or parallel worktrees.
---

# CLI Pair

## Dispatch Gate

Keep routine codebase exploration and small or ambiguous edits in the host agent. Route to a local peer CLI via `cli_pair.py <codex|claude|agy>` for:

- **Heavy coding / migrations**: multi-file implementations or mechanical refactors once target files and interfaces are locked in a **blueprint**.
- **Test-guarded fix loops**: driving a failing test suite to **green** with assertions intact.
- **Code / diff review** (`standard` or `adversarial`): independent `read-only` audit of diffs or source files → read [`references/review.md`](references/review.md) before Step 1.
- **Parallel worktree tracks & multi-wave DAGs**: isolated side tasks or dependent wave execution → read [`references/worktree.md`](references/worktree.md) before Step 1.
- **Blind peer collaboration**: equal second-model perspective for joint design, doc/rule co-review, or open-ended trade-offs → read [`references/peer.md`](references/peer.md) before Step 1.
- **Parallel multi-provider fan-out (`fanout`)**: one-command `read-only` dispatch across 2–3 peer CLIs simultaneously for multi-model blind comparison or `--receipt review` overlap aggregation → read [`references/fanout.md`](references/fanout.md) before Step 1.

Always route hop 1 to a **peer** CLI different from the host (`cli_pair.py` enforces this via `ANTIGRAVITY_AGENT` / `CLAUDECODE` / `CODEX_THREAD_ID` / `CODEX_SHELL` and exits `2` on self-calls unless `--allow-nested` is explicitly approved).

## Provider Delta

All providers accept `--session-id <UUID>` on `resume` (and `fork` where supported), run **headless** by default, and require explicit user approval for `--mode full-access`, `--allow-desktop`, `--allow-nested`, and `--watch-terminal` (plus `--trust` on `codex`/`claude` and `--no-sandbox` on `claude`/`agy`).

| Provider | Actions & Provider Flags | Backend, Live Control & Ephemeral | Ops Reference |
|---|---|---|---|
| **`codex`** | `start\|resume\|fork` (add `--skip-git-repo-check` outside Git); inherits `~/.codex/config.toml` | `exec` default; pass `--backend app-server` at launch for mid-turn `steer`/`interrupt`; native `--ephemeral` | [`providers/codex.md`](references/providers/codex.md) |
| **`claude`** | `start\|resume\|fork` (`--max-budget-usd` optional); inherits `~/.claude/settings.json` | `print` default; pass `--backend stream` at launch for mid-turn `steer`/`interrupt`; native `--ephemeral` | [`providers/claude.md`](references/providers/claude.md) |
| **`agy`** | `start\|resume` (no headless `fork` or `steer`; both exit `2`); inherits `~/.gemini/antigravity-cli/settings.json` | `print`/`stream` sequential; live `status` and graceful `SIGINT` `interrupt` (exit `5`) work by default; emulated `--ephemeral` | [`providers/agy.md`](references/providers/agy.md) |

For standalone maintenance (`cli_pair.py <runs|worktrees|prune> --all`), live run control, sandbox-blocked visual QA, or failure recovery, skip Steps 1–5 and read `references/providers/<provider>.md`.

## Session Isolation

**One task per session.**

- **`start`** (**fresh session**): every new task, every independent review or **blind** peer run, and any **tight loop** that stalls or drifts after 2–3 rounds (distill verified state into a fresh **blueprint** first).
- **`resume`** (**tight loop** / cross-examination): targeted follow-ups on the same task (1–3 rounds max for fix loops; see [`references/peer.md`](references/peer.md) for peer cross-examination).
- **`fork`** (`codex` and `claude` only): branch an existing session to test an alternative approach or fork into `--worktree` without mutating the source session.

## Workflow

### 1. Lock the setup (host agent)

Inspect target code or source files directly in the host agent first and select target `<provider>` (`codex`, `claude`, or `agy`):

- *Coding / fixes*: lock a **blueprint** naming target files, interfaces/signatures, edge cases, confirmed constraints, open assumptions (resolve direction-changing assumptions with the user before dispatching), and exact verification commands. For non-worktree `workspace-write`, run `git status --short` and confirm target files have no conflicting uncommitted user edits (confirm with the user or isolate via `--worktree` if dirty); for `--worktree` / multi-wave tracks, follow [`references/worktree.md`](references/worktree.md).
- *Code / diff review* or *peer*: follow the branch's loaded reference file.

**Done when** the target `<provider>`, **blueprint**, verified workspace/worktree plan, and resolved direction-changing assumptions (or the active branch's setup) are locked.

### 2. Write the prompt file

Write a self-contained prompt to your host scratch directory (or `/tmp/cli-pair-prompts/<task>_prompt.md`) using **sparse pointers** (exact file paths, line ranges, spec notes, commit SHAs) so the target CLI reads source files directly. For coding/fix tasks, separate confirmed constraints from open assumptions and instruct the worker to stop and report `blocked` (listing specific questions in `open_issues` when using `--receipt task`) on any undefined constraint that changes direction.

**Done when** the prompt file is written with the complete **blueprint** (including the `blocked` stop rule for coding/fixes), review scope, or **blind** peer framing via **sparse pointers**.

### 3. Dispatch asynchronously

Resolve `<skill_dir>/scripts/cli_pair.py` relative to this skill's installed directory ([cli_pair.py](./scripts/cli_pair.py)). Pass `--cwd <project_or_common_dir>` (plus `--skip-git-repo-check` for `codex` outside Git).

```bash
<skill_dir>/scripts/cli_pair.py <codex|claude|agy> start --cwd /abs/project --prompt-file /abs/prompt.md
<skill_dir>/scripts/cli_pair.py <codex|claude|agy> resume --cwd /abs/project --session-id <UUID> --prompt-file /abs/followup.md
<skill_dir>/scripts/cli_pair.py fanout --providers auto --cwd /abs/project --prompt-file /abs/prompt.md [--receipt review]
```

**Host Dispatch Adapter**:
- **Antigravity**: run via `run_command` with `BypassSandbox: true`, `WaitMsBeforeAsync: 500`, and `NotificationTimeoutSeconds: 600`–`900` (higher for large migrations).
- **Claude Code / Codex / generic shell hosts**: launch asynchronously as a background task (e.g., `Bash` with `run_in_background: true`) with network and target CLI config access authorized.

Runtime policy (run `cli_pair.py <provider> <subcommand> --help` for full flags):
- **Inherit defaults**: leave `--model`, `--effort`, and provider profile/agent unset unless overriding.
- **Explicit approval gates**: obtain explicit user authorization before passing any approval-gated flag listed under Provider Delta.
- **Visual & receipt flags**: attach local screenshots/diagrams via repeatable `--image <file>`; pass `--receipt task` for multi-file or worktree tasks needing structured status/`open_issues` (or `--output-schema <file>` for custom JSON; review and peer branches set their own flags).
- **Hang protection**: pass `--idle-timeout <sec>` on hang-prone runs.

Send a one-sentence acknowledgment (same for parallel intermediate wakeups), then **end the turn with zero further tool calls** to await completion (if the user asks to check, steer, or stop an active run, read `references/providers/<provider>.md`).

**Done when** triggered approval gates are approved, the background run is launched via the Host Dispatch Adapter, a one-sentence acknowledgment is sent, and the turn ends with zero further tool calls.

### 4. Verify exhaustively

Once the run finishes: on non-zero exit, `permission_denials`, `sandbox_degraded`, Claude `StructuredOutput` rejection (`error_max_structured_output_retries`), or sandbox-blocked render/visual QA, read `references/providers/<provider>.md` for triage and recovery. Treat `report.md` and `receipt.json` as **claims, not proof**; when `--receipt` or `--output-schema` was used, confirm `receipt_valid=true` (on `receipt_valid=false`, inspect `receipt_errors` and `report.md`).

- *Coding / fixes*: check `=== GIT DIFF SUMMARY ===` (and `<run_dir>/net-delta.patch` when isolating this run's net changes on a dirty workspace), inspect the full `git diff` (or every changed file outside Git) against every **blueprint** requirement, run verification commands directly with assertions intact, and confirm those checks exercise every new or changed acceptance criterion (record any uncovered gap); apply, merge, and prune `--worktree` tracks via [`references/worktree.md`](references/worktree.md). If gaps remain, enter a **tight loop** via `resume` (or start fresh per Session Isolation). If the worker returned `blocked`, verify the cited gap and prepare concrete questions for the user.
- *Code / diff review* or *peer*: run the verification procedure in the branch's reference file.

**Done when** any non-zero exit, soft-denial, or receipt error is triaged, and either coding/fix checks are **green** (with every **blueprint** requirement verified and any coverage gap recorded), a verified `blocked` state with concrete questions is ready, or the active `review`/`peer` verification checklist is complete.

### 5. Report outcome

Send an **outcome-only reply** covering: (1) what changed (or verified findings / dual-perspective synthesis), (2) key files, (3) independent verification results, and (4) any open decisions or coverage gaps. Keep orchestration metadata (run/prompt/worktree paths, session/thread/conversation IDs, exit codes, timings, usage/costs) internal unless debugging an error or explicitly asked.

**Done when** the **outcome-only reply** covers all four items (using the active branch's Step 5 layout when applicable) with internal orchestration metadata omitted unless debugging or requested.
