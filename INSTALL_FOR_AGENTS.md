# Install `cli-pair` (Agent Instructions)

Follow these four steps in order to install and verify the unified `cli-pair` skill. Keep existing user skills and legacy runtime directories (`~/.gemini/codex-pair-*`, `~/.claude-pair/*`) untouched unless the user explicitly asks to remove a sibling skill.

## 1. Detect local environment

Check what is already installed before proposing any writes:

- Host skill directories: `~/.gemini/config/skills`, `~/.claude/skills`, `~/.codex/skills`
- Sibling standalone skills in those directories: `codex-pair`, `claude-pair`, `agy-pair`
- Local CLIs on `PATH` (and standard install locations): `codex`, `claude`, `agy`, `uvx`, `python3` (`>= 3.9`), `git`

**Done when** every existing host skills directory, sibling skill conflict, and installed CLI is known.

## 2. Confirm target hosts with the user

Present the planned host target(s) (subset of `antigravity`, `claude`, `codex`) and any detected sibling `*-pair` skill conflicts. Ask the user to confirm the exact target host list before writing any files.

**Done when** the user confirms the target host list (e.g. `antigravity,claude,codex`).

## 3. Install `cli-pair`

Run the preferred installer for the confirmed host list (`<chosen>` = comma-separated subset of `antigravity,claude,codex`):

- **Preferred (when `uvx` is available)**:
  ```bash
  uvx --from git+https://github.com/jinmuheyang/cli-pair.git cli-pair install --hosts <chosen>
  ```
- **macOS / Linux fallback**:
  ```bash
  curl -fsSL https://raw.githubusercontent.com/jinmuheyang/cli-pair/main/install.sh | bash -s -- --hosts <chosen>
  ```
- **Windows PowerShell fallback**:
  ```powershell
  irm https://raw.githubusercontent.com/jinmuheyang/cli-pair/main/install.ps1 -OutFile $env:TEMP\cli-pair-install.ps1
  & $env:TEMP\cli-pair-install.ps1 --hosts <chosen>
  ```
- **Inside a local clone of `cli-pair`**:
  ```bash
  python3 install.py --hosts <chosen>
  ```

If an existing non-symlink `cli-pair` directory or unrelated symlink blocks an install, inspect it and obtain explicit user approval before passing `--force`.

**Done when** the installer exits `0` and links/copies `cli-pair` into every confirmed host skills directory.

## 4. Verify and report

Run read-only diagnostics and a safe `--dry-run` against one installed peer CLI (different from the current host):

```bash
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py doctor --json
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py <peer> start --cwd /tmp --dry-run
```

(If `--target-dir` or `CLI_PAIR_HOME` was customized, use `<target_dir>/scripts/cli_pair.py`.)

Report a concise summary covering:
1. Installed host skill path(s) and target bundle directory.
2. Ready vs. missing CLIs from `doctor --json` and the `--dry-run` result.
3. Any config warnings, sibling skill warnings, or login steps still needed (`codex login`, `claude`, `agy login --status`).

**Done when** `doctor --json` and the peer `--dry-run` outputs have been observed and the concise readiness summary is reported to the user.
