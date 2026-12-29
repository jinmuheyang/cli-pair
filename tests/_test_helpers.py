"""Shared cross-platform test utilities (POSIX + Windows, Python 3.9+ stdlib-only)."""

from __future__ import annotations

import atexit
import stat
import sys
import tempfile
from pathlib import Path

_ISOLATED_HOME_DIR: Path | None = None


def isolated_test_home() -> Path:
    """Return a clean, process-scoped temporary HOME dir cleaned up automatically on exit."""
    global _ISOLATED_HOME_DIR
    if _ISOLATED_HOME_DIR is None or not _ISOLATED_HOME_DIR.is_dir():
        td = tempfile.TemporaryDirectory(prefix="cli-pair-test-home-")
        atexit.register(td.cleanup)
        _ISOLATED_HOME_DIR = Path(td.name).resolve()
    return _ISOLATED_HOME_DIR


def apply_isolated_home_env(env: dict[str, str], home: Path | None = None) -> dict[str, str]:
    """Point POSIX and Windows user-config roots at `home` (or `isolated_test_home()`)."""
    base = isolated_test_home() if home is None else home
    xdg_dir = base / ".config"
    appdata_dir = base / "AppData" / "Roaming"
    localappdata_dir = base / "AppData" / "Local"
    for d in (base, xdg_dir, appdata_dir, localappdata_dir):
        d.mkdir(parents=True, exist_ok=True)
    env.pop("SCOOP", None)
    env["HOME"] = str(base)
    env["USERPROFILE"] = str(base)
    env["XDG_CONFIG_HOME"] = str(xdg_dir)
    env["APPDATA"] = str(appdata_dir)
    env["LOCALAPPDATA"] = str(localappdata_dir)
    return env


def write_python_cli(
    directory: Path,
    stem: str,
    script_body: str,
    *,
    exact_posix_name: str | None = None,
) -> Path:
    """Write an executable Python fake CLI usable via subprocess on POSIX and Windows.

    On POSIX, writes an executable shebang script (`chmod 0o755`).
    On Windows, writes a companion `<stem>.py` and a `<stem>.cmd` wrapper invoking
    `sys.executable`, returning the `.cmd` path so both `_is_executable_file` and
    `subprocess.Popen` execute it natively without shebang/PATHEXT failures.
    """
    directory.mkdir(parents=True, exist_ok=True)
    clean_body = script_body.lstrip("\n")
    if clean_body.startswith("#!"):
        clean_body = clean_body.split("\n", 1)[1] if "\n" in clean_body else ""
    if sys.platform == "win32":
        py_stem = Path(stem).stem if Path(stem).suffix.lower() in (".py", ".cmd", ".bat", ".exe", ".sh") else stem
        py_path = directory / f"{py_stem}.py"
        cmd_path = directory / f"{py_stem}.cmd"
        py_path.write_text(clean_body, encoding="utf-8")
        cmd_path.write_text(
            f'@echo off\r\n"{sys.executable}" "{py_path}" %*\r\n',
            encoding="utf-8",
        )
        return cmd_path

    posix_name = exact_posix_name if exact_posix_name is not None else stem
    script_path = directory / posix_name
    script_path.write_text(f"#!{sys.executable}\n{clean_body}\n", encoding="utf-8")
    script_path.chmod(script_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script_path


def remove_symlink_safe(path: Path) -> None:
    """Unlink a file or directory symlink safely across POSIX and Windows."""
    try:
        path.unlink()
    except PermissionError:
        if sys.platform == "win32" and path.is_symlink():
            path.rmdir()
        else:
            raise


def can_create_dir_symlinks(tmp_dir: Path) -> bool:
    """Return True if the current process can create directory symlinks."""
    probe_target = tmp_dir / ".symlink_probe_target"
    probe_link = tmp_dir / ".symlink_probe_link"
    probe_target.mkdir(exist_ok=True)
    try:
        if probe_link.is_symlink() or probe_link.exists():
            remove_symlink_safe(probe_link)
        probe_link.symlink_to(probe_target, target_is_directory=True)
        return True
    except OSError:
        return False
    finally:
        try:
            if probe_link.is_symlink():
                remove_symlink_safe(probe_link)
        except OSError:
            pass
        try:
            probe_target.rmdir()
        except OSError:
            pass
