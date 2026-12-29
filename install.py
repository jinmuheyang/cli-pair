#!/usr/bin/env python3
"""Self-contained Python 3.9+ stdlib-only installer/uninstaller for `cli-pair`."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any

DEFAULT_REPO = "jinmuheyang/cli-pair"
SKILL_NAME = "cli-pair"
SUPPORTED_HOSTS: tuple[str, ...] = ("antigravity", "claude", "codex")
SIBLING_SKILLS: tuple[str, ...] = ("codex-pair", "claude-pair", "agy-pair")
COPY_ORIGIN_MARKER = ".cli-pair-install-origin.json"

_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")
_TAG_SAFE_RE = re.compile(r"^[A-Za-z0-9._+-]+$")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_HTTP_TIMEOUT = 30.0


def host_skill_path(host: str, *, home: Path | None = None) -> Path:
    """Return the canonical `<host>/skills/cli-pair` path for a supported host."""
    base = Path.home() if home is None else home
    if host == "antigravity":
        return base / ".gemini" / "config" / "skills" / SKILL_NAME
    if host == "claude":
        return base / ".claude" / "skills" / SKILL_NAME
    if host == "codex":
        return base / ".codex" / "skills" / SKILL_NAME
    raise ValueError(f"Unsupported host {host!r}. Expected one of: {', '.join(SUPPORTED_HOSTS)}.")


def detect_hosts(*, home: Path | None = None) -> list[str]:
    """Detect hosts present via config directory or CLI binary on PATH."""
    base = Path.home() if home is None else home
    found: list[str] = []
    if (base / ".gemini" / "config").is_dir() or (base / ".gemini").is_dir() or shutil.which("agy"):
        found.append("antigravity")
    if (base / ".claude").is_dir() or shutil.which("claude"):
        found.append("claude")
    if (base / ".codex").is_dir() or shutil.which("codex"):
        found.append("codex")
    return found


def parse_hosts_arg(raw: str, *, uninstall: bool = False, home: Path | None = None) -> list[str]:
    """Parse `--hosts <auto|all|comma-list>` into an ordered list of canonical host names."""
    val = (raw or "auto").strip().lower()
    if val == "all":
        return list(SUPPORTED_HOSTS)
    if val == "auto":
        detected = detect_hosts(home=home)
        if uninstall:
            # Also include any host where cli-pair is currently linked/copied even if CLI is absent.
            for host in SUPPORTED_HOSTS:
                p = host_skill_path(host, home=home)
                if (p.exists() or p.is_symlink()) and host not in detected:
                    detected.append(host)
        return detected
    chosen: list[str] = []
    for part in val.split(","):
        name = part.strip()
        if not name:
            continue
        if name not in SUPPORTED_HOSTS:
            raise ValueError(
                f"Unknown host {name!r} in --hosts. Expected 'auto', 'all', or comma-separated "
                f"subset of: {', '.join(SUPPORTED_HOSTS)}."
            )
        if name not in chosen:
            chosen.append(name)
    if not chosen:
        raise ValueError("--hosts list is empty.")
    return chosen


def resolve_default_target_dir(*, home: Path | None = None, resolve: bool = True) -> Path:
    """Resolve default install root `<CLI_PAIR_HOME or ~/.cli-pair>/skill/cli-pair`."""
    raw_home = os.environ.get("CLI_PAIR_HOME", "").strip()
    if raw_home:
        base = Path(raw_home).expanduser()
    else:
        base = (Path.home() if home is None else home) / ".cli-pair"
    candidate = base / "skill" / SKILL_NAME
    return candidate.resolve() if resolve else Path(os.path.abspath(str(candidate)))


def is_valid_bundle_dir(path: Path) -> bool:
    """Return True if `path` looks like a materialized `cli-pair` skill bundle."""
    return (path / "SKILL.md").is_file() and (path / "scripts" / "cli_pair.py").is_file()


def _detect_local_dist_source() -> Path | None:
    """Return `<install.py dir>/dist/cli-pair` if running from a local repository clone."""
    raw_file = globals().get("__file__")
    if not raw_file or str(raw_file).startswith("<"):
        return None
    try:
        here = Path(str(raw_file)).resolve().parent
    except OSError:
        return None
    candidate = here / "dist" / SKILL_NAME
    if is_valid_bundle_dir(candidate):
        return candidate
    return None


def _norm_realpath(path: Path) -> str:
    return os.path.normcase(os.path.realpath(str(path)))


def _same_resolved_target(link_path: Path, target_dir: Path) -> bool:
    return _norm_realpath(link_path) == _norm_realpath(target_dir)


def _http_get_bytes(url: str, *, accept: str | None = None, timeout: float = _HTTP_TIMEOUT) -> bytes:
    headers = {"User-Agent": "cli-pair-installer/1.0"}
    if accept:
        headers["Accept"] = accept
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def resolve_latest_release_tag(repo: str, *, timeout: float = _HTTP_TIMEOUT) -> str:
    """Query GitHub Releases API for the latest release tag name."""
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    raw = _http_get_bytes(url, accept="application/vnd.github+json", timeout=timeout)
    data = json.loads(raw.decode("utf-8"))
    tag = str(data.get("tag_name") or "").strip()
    if not tag or not _TAG_SAFE_RE.match(tag) or ".." in tag:
        raise ValueError(f"GitHub release API returned invalid tag_name: {tag!r}")
    return tag


def parse_sha256sums(text: str) -> dict[str, str]:
    """Parse standard `SHA256SUMS.txt` lines into `{filename: lowercase_hex}`."""
    sums: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _SHA256_LINE_RE.match(line)
        if not match:
            continue
        digest, fname = match.group(1).lower(), match.group(2).strip()
        if fname.startswith("./"):
            fname = fname[2:]
        sums[fname] = digest
    return sums


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def verify_sha256(file_path: Path, expected_hex: str) -> None:
    """Verify file SHA-256 digest, raising ValueError on any mismatch (fail closed)."""
    expected = expected_hex.strip().lower()
    if len(expected) != 64 or not all(ch in "0123456789abcdef" for ch in expected):
        raise ValueError(f"Invalid expected SHA-256 hex digest: {expected_hex!r}")
    actual = sha256_file(file_path)
    if not hmac.compare_digest(actual, expected):
        raise ValueError(
            f"SHA-256 checksum mismatch for {file_path.name}: expected {expected}, got {actual}."
        )


def _validate_tar_member(member: tarfile.TarInfo, dest_root: Path) -> Path:
    """Strictly validate a tar member against traversal, absolute paths, and non-regular nodes."""
    if member.issym() or member.islnk():
        raise ValueError(f"Refusing to extract symlink/hardlink tar member: {member.name!r}")
    if not (member.isreg() or member.isdir()):
        raise ValueError(f"Refusing to extract special tar member: {member.name!r}")

    name = member.name
    if not name or "\0" in name or "\\" in name or _DRIVE_PREFIX_RE.match(name):
        raise ValueError(f"Refusing to extract unsafe tar member path: {name!r}")
    if name.startswith("/"):
        raise ValueError(f"Refusing to extract absolute tar member path: {name!r}")

    posix_path = PurePosixPath(name)
    if posix_path.is_absolute() or ".." in posix_path.parts:
        raise ValueError(f"Refusing to extract path-traversal tar member: {name!r}")

    rel_parts = [part for part in posix_path.parts if part not in ("", ".")]
    target = (dest_root.joinpath(*rel_parts) if rel_parts else dest_root).resolve()
    try:
        target.relative_to(dest_root)
    except ValueError as exc:
        raise ValueError(f"Tar member escapes destination root: {name!r}") from exc
    return target


def safe_extract_tar_gz(archive_path: Path, dest_dir: Path) -> Path:
    """Safely extract a `.tar.gz` archive after strict member validation and return the bundle dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_root = dest_dir.resolve()

    with tarfile.open(archive_path, "r:gz") as tf:
        members = tf.getmembers()
        if not members:
            raise ValueError(f"Archive is empty: {archive_path}")

        validated: list[tuple[tarfile.TarInfo, Path]] = []
        for member in members:
            target = _validate_tar_member(member, dest_root)
            validated.append((member, target))

        for member, target in validated:
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src_stream = tf.extractfile(member)
            if src_stream is None:
                raise ValueError(f"Could not read regular tar member: {member.name!r}")
            with src_stream, target.open("wb") as out_f:
                shutil.copyfileobj(src_stream, out_f)
            if sys.platform != "win32":
                mode = 0o755 if (member.mode & 0o111) else 0o644
                os.chmod(target, mode)

    if is_valid_bundle_dir(dest_root):
        return dest_root
    direct_child = dest_root / SKILL_NAME
    if is_valid_bundle_dir(direct_child):
        return direct_child
    subdirs = [p for p in sorted(dest_root.iterdir()) if p.is_dir()]
    if len(subdirs) == 1 and is_valid_bundle_dir(subdirs[0]):
        return subdirs[0]
    raise ValueError(f"Extracted archive did not contain a valid '{SKILL_NAME}' skill bundle.")


def download_release_bundle(
    repo: str,
    version: str,
    work_dir: Path,
    *,
    timeout: float = _HTTP_TIMEOUT,
) -> tuple[str, Path]:
    """Download release tarball + SHA256SUMS from GitHub Releases, verify SHA-256, and extract."""
    tag = resolve_latest_release_tag(repo, timeout=timeout) if version == "latest" else version.strip()
    if not tag or not _TAG_SAFE_RE.match(tag) or ".." in tag:
        raise ValueError(f"Invalid release version tag: {version!r}")

    archive_name = f"{SKILL_NAME}-{tag}.tar.gz"
    sums_name = f"{SKILL_NAME}-all-{tag}-SHA256SUMS.txt"
    quoted_tag = urllib.parse.quote(tag, safe="")
    base_url = f"https://github.com/{repo}/releases/download/{quoted_tag}"

    archive_path = work_dir / archive_name
    sums_path = work_dir / sums_name

    archive_path.write_bytes(_http_get_bytes(f"{base_url}/{archive_name}", timeout=timeout))
    sums_bytes = _http_get_bytes(f"{base_url}/{sums_name}", timeout=timeout)
    sums_path.write_bytes(sums_bytes)

    sums_map = parse_sha256sums(sums_bytes.decode("utf-8", errors="replace"))
    expected = sums_map.get(archive_name)
    if not expected:
        raise ValueError(
            f"Checksum file {sums_name} does not contain an entry for {archive_name} (fail closed)."
        )
    verify_sha256(archive_path, expected)

    extracted = safe_extract_tar_gz(archive_path, work_dir / "extracted")
    return tag, extracted


def _copy_ignore(_directory: str, names: list[str]) -> set[str]:
    return {
        n
        for n in names
        if n in ("__pycache__", ".DS_Store") or n.endswith((".pyc", ".pyo"))
    }


def _stage_bundle_to_target(source_dir: Path, target_dir: Path) -> None:
    """Copy `source_dir` cleanly into `target_dir` using atomic sibling staging."""
    if _norm_realpath(source_dir) == _norm_realpath(target_dir):
        return
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix=f".{SKILL_NAME}-stage-", dir=str(target_dir.parent)))
    backup_dir: Path | None = None
    try:
        staged_bundle = stage_dir / SKILL_NAME
        shutil.copytree(source_dir, staged_bundle, ignore=_copy_ignore)
        if sys.platform != "win32":
            scripts_dir = staged_bundle / "scripts"
            if scripts_dir.is_dir():
                for py_file in scripts_dir.glob("*.py"):
                    os.chmod(py_file, 0o755)
        if target_dir.exists() or target_dir.is_symlink():
            backup_dir = stage_dir / "old_backup"
            os.replace(target_dir, backup_dir)
        os.replace(staged_bundle, target_dir)
    except Exception:
        if backup_dir is not None and backup_dir.exists() and not target_dir.exists():
            try:
                os.replace(backup_dir, target_dir)
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def _detect_siblings_in_dir(skills_parent: Path) -> list[str]:
    found: list[str] = []
    if not skills_parent.is_dir():
        return found
    for sib in SIBLING_SKILLS:
        sib_path = skills_parent / sib
        if sib_path.is_symlink() or (sib_path / "SKILL.md").is_file():
            found.append(sib)
    return found


def _read_copy_origin(host_link: Path) -> str | None:
    marker = host_link / COPY_ORIGIN_MARKER
    if not marker.is_file():
        return None
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if isinstance(data, dict) and isinstance(data.get("target_dir"), str):
        return data["target_dir"]
    return None


def _unlink_symlink(path: Path) -> None:
    """Remove a file or directory symlink without touching its target (POSIX + Windows)."""
    try:
        path.unlink()
    except PermissionError:
        if sys.platform == "win32" and path.is_symlink():
            path.rmdir()
        else:
            raise


def _remove_path(path: Path) -> None:
    if path.is_symlink():
        _unlink_symlink(path)
    elif path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _is_within_or_equal(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _protected_runtime_roots(*, home: Path | None = None, resolve: bool = True) -> list[Path]:
    """Return protected runtime/legacy roots whose trees must never be deleted by uninstall."""
    raw_home = Path.home() if home is None else home
    base_home = raw_home.resolve() if resolve else Path(os.path.abspath(str(raw_home)))

    def _norm(p: Path) -> Path:
        return p.resolve() if resolve else Path(os.path.abspath(str(p)))

    roots: list[Path] = [
        _norm(base_home / ".cli-pair" / "runs"),
        _norm(base_home / ".cli-pair" / "worktrees"),
        _norm(base_home / ".gemini" / "codex-pair-runs"),
        _norm(base_home / ".gemini" / "codex-pair-worktrees"),
        _norm(base_home / ".claude-pair"),
    ]
    raw_cli_home = os.environ.get("CLI_PAIR_HOME", "").strip()
    if raw_cli_home:
        ch = _norm(Path(raw_cli_home).expanduser())
        roots.extend([_norm(ch / "runs"), _norm(ch / "worktrees")])
    for env_key in (
        "CLI_PAIR_RUNS_ROOT",
        "CLI_PAIR_WORKTREES_ROOT",
        "CODEX_PAIR_RUNS_ROOT",
        "CODEX_PAIR_WORKTREES_ROOT",
        "CLAUDE_PAIR_RUNS_ROOT",
        "CLAUDE_PAIR_WORKTREES_ROOT",
        "AGY_PAIR_RUNS_ROOT",
        "AGY_PAIR_WORKTREES_ROOT",
    ):
        raw_val = os.environ.get(env_key, "").strip()
        if raw_val:
            roots.append(_norm(Path(raw_val).expanduser()))
    return roots


def _protected_exact_roots(*, home: Path | None = None, resolve: bool = True) -> set[Path]:
    raw_home = Path.home() if home is None else home
    base_home = raw_home.resolve() if resolve else Path(os.path.abspath(str(raw_home)))

    def _norm(p: Path) -> Path:
        return p.resolve() if resolve else Path(os.path.abspath(str(p)))

    cli_pair_home_raw = os.environ.get("CLI_PAIR_HOME", "").strip()
    cli_pair_home = _norm(Path(cli_pair_home_raw).expanduser()) if cli_pair_home_raw else _norm(base_home / ".cli-pair")
    return {
        base_home,
        cli_pair_home,
        _norm(base_home / ".cli-pair"),
        _norm(base_home / ".gemini"),
        _norm(base_home / ".gemini" / "config"),
        _norm(base_home / ".claude"),
        _norm(base_home / ".codex"),
    }


def _is_safe_uninstall_lexical_target(raw_target_dir: Path, *, home: Path | None = None) -> bool:
    """Validate lexical `--target-dir` (before symlink dereference) against protected roots."""
    lexical = Path(os.path.abspath(str(raw_target_dir)))
    if lexical == lexical.parent:
        return False
    if lexical in _protected_exact_roots(home=home, resolve=False):
        return False
    if lexical.name in ("runs", "worktrees"):
        return False
    for protected_root in _protected_runtime_roots(home=home, resolve=False):
        if _is_within_or_equal(lexical, protected_root):
            return False
    return True


def _is_safe_uninstall_target(target_dir: Path, *, home: Path | None = None) -> bool:
    """Guard against deleting home, filesystem root, host config roots, or any path inside protected runtime roots."""
    resolved = target_dir.resolve()
    if resolved == resolved.parent:
        return False
    if resolved in _protected_exact_roots(home=home, resolve=True):
        return False
    if resolved.name in ("runs", "worktrees"):
        return False
    for protected_root in _protected_runtime_roots(home=home, resolve=True):
        if _is_within_or_equal(resolved, protected_root):
            return False
    return True


def _run_uninstall(
    args: argparse.Namespace,
    raw_target_dir: Path,
    target_dir: Path,
    hosts: list[str],
) -> int:
    # Validate target safety BEFORE mutating any host link or copy.
    if not _is_safe_uninstall_lexical_target(raw_target_dir):
        raise ValueError(f"Refusing to uninstall protected --target-dir path: {raw_target_dir}")
    if raw_target_dir.is_symlink():
        parent_resolved = raw_target_dir.parent.resolve()
        for protected_root in _protected_runtime_roots(resolve=True):
            if _is_within_or_equal(parent_resolved, protected_root):
                raise ValueError(f"Refusing to remove symlink inside protected runtime root: {raw_target_dir}")
    elif raw_target_dir.exists() and not _is_safe_uninstall_target(target_dir):
        raise ValueError(f"Refusing to remove unsafe --target-dir path: {target_dir}")

    actions: list[dict[str, Any]] = []
    warnings: list[str] = []

    for host in hosts:
        link_path = host_skill_path(host)
        if link_path.is_symlink():
            if _same_resolved_target(link_path, target_dir) or args.force:
                if not args.dry_run:
                    _unlink_symlink(link_path)
                actions.append(
                    {
                        "host": host,
                        "path": str(link_path),
                        "action": "would_remove_symlink" if args.dry_run else "removed_symlink",
                    }
                )
            else:
                warnings.append(
                    f"Skipped {link_path}: symlink points to {os.path.realpath(str(link_path))}, "
                    f"not {target_dir} (pass --force to remove)."
                )
                actions.append({"host": host, "path": str(link_path), "action": "skipped_unrelated_symlink"})
        elif link_path.exists():
            origin = _read_copy_origin(link_path)
            origin_matches = bool(
                origin and _norm_realpath(Path(origin)) == _norm_realpath(target_dir)
            )
            if origin_matches or args.force:
                if not args.dry_run:
                    _remove_path(link_path)
                actions.append(
                    {
                        "host": host,
                        "path": str(link_path),
                        "action": "would_remove_copy" if args.dry_run else "removed_copy",
                    }
                )
            else:
                warnings.append(
                    f"Skipped {link_path}: existing directory is not managed for {target_dir} "
                    "(pass --force to remove)."
                )
                actions.append({"host": host, "path": str(link_path), "action": "skipped_unmanaged_dir"})
        else:
            actions.append({"host": host, "path": str(link_path), "action": "absent"})

    target_action = "absent"
    if raw_target_dir.is_symlink():
        if args.force:
            if not args.dry_run:
                _unlink_symlink(raw_target_dir)
            target_action = "would_unlink_symlink" if args.dry_run else "unlinked_symlink"
        else:
            warnings.append(
                f"Skipped removing {raw_target_dir}: --target-dir is a symlink pointing to "
                f"{os.path.realpath(str(raw_target_dir))} (pass --force to unlink the symlink without touching its target)."
            )
            target_action = "skipped_symlink"
    elif raw_target_dir.exists():
        if not is_valid_bundle_dir(target_dir) and not args.force:
            warnings.append(
                f"Skipped removing {target_dir}: does not look like a cli-pair bundle (pass --force to remove)."
            )
            target_action = "skipped_unrecognized"
        else:
            if not args.dry_run:
                _remove_path(target_dir)
            target_action = "would_remove" if args.dry_run else "removed"

    payload: dict[str, Any] = {
        "ok": True,
        "mode": "uninstall",
        "dry_run": bool(args.dry_run),
        "target_dir": str(raw_target_dir),
        "target_action": target_action,
        "hosts": actions,
        "warnings": warnings,
        "preserved_note": "Runtime directories (~/.cli-pair/runs, ~/.cli-pair/worktrees, and legacy dirs) were untouched.",
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        banner = "=== CLI-PAIR UNINSTALL (DRY RUN) ===" if args.dry_run else "=== CLI-PAIR UNINSTALL ==="
        print(banner)
        print(f"target_dir: {raw_target_dir} ({target_action})")
        for item in actions:
            print(f"  - {item['host']}: {item['path']} ({item['action']})")
        for w in warnings:
            print(f"WARN: {w}")
        print(f"note: {payload['preserved_note']}")
    return 0


def _run_post_install_doctor(target_dir: Path, *, as_json: bool) -> tuple[int, Any]:
    script = target_dir / "scripts" / "cli_pair.py"
    cmd = [sys.executable, str(script), "doctor"]
    if as_json:
        cmd.append("--json")
    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if as_json:
        try:
            parsed = json.loads(proc.stdout)
        except json.JSONDecodeError:
            parsed = {"raw_stdout": proc.stdout.strip(), "raw_stderr": proc.stderr.strip()}
        return proc.returncode, parsed
    return proc.returncode, proc.stdout.strip()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="install.py",
        description="Install or uninstall the unified `cli-pair` skill across local agent hosts.",
    )
    parser.add_argument(
        "--hosts",
        default="auto",
        help="Target host(s): 'auto' (default), 'all', or comma-separated subset of antigravity,claude,codex.",
    )
    parser.add_argument(
        "--target-dir",
        default=None,
        help="Install location for the skill bundle (default: <CLI_PAIR_HOME or ~/.cli-pair>/skill/cli-pair).",
    )
    parser.add_argument(
        "--source",
        default=None,
        help="Local materialized cli-pair bundle directory (auto-detected from ./dist/cli-pair when available).",
    )
    parser.add_argument(
        "--version",
        default=None,
        help="GitHub Release tag to download (default: latest when downloading from GitHub Releases).",
    )
    parser.add_argument(
        "--repo",
        default=DEFAULT_REPO,
        help=f"GitHub repository in owner/repo format (default: {DEFAULT_REPO}).",
    )
    parser.add_argument(
        "--copy",
        action="store_true",
        help="Copy bundle into each host skills directory instead of symlinking (Windows auto-falls back to copy).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Allow overwriting an existing non-symlink directory or unrelated symlink at <host>/skills/cli-pair.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned actions without writing or deleting any files.",
    )
    parser.add_argument(
        "--uninstall",
        action="store_true",
        help="Uninstall cli-pair links/copies and --target-dir (never touches runs/, worktrees/, or legacy dirs).",
    )
    parser.add_argument(
        "--skip-doctor",
        action="store_true",
        help="Skip running post-install `cli_pair.py doctor`.",
    )
    parser.add_argument("--json", action="store_true", help="Output structured JSON summary.")
    return parser


def _mkdir_track_created(path: Path, created_dirs: list[Path]) -> None:
    """Create `path` (and missing parents), appending each newly created directory in creation order."""
    missing: list[Path] = []
    cur = path
    while not cur.exists():
        missing.append(cur)
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    for d in reversed(missing):
        d.mkdir()
        created_dirs.append(d)


def _apply_host_installs(
    host_plans: list[dict[str, Any]],
    target_dir: Path,
    *,
    force_copy: bool,
) -> list[str]:
    """Stage all host links/copies first, then swap atomically with full rollback and backup preservation."""
    notes: list[str] = []
    all_stage_dirs: list[Path] = []
    preserved_stage_dirs: set[Path] = set()
    created_dirs: list[Path] = []
    staged_entries: list[tuple[dict[str, Any], Path, Path, Path]] = []
    # Each tuple is `(link_path, stage_dir, backup_path_or_None)` recorded as soon as live path is touched.
    moved_entries: list[tuple[Path, Path, Path | None]] = []

    try:
        # Phase 1: stage every host replacement in a sibling temp directory before mutating live paths
        for entry in host_plans:
            link_path: Path = entry["link_path"]
            _mkdir_track_created(link_path.parent, created_dirs)
            stage_dir = Path(
                tempfile.mkdtemp(prefix=f".{SKILL_NAME}-host-stage-", dir=str(link_path.parent))
            )
            all_stage_dirs.append(stage_dir)
            staged_item = stage_dir / SKILL_NAME

            used_copy = bool(force_copy)
            if not used_copy:
                try:
                    staged_item.symlink_to(target_dir, target_is_directory=True)
                    entry["method"] = "symlink"
                except OSError as exc:
                    if sys.platform == "win32":
                        used_copy = True
                        notes.append(
                            f"{entry['host']}: symlink creation failed on Windows ({exc}); fell back to copy."
                        )
                    else:
                        raise
            if used_copy:
                shutil.copytree(target_dir, staged_item, ignore=_copy_ignore)
                origin_path = staged_item / COPY_ORIGIN_MARKER
                origin_path.write_text(
                    json.dumps({"target_dir": str(target_dir)}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                entry["method"] = "copy"
            staged_entries.append((entry, link_path, stage_dir, staged_item))

        # Phase 2: commit swaps one-by-one while recording every moved backup BEFORE replacement
        for _entry, link_path, stage_dir, staged_item in staged_entries:
            backup_path: Path | None = None
            if link_path.is_symlink() or link_path.exists():
                backup_path = stage_dir / "old_backup"
                os.replace(link_path, backup_path)
            moved_entries.append((link_path, stage_dir, backup_path))
            os.replace(staged_item, link_path)
    except Exception as orig_exc:
        rollback_failures: list[str] = []
        for link_path, stage_dir, backup_path in reversed(moved_entries):
            try:
                if link_path.is_symlink() or link_path.exists():
                    _remove_path(link_path)
                if backup_path is not None and (backup_path.exists() or backup_path.is_symlink()):
                    os.replace(backup_path, link_path)
            except OSError as rb_exc:
                if backup_path is not None and (backup_path.exists() or backup_path.is_symlink()):
                    preserved_stage_dirs.add(stage_dir)
                    rollback_failures.append(
                        f"failed to restore {link_path} (backup preserved at {backup_path}): {rb_exc}"
                    )
                else:
                    rollback_failures.append(f"failed to clean up {link_path}: {rb_exc}")

        for stage_dir in all_stage_dirs:
            if stage_dir not in preserved_stage_dirs:
                shutil.rmtree(stage_dir, ignore_errors=True)
        for created_dir in reversed(created_dirs):
            try:
                created_dir.rmdir()
            except OSError:
                pass

        if rollback_failures:
            raise RuntimeError(
                f"Host installation failed ({orig_exc}); rollback incomplete: {'; '.join(rollback_failures)}"
            ) from orig_exc
        raise
    else:
        for stage_dir in all_stage_dirs:
            shutil.rmtree(stage_dir, ignore_errors=True)

    return notes


def main(argv: list[str] | None = None) -> int:
    if sys.version_info < (3, 9):
        print(
            f"install.py error: Python 3.9+ is required (found {sys.version.split()[0]}).",
            file=sys.stderr,
        )
        return 1

    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else 2

    try:
        raw_target_dir = (
            Path(os.path.abspath(str(Path(args.target_dir).expanduser())))
            if args.target_dir
            else resolve_default_target_dir(resolve=False)
        )
        target_dir = raw_target_dir.resolve()
        hosts = parse_hosts_arg(args.hosts, uninstall=bool(args.uninstall))

        if args.uninstall:
            return _run_uninstall(args, raw_target_dir, target_dir, hosts)

        if not hosts:
            msg = (
                "No supported agent host detected automatically (checked ~/.gemini, ~/.claude, ~/.codex, "
                "and agy/claude/codex on PATH). Re-run with explicit targets, e.g. "
                "`--hosts antigravity,claude,codex` or `--hosts all`."
            )
            if args.json:
                print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False, indent=2))
            else:
                print(f"install.py error: {msg}", file=sys.stderr)
            return 1

        if args.source and args.version:
            raise ValueError("Cannot specify both --source and --version.")

        # Determine source mode (local directory vs GitHub Release)
        local_source: Path | None = None
        source_kind = "release"
        requested_version = args.version or "latest"
        resolved_version: str | None = None

        if args.source:
            cand = Path(args.source).expanduser().resolve()
            if not is_valid_bundle_dir(cand):
                raise FileNotFoundError(
                    f"--source directory is not a valid cli-pair bundle (expected SKILL.md and scripts/cli_pair.py): {cand}"
                )
            local_source = cand
            source_kind = "local"
        elif args.version is None:
            auto_local = _detect_local_dist_source()
            if auto_local is not None:
                local_source = auto_local
                source_kind = "local_dist"

        # Pre-flight host conflict checks and sibling skill warnings BEFORE any writes
        host_plans: list[dict[str, Any]] = []
        sibling_warnings: list[str] = []
        conflicts: list[str] = []

        for host in hosts:
            link_path = host_skill_path(host)
            siblings = _detect_siblings_in_dir(link_path.parent)
            if siblings:
                sibling_warnings.append(
                    f"{host} ({link_path.parent}): standalone sibling skill(s) detected ({', '.join(siblings)}). "
                    "They were left untouched; disable or remove them to avoid duplicate routing triggers."
                )

            if link_path.is_symlink():
                if _same_resolved_target(link_path, target_dir):
                    plan_state = "update_existing_symlink"
                elif args.force:
                    plan_state = "replace_unrelated_symlink_forced"
                else:
                    conflicts.append(
                        f"{link_path} is an existing symlink pointing to {os.path.realpath(str(link_path))} "
                        f"(expected {target_dir}). Pass --force to replace it."
                    )
                    plan_state = "conflict"
            elif link_path.exists():
                origin = _read_copy_origin(link_path) if link_path.is_dir() else None
                origin_matches = bool(
                    origin and _norm_realpath(Path(origin)) == _norm_realpath(target_dir)
                )
                if origin_matches:
                    plan_state = "update_existing_copy"
                elif args.force:
                    plan_state = "replace_existing_dir_forced"
                else:
                    conflicts.append(
                        f"{link_path} already exists as a non-symlink directory/file. "
                        "Pass --force to overwrite it."
                    )
                    plan_state = "conflict"
            else:
                plan_state = "create"

            host_plans.append(
                {
                    "host": host,
                    "path": str(link_path),
                    "link_path": link_path,
                    "state": plan_state,
                    "method": "copy" if args.copy else "symlink",
                    "siblings": siblings,
                }
            )

        if conflicts:
            if args.json:
                print(
                    json.dumps(
                        {"ok": False, "error": "Target host path conflict(s)", "conflicts": conflicts},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                print("install.py error: refusing to overwrite existing path(s):", file=sys.stderr)
                for c in conflicts:
                    print(f"  - {c}", file=sys.stderr)
            return 1

        notes: list[str] = []
        if not args.dry_run:
            if local_source is not None:
                _stage_bundle_to_target(local_source, target_dir)
            else:
                with tempfile.TemporaryDirectory(prefix="cli-pair-download-") as dl_tmp:
                    resolved_version, extracted = download_release_bundle(
                        args.repo, requested_version, Path(dl_tmp)
                    )
                    _stage_bundle_to_target(extracted, target_dir)

            notes.extend(_apply_host_installs(host_plans, target_dir, force_copy=bool(args.copy)))

        doctor_exit_code: int | None = None
        doctor_result: Any = None
        if not args.dry_run and not args.skip_doctor:
            doctor_exit_code, doctor_result = _run_post_install_doctor(target_dir, as_json=bool(args.json))

        host_summary = [
            {
                "host": e["host"],
                "path": e["path"],
                "state": e["state"],
                "method": e["method"],
                "siblings": e["siblings"],
            }
            for e in host_plans
        ]

        payload: dict[str, Any] = {
            "ok": True,
            "mode": "install",
            "dry_run": bool(args.dry_run),
            "source_kind": source_kind,
            "source": str(local_source) if local_source is not None else f"{args.repo}@{resolved_version or requested_version}",
            "version": resolved_version or (requested_version if local_source is None else None),
            "target_dir": str(target_dir),
            "hosts": host_summary,
            "sibling_warnings": sibling_warnings,
            "notes": notes,
            "doctor_exit_code": doctor_exit_code,
            "doctor": doctor_result if args.json else None,
        }

        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            banner = "=== CLI-PAIR INSTALL (DRY RUN) ===" if args.dry_run else "=== CLI-PAIR INSTALL ==="
            print(banner)
            print(f"source: {payload['source']} ({source_kind})")
            print(f"target_dir: {target_dir}")
            for h in host_summary:
                verb = "would install" if args.dry_run else "installed"
                print(f"  - {h['host']}: {verb} ({h['method']}) -> {h['path']}")
            for n in notes:
                print(f"note: {n}")
            for w in sibling_warnings:
                print(f"WARN: {w}")
            if doctor_result:
                print("")
                print(doctor_result)

        return 0
    except urllib.error.URLError as exc:
        err_msg = f"Network error during release download: {exc}"
        if args.json:
            print(json.dumps({"ok": False, "error": err_msg}, ensure_ascii=False, indent=2))
        else:
            print(f"install.py error: {err_msg}", file=sys.stderr)
        return 3
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"install.py error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
