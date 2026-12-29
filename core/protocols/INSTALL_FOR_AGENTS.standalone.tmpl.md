# Install `{{SKILL_NAME}}` (Agent Instructions)

Follow these four steps in order to install and verify the standalone `{{SKILL_NAME}}` skill for {{CLI_LABEL}}. Keep existing user skills and legacy runtime directories (`~/.gemini/codex-pair-*`, `~/.claude-pair/*`) untouched unless the user explicitly asks to remove a conflicting skill.

## 1. Detect local environment

Check what is already present before proposing any writes:

- Runtime: `python3` (`>= 3.9`), `git` (optional, for `--worktree`), and the `{{NAME}}` CLI
- Recommended host skill directories: {{RECOMMENDED_HOSTS}}
- Existing `{{SKILL_NAME}}` or unified `cli-pair` skill directories in those host `skills/` folders

**Done when** every candidate host directory, existing skill conflict, and `{{NAME}}` CLI availability is known.

## 2. Confirm target host(s) with the user

Present the target host skills path(s) to install `{{SKILL_NAME}}` into. If unified `cli-pair` is already installed in that host, note that `cli-pair` already includes `{{NAME}}` support so both should not stay enabled together. Wait for explicit user confirmation before writing files.

**Done when** the user confirms the exact target host skills path(s).

## 3. Install `{{SKILL_NAME}}`

Install into each confirmed host skills directory (`<skill_dir>`):

```bash
git clone https://github.com/jinmuheyang/{{SKILL_NAME}}.git <skill_dir>
```

Or use the generic skills CLI if preferred:

```bash
npx skills add jinmuheyang/{{SKILL_NAME}} --skill {{SKILL_NAME}}
```

**Done when** `<skill_dir>/SKILL.md` and `<skill_dir>/scripts/{{ENTRYPOINT}}` exist in every confirmed host directory.

## 4. Verify and report

Run read-only diagnostics and a safe `--dry-run`:

```bash
python3 <skill_dir>/scripts/{{ENTRYPOINT}} doctor --json
python3 <skill_dir>/scripts/{{ENTRYPOINT}} start --cwd /tmp --dry-run
```

Report a concise summary covering:
1. Installed `<skill_dir>` path(s).
2. {{CLI_LABEL}} readiness, detected version, and `--dry-run` status.
3. Any config warnings, missing binary install hints, or sign-in steps required.

**Done when** `doctor --json` and `--dry-run` outputs have been observed and the concise readiness summary is reported to the user.
