"""Console entrypoint (`cli-pair`) routing `install`, `uninstall`, and unified `cli_pair.py` actions."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any


def resolve_bundle_dir() -> Path:
    """Resolve the bundled `cli-pair` skill directory (wheel layout first, then local repo `dist/`)."""
    pkg_dir = Path(__file__).resolve().parent
    candidates = (
        pkg_dir / "bundle" / "cli-pair",
        pkg_dir.parent / "dist" / "cli-pair",
    )
    for cand in candidates:
        if (cand / "SKILL.md").is_file() and (cand / "scripts" / "cli_pair.py").is_file():
            return cand
    raise FileNotFoundError(
        "Could not locate bundled `cli-pair` skill directory. "
        "Run `python3 tools/build_dist.py` if invoking from a source checkout."
    )


def _load_installer_module() -> Any:
    """Load packaged `cli_pair_pkg.installer` or fall back to repo-root `install.py`."""
    try:
        from . import installer  # type: ignore[attr-defined]

        return installer
    except ImportError:
        pass

    root_installer = Path(__file__).resolve().parent.parent / "install.py"
    if not root_installer.is_file():
        raise FileNotFoundError(f"Could not locate installer module at {root_installer}")
    spec = importlib.util.spec_from_file_location("cli_pair_root_installer", root_installer)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load installer module from {root_installer}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_bundled_cli_pair(script_path: Path) -> Any:
    """Load `<bundle_dir>/scripts/cli_pair.py` with its sibling runtime packages on `sys.path`."""
    scripts_dir = str(script_path.parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    spec = importlib.util.spec_from_file_location("cli_pair_bundled_cli", script_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load cli_pair runner from {script_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _has_flag(argv: list[str], flag: str) -> bool:
    prefix = flag + "="
    return any(tok == flag or tok.startswith(prefix) for tok in argv)


def _print_help() -> None:
    print(
        """usage: cli-pair <install|uninstall> [options...]
       cli-pair doctor [--provider <codex|claude|agy>] [--network] [--json]
       cli-pair providers [--json]
       cli-pair fanout --cwd <dir> [--providers auto|p1,p2] [--receipt review] [options...]
       cli-pair <codex|claude|agy> <action> [options...]
       cli-pair <runs|worktrees|prune> --all [options...]

Unified `cli-pair` skill installer, diagnostics, and multi-CLI runner.

Install & maintenance:
  install          Install the `cli-pair` skill into local agent host(s) and run `doctor`
  uninstall        Remove installed host skill links/copies and skill target dir (preserves runs/worktrees)
  doctor           Read-only check of Python, git, Codex/Claude/Antigravity CLIs, configs, and state roots
  providers        Inspect supported providers and capability matrix

Delegation & cross-provider ops:
  fanout           Run a read-only prompt across 2-3 peer CLIs in parallel (with review comparison)
  codex|claude|agy Run provider actions (`start`, `resume`, `fork`, `watch`, `status`, `steer`, `interrupt`, `doctor`, ...)
  runs --all       List runs across all providers and fanout
  worktrees --all  Audit tracked Git worktrees across all providers
  prune --all      Prune stale run logs across all providers and fanout (use --dry-run first)

Run `cli-pair <command> --help` for full options."""
    )


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if not raw_argv or raw_argv[0] in ("-h", "--help"):
        _print_help()
        return 0

    head = raw_argv[0]
    rest = raw_argv[1:]

    if head == "install":
        installer = _load_installer_module()
        if (
            not _has_flag(rest, "--source")
            and not _has_flag(rest, "--version")
            and "-h" not in rest
            and "--help" not in rest
        ):
            bundle_dir = resolve_bundle_dir()
            rest = ["--source", str(bundle_dir), *rest]
        return int(installer.main(rest))

    if head == "uninstall":
        installer = _load_installer_module()
        if "-h" in rest or "--help" in rest:
            return int(installer.main(rest))
        return int(installer.main(["--uninstall", *rest]))

    bundle_dir = resolve_bundle_dir()
    script_path = bundle_dir / "scripts" / "cli_pair.py"
    runner = _load_bundled_cli_pair(script_path)
    return int(runner.main(raw_argv, entrypoint=script_path))


if __name__ == "__main__":
    raise SystemExit(main())
