# Antigravity CLI (`agy`) Operations, Interrupts & Recovery

Reference for live monitoring, graceful interrupt, maintenance, and failure recovery on `agy_run.py` (or `cli_pair.py agy`).

## Live Monitoring & Graceful Interrupt

`agy` does **not** support mid-turn `steer` or headless `fork` (`/fork` is TUI-only; both exit `2`). Live runs DO expose a wrapper-side control channel for `status` and graceful `SIGINT` `interrupt`:

```bash
agy_run.py status --run-dir <run_dir> [--json]
agy_run.py watch --run-dir <run_dir> [--no-follow]
agy_run.py interrupt --run-dir <run_dir>
```

- `interrupt` signals the `agy` process group with `SIGINT` (POSIX) or `CTRL_BREAK_EVENT` (Windows). When requested by the wrapper, `agy 1.6.4`'s `ERROR` / `error: interrupted` result is normalized to wrapper status `interrupted` (exit `5`) with `conversation_id` and logs preserved for `resume --conversation-id <id>`.
- Unrequested `ERROR` exits always return exit `1`, never `5`.

## Runs, Worktrees & Pruning

Default unified state roots: `~/.cli-pair/runs/agy` and `~/.cli-pair/worktrees/agy` (overridable via `--runs-root`/`--worktrees-root`, `AGY_PAIR_{RUNS,WORKTREES}_ROOT`, `CLI_PAIR_{RUNS,WORKTREES}_ROOT`, or `CLI_PAIR_HOME`).

```bash
agy_run.py runs [--active] [--limit 20] [--json]
agy_run.py worktrees [--existing-only] [--dirty-only] [--json]
agy_run.py prune --days 14 --keep 20 --dry-run
```

`prune` skips active runs and any run whose managed Git worktree still exists on disk or in `git worktree list`.

## Failure & Soft-Denial Recovery

1. **Exit `0` with `permission_denials` or `sandbox_degraded=True`**:
   - In headless mode (`agy -p`), tools requiring ungranted approval are **soft-denied** while `agy` still exits `0`. Inspect `permission_denials` in stdout/`meta.json`, `events.jsonl`, and `stderr.log` — never treat a soft-denied run as a clean pass!
   - If `sandbox_degraded=True` in `workspace-write` (host lacks OS terminal sandbox, e.g. restricted Linux container or older Windows), `proceed-in-sandbox` degrades to `request-review` and auto-denies shell commands. Obtain explicit user approval before passing `--no-sandbox` or switching modes.
   - If an attached `--image` was denied by a user-global `permissions.deny` rule, inspect `permission_denials` and resolve the rule instead of accepting a blind review.
2. **Exit `1` (`error`, `timeout`, `idle_timeout`)**:
   - Inspect `stderr.log` and `events.jsonl`. On `idle_timeout` or partial progress, `resume --conversation-id <id>` or distill verified progress into a fresh `start`.
3. **Exit `2` (config, capability, or guard blocked)**:
   - Triggered by: `fork`/`steer` (unsupported in headless `agy`), hop-1 self-invocation (`ANTIGRAVITY_AGENT` set without `--allow-nested`), `PAIR_CALL_STACK` / `PAIR_MAX_DEPTH` block, or conflicting broad `command(*)` allow rules in `~/.gemini/antigravity-cli/settings.json` during `read-only` mode.
4. **Exit `3` (`network_error`)**:
   - Preflight HTTPS check failed or startup connection dropped (clean managed worktrees are auto-removed). Verify connectivity or auth (`agy login --status`) before retrying.
5. **Exit `5` (`interrupted`)**:
   - Graceful user-requested interrupt; `conversation_id` and logs are intact for `resume`.
6. **Sandbox-blocked UI / visual verification**:
   - `agy_run.py` runs headless with `mcp(*)`, `execute_url(*)`, and `download_url(*)` denied by default. Keep live browser/UI inspection in the host agent (or pass local screenshots via `--image <file>`) unless the user explicitly approves `--allow-desktop`.
7. **`--ephemeral` cleanup**:
   - Emulated post-run via `agy conversations clean --yes <id>` with `stdin=DEVNULL`. Check `ephemeral_cleanup_ok` in `meta.json` if debugging leftover conversations; cleanup failure never masks the run's primary exit code.
