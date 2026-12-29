# Parallel Multi-Provider Fan-Out (`fanout`)

Branch delta for dispatching one `read-only` prompt to **2–3 peer CLIs in parallel** (`cli_pair.py fanout`) for multi-model blind peer comparison or structured `--receipt review` audits.

> **Read-only lock**: `fanout` v1 supports `--mode read-only` only (passing any other mode exits `2`). For parallel code edits across tracks, use [`worktree.md`](worktree.md).

## 1. Setup & Prompt Delta

1. **Choose providers (`--providers`)**:
   - Default `--providers auto`: always excludes the detected host (and `PAIR_CALL_STACK` entries) and selects all remaining installed local peer CLIs in canonical order (`codex`, `claude`, `agy`). Fails fast with exit `2` if fewer than 2 peers are available.
   - Explicit `--providers codex,claude` (or `codex,claude,agy`): requires 2–3 distinct installed providers; to include the current host, list it explicitly in `--providers` **and** pass `--allow-nested` with explicit user approval (`--allow-nested` does not add the host into `--providers auto`).
2. **Choose workflow flavor**:
   - **Blind multi-peer comparison** (architecture, RFCs, open-ended trade-offs): first record the host's independent position in `<scratch>/<task>_host_draft.md` (same anti-anchoring rule as [`peer.md`](peer.md)), omit `--receipt`, and keep default session persistence so targeted follow-ups can use per-provider `resume --session-id`.
   - **Multi-model code/diff review**: lock scope, invariants, and `standard`/`adversarial` mode as in [`review.md`](review.md), and pass `--receipt review`.
3. **Write one shared prompt file**: write `<scratch>/<task>_prompt.md` using **sparse pointers** and bounded-read/`Grep` instructions for large scopes (every member receives the exact same prompt bytes). When including `claude` on large scopes, pass `--provider-model claude=opus --provider-effort claude=medium` if needed to avoid compaction loops.

**Done when** providers (`>= 2`), workflow flavor (`peer` vs `--receipt review`), any per-provider overrides, and the shared prompt file are locked.

## 2. Dispatch Asynchronously

```bash
# Blind multi-peer comparison (auto-picks installed non-host peers)
<skill_dir>/scripts/cli_pair.py fanout --providers auto --cwd /abs/project --prompt-file /abs/prompt.md

# Multi-model structured review with per-provider Claude effort override
<skill_dir>/scripts/cli_pair.py fanout --providers codex,claude --cwd /abs/project --receipt review \
  --provider-model claude=opus --provider-effort claude=medium --prompt-file /abs/review_prompt.md
```

Useful optional flags (run `cli_pair.py fanout --help` for full list):
- `--provider-model <p>=<m>`, `--provider-effort <p>=<e>`, `--provider-budget-usd claude=<usd>` (rejects unknown/duplicate/unsupported overrides).
- `--image <file>` (repeatable, forwarded to all), `--ephemeral` (forwarded to all), `--skip-git-repo-check` (forwarded to `codex` only).
- `--progress compact|full|off` (default `compact`; strict global UTF-8 byte cap via `--progress-max-bytes`), `--max-inline-bytes <n>` (default `45000`, shared across all member reports), `--timeout`, `--idle-timeout`, `--json`.

Dispatch asynchronously using the Host Dispatch Adapter in [`SKILL.md`](../SKILL.md), send a one-sentence acknowledgment, and **end the turn with zero further tool calls**.

**Done when** the fan-out command is launched asynchronously via the Host Dispatch Adapter and the turn ends cleanly.

## 3. Verify & Synthesize (Steps 4–5)

1. **Check exit code and member health**:
   - Exit `0`: all selected providers succeeded (and all review receipts validated when `--receipt review` was used).
   - Exit `1` (`partial_failure` / `receipt_invalid` / `error`): still inspect every succeeded member's report and `comparison.json` under `<fanout_dir>`, and surface failed/invalid members explicitly rather than silently dropping them.
   - Check `permission_denials`, `sandbox_degraded`, and `grounding_warnings` per member; read the full on-disk `report_path` whenever `inline_truncated=true`.
2. **Treat `location_overlap` clusters as candidate pointers, not semantic equivalence**:
   - With `--receipt review`, `comparison.json` groups findings on the same normalized file whose `[line, end_line]` intervals overlap or fall within `±3` lines (`match_basis: "location_overlap"`).
   - Open cited source files and verify **every** finding (both multi-provider overlaps and single-provider unique findings) before reporting — never auto-accept a consensus cluster or auto-dismiss a unique finding without checking source code.
3. **Optional targeted cross-examination**: `fanout` v1 does not provide `fanout resume`; to challenge or drill down on a specific model's view, run `cli_pair.py <provider> resume --mode read-only --session-id <UUID>` using the member's `session_id` (1 round max per [`peer.md`](peer.md)).
4. **Report outcome**: in Step 5's **outcome-only reply**, present verified consensus findings/positions first, then genuine divergences/unique findings with each provider's rationale, and clear decisions for the user (omitting internal run paths/IDs unless debugging or requested).

**Done when** partial failures/warnings are triaged, cited files/lines and factual premises are verified against source, and the **outcome-only reply** synthesizes verified consensus, divergences, and user decisions.
