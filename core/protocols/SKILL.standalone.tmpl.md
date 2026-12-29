---
name: {{SKILL_NAME}}
description: >-
  {{DESCRIPTION}}
---

# {{TITLE}}

## Dispatch Gate

Keep routine codebase exploration and small or ambiguous edits in the host agent. Route to local {{CLI_LABEL}} via `{{ENTRYPOINT}}` for:

- **Heavy coding / migrations**: multi-file implementations or mechanical refactors once target files and interfaces are locked in a **blueprint**.
- **Test-guarded fix loops**: driving a failing test suite to **green** with assertions intact.
- **Code / diff review** (`standard` or `adversarial`): independent `read-only` audit of diffs or source files → read [`references/review.md`](references/review.md) before Step 1.
- **Parallel worktree tracks & multi-wave DAGs**: isolated side tasks or dependent wave execution → read [`references/worktree.md`](references/worktree.md) before Step 1.
- **Blind peer collaboration**: equal second-model perspective for joint design, doc/rule co-review, or open-ended trade-offs → read [`references/peer.md`](references/peer.md) before Step 1.

{{OPERATIONS_POINTER}}

## {{SESSION_SECTION_TITLE}}

**One task per {{SESSION_NOUN}}.**

- **`start`** (**fresh {{SESSION_NOUN}}**): every new task, every independent review or **blind** peer run, and any **tight loop** that stalls or drifts after 2–3 rounds (distill verified state into a fresh **blueprint** first).
- **`resume`** (**tight loop** / cross-examination): targeted follow-ups on the same task (1–3 rounds max for fix loops; see [`references/peer.md`](references/peer.md) for peer cross-examination).
{{#IF_FORK}}
- **`fork`**: branch an existing {{SESSION_NOUN}} to test an alternative approach or fork into `--worktree` while keeping the source {{SESSION_NOUN}} untouched.
{{/IF_FORK}}

## Workflow

### 1. Lock the setup (host agent)

Inspect target code or source files directly in the host agent first:

- *Coding / fixes*: lock a **blueprint** naming target files, interfaces/signatures, edge cases, confirmed constraints, open assumptions (resolve direction-changing assumptions with the user before dispatching), and exact verification commands. For non-worktree `workspace-write`, run `git status --short` and confirm target files have no conflicting uncommitted user edits (confirm with the user or isolate via `--worktree` if dirty); for `--worktree` / multi-wave tracks, follow [`references/worktree.md`](references/worktree.md).
- *Code / diff review* or *peer*: follow the branch's loaded reference file.

**Done when** the **blueprint**, verified workspace/worktree plan, and resolved direction-changing assumptions (or the active branch's setup) are locked.

### 2. Write the prompt file

Write a self-contained prompt to your host scratch directory (or `/tmp/{{PROMPT_TMP_PREFIX}}-prompts/<task>_prompt.md`) using **sparse pointers** (exact file paths, line ranges, spec notes, commit SHAs) so {{DISPLAY_NAME}} reads source files directly. For coding/fix tasks, separate confirmed constraints from open assumptions and instruct {{DISPLAY_NAME}} to stop and report `blocked` (listing specific questions in `open_issues` when using `--receipt task`) on any undefined constraint that changes direction.

**Done when** the prompt file is written with the complete **blueprint** (including the `blocked` stop rule for coding/fixes), review scope, or **blind** peer framing via **sparse pointers**.

### 3. Dispatch asynchronously

Resolve `<skill_dir>/scripts/{{ENTRYPOINT}}` relative to this skill's installed directory ([{{ENTRYPOINT}}](./scripts/{{ENTRYPOINT}}); on Windows run `python <skill_dir>/scripts/{{ENTRYPOINT}}`). {{CWD_INSTRUCTION}}

```bash
<skill_dir>/scripts/{{ENTRYPOINT}} start --cwd /abs/project --prompt-file /abs/prompt.md
<skill_dir>/scripts/{{ENTRYPOINT}} {{FOLLOWUP_ACTION}} --cwd /abs/project {{SESSION_FLAG}} <UUID> --prompt-file /abs/followup.md
```

**Host Dispatch Adapter**:
- {{HOST_ADAPTER_PRIMARY}}
- {{HOST_ADAPTER_ALT}}

Runtime policy (run `{{ENTRYPOINT}} <subcommand> --help` for full flags):
- **Inherit defaults**: {{RUNTIME_DEFAULTS_BULLET}}
- **Explicit approval gates**: {{APPROVAL_GATES_BULLET}}
- **Visual & receipt flags**: {{VISUAL_RECEIPT_BULLET}}
- **Execution & control**: {{LONG_RUN_BULLET}}

Send a one-sentence acknowledgment (same for parallel intermediate wakeups), then **end the turn with zero further tool calls** to await completion (if the user asks to check{{STEER_WAIT_HINT}} or stop an active run, read [`references/operations.md`](references/operations.md)).

**Done when** triggered approval gates are approved, the background run is launched via the Host Dispatch Adapter, a one-sentence acknowledgment is sent, and the turn ends with zero further tool calls.

### 4. Verify exhaustively

Once the run finishes: on {{STEP4_FAILURE_TRIGGER}}, read [`references/operations.md`](references/operations.md) for triage and recovery. Treat `report.md` and `receipt.json` as **claims, not proof**; when `--receipt` or `--output-schema` was used, confirm `receipt_valid=true` (on `receipt_valid=false`, inspect `receipt_errors` and `report.md`).

- *Coding / fixes*: check `=== GIT DIFF SUMMARY ===` (and `<run_dir>/net-delta.patch` when isolating this run's net changes on a dirty workspace), inspect the full `git diff` (or every changed file outside Git) against every **blueprint** requirement, run verification commands directly with assertions intact, and confirm those checks exercise every new or changed acceptance criterion (record any uncovered gap); apply, merge, and prune `--worktree` tracks via [`references/worktree.md`](references/worktree.md). If gaps remain, enter a **tight loop** via `resume` (or start fresh per {{SESSION_SECTION_TITLE}}). If {{DISPLAY_NAME}} returned `blocked`, verify the cited gap and prepare concrete questions for the user.
- *Code / diff review* or *peer*: run the verification procedure in the branch's reference file.

**Done when** any non-zero exit, soft-denial, or receipt error is triaged, and either coding/fix checks are **green** (with every **blueprint** requirement verified and any coverage gap recorded), a verified `blocked` state with concrete questions is ready, or the active `review`/`peer` verification checklist is complete.

### 5. Report outcome

Send an **outcome-only reply** covering: (1) what changed (or verified findings / dual-perspective synthesis), (2) key files, (3) independent verification results, and (4) any open decisions or coverage gaps. Keep orchestration metadata (run/prompt/worktree paths, `{{SESSION_ID_KEY}}`, exit codes, timings, usage{{COST_NOTE}}) internal unless debugging an error or explicitly asked.

**Done when** the **outcome-only reply** covers all four items (using the active branch's Step 5 layout when applicable) with internal orchestration metadata omitted unless debugging or requested.
