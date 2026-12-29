# Changelog

All notable changes to **`cli-pair`** (and its generated standalone bundles `codex-pair`, `claude-pair`, and `agy-pair`) are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Cross-platform GitHub Actions CI** (`.github/workflows/ci.yml`): automated verification matrix across `ubuntu-latest`, `macos-latest`, and `windows-latest` on Python `3.9` and `3.12` (syntax compilation, `tools/build_dist.py --check`, `ruff` lint, and full `unittest` suite in isolated `HOME`).
- **Bilingual documentation & open-source storefront**: added Chinese README ([`README_zh.md`](./README_zh.md)), terminal SVG demo ([`docs/assets/demo-fanout.svg`](./docs/assets/demo-fanout.svg)), Mermaid workflow/architecture diagrams, grounded ecosystem comparison table, badges across all 4 repositories, and this `CHANGELOG.md`.
- `.gitattributes` enforcing deterministic LF line endings across OSes for zero-drift `dist/` parity checks.

### Fixed
- **Windows directory-symlink uninstall (`install.py`)**: `_unlink_symlink` now falls back to `rmdir()` when removing directory symlinks on Windows without touching the referent directory.
- **Cross-OS test hardening (`tests/`)**: unified cross-platform fake CLI wrapper creation (`.cmd` shims on Windows), strict Python 3.9 context-manager syntax, process-scoped `HOME`/`USERPROFILE` isolation, Windows `SIGBREAK` interrupt handling, and wider CI margins on idle-timeout activity tests.

## [1.4.0] - 2026-12-30

### Added
- **Zero-pollution per-run net-delta `.patch` extraction (`pair_core.git_ops.GitNetDeltaTracker`)**:
  - Automatically computes `<run_dir>/net-delta.patch` and `=== GIT DIFF SUMMARY ===` (`scope: pre-run..post-run`) for in-place write runs and `--worktree` turns, isolating only changes made during the run even on an already-dirty workspace.
  - Uses an isolated temporary `GIT_INDEX_FILE` and `GIT_OBJECT_DIRECTORY` (zero writes to `.git/index` or `.git/objects`), neutralizes configured `filter.*.(clean|process)` commands, enforces bounded byte/timeout caps with process-group cleanup, omits 0-byte patches on clean runs, and fails open safely.
- **Unified 1-cell monochrome pure-English terminal logs (`pair_core.log_format`)**:
  - Replaced emojis and mixed Chinese/English messages across live `stderr` progress, `fanout`, and `watch` outputs with verified `East_Asian_Width=N/Na` 1-cell micro-glyphs and fixed-width 5-character tags (all details column-aligned at column 21).
  - Automatic ASCII fallback on non-UTF-8/legacy streams (`cp936`, `gbk`, `cp1252`, `ascii`, `latin-1`), TTY + `NO_COLOR` + Windows-VT-gated subtle ANSI color, CRLF-aware UTF-8 byte budgeting, ANSI/OSC/C0/C1 control-sequence stripping, and recursive structured + text secret redaction.

### Fixed
- Fixed pre-existing `fanout --progress full` tuple-unpacking bug in `orchestrator/cli_pair/fanout.py`.
- Fixed multi-thread `redirect_stdout` / `os.environ` race in `tests/test_agy_provider.py` interrupt test.

## [1.3.0] - 2026-12-29

### Added
- **Parallel multi-provider `fanout` primitive (`cli_pair.py fanout`)**:
  - Dispatches one `read-only` prompt simultaneously to 2–3 peer CLIs (`--providers auto` automatically excludes the current host CLI).
  - Streams bounded multiplexed live progress to `stderr` while keeping `stdout` strictly structured with water-filling inline report budgets.
  - Deterministic `--receipt review` cross-model comparison surfacing consensus (`[N/M AGREE]`) vs. unique findings by verified file/line overlap.
  - Integrated fan-out run archives into unified `cli_pair.py runs --all` and `cli_pair.py prune --all`.

## [1.2.0] - 2026-12-29

### Added
- **Bounded live terminal progress stream (`pair_core.progress.LiveProgressEmitter`)**: concise, deduplicated, byte-bounded `stderr` progress lines (`--progress compact|full|off`) leaving `stdout` strictly clean for final structured summaries and receipts.
- **Cross-platform `--watch-terminal`**: launches an external live watch terminal on macOS (`Terminal.app`), Windows (`wt.exe` / `cmd.exe`), and Linux GUI desktops (`kitty`, `alacritty`, `gnome-terminal`, `konsole`, `wezterm`, `xterm`, etc.) with safe headless fallback.
- Token and cost usage totals in `=== WATCH SUMMARY ===`.

## [1.1.0] - 2026-12-29

### Added
- **Read-only `doctor` command** across unified `cli_pair.py` and all 3 standalone entrypoints: validates Python, Git, CLI discovery/version probes, configs, recursion/sibling warnings, legacy state roots, and optional `--network` HTTPS reachability without mutating files or leaking secrets.
- **One-click installers & zero-clone `uvx` entrypoint**:
  - `install.py` (stdlib-only, atomic staging with rollback, GitHub Release SHA-256 verification, symlink/copy modes, safe `--uninstall` preserving `~/.cli-pair/{runs,worktrees}` and legacy directories).
  - `install.sh` (macOS/Linux) and `install.ps1` (Windows PowerShell) wrappers.
  - `pyproject.toml` + `cli_pair_pkg/` enabling `uvx --from git+https://github.com/jinmuheyang/cli-pair.git cli-pair install`.
- **Agent self-install guides (`INSTALL_FOR_AGENTS.md`)** across unified and standalone bundles.

### Removed
- Removed unused `.claude-plugin/plugin.json` stub to keep `cli-pair` a lean, pure cross-host Skill.

## [1.0.1] - 2026-12-29

### Added
- Adopted **Apache License 2.0** (`LICENSE` and `NOTICE`) across the monorepo and all 4 generated bundles (`cli-pair`, `codex-pair`, `claude-pair`, `agy-pair`).

### Changed
- Rewrote user-facing READMEs across all 4 repositories and tightened agent-consumed skill/protocol docs (`SKILL.md`, `references/*.md`) following `writing-for-agents` principles.

## [1.0.0] - 2026-12-29

### Added
- Initial public release of the **`cli-pair`** monorepo SSOT (`Option 3A′`) with Python 3.9+ stdlib-only runtime.
- Unified `cli_pair.py` orchestrator and deterministic `tools/build_dist.py` materializer generating 4 zero-dependency bundles: `cli-pair`, `codex-pair`, `claude-pair`, and `agy-pair`.
- Full provider support for **OpenAI Codex CLI** (`exec` & `app-server`), **Claude Code CLI** (`print` & `stream`), and **Antigravity CLI (`agy`)** (`print` with hardened `read-only` settings and soft-denial reporting).
- Structured JSON Schema receipts (`review`, `task`, custom `--output-schema`) with automatic file/line review grounding, managed detached `--worktree` lifecycle, recursion guard (`PAIR_CALL_STACK`), headless desktop/browser isolation, and opt-in `tools/sync_public_repos.py` mirror helper.

[Unreleased]: https://github.com/jinmuheyang/cli-pair/compare/v1.4.0...HEAD
[1.4.0]: https://github.com/jinmuheyang/cli-pair/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/jinmuheyang/cli-pair/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/jinmuheyang/cli-pair/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/jinmuheyang/cli-pair/compare/v1.0.1...v1.1.0
[1.0.1]: https://github.com/jinmuheyang/cli-pair/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/jinmuheyang/cli-pair/releases/tag/v1.0.0
