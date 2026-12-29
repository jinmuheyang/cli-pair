#!/usr/bin/env python3
"""Explicit opt-in mirror helper to sync a generated `dist/<skill>/` bundle into a local standalone repo.

Safety guarantees:
- Defaults to `--dry-run` unless `--apply` is explicitly passed.
- Preserves `.git/`, `.gitignore`, and `.claude/` inside the destination repo.
- NEVER runs `git add`, `git commit`, or `git push`.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DIST_ROOT = REPO_ROOT / "dist"
PRESERVED_TOP_ENTRIES: frozenset[str] = frozenset({".git", ".gitignore", ".claude", "LICENSE"})


def _file_hashes(root: Path, *, ignore_top: frozenset[str] = frozenset()) -> dict[str, str]:
    out: dict[str, str] = {}
    if not root.is_dir():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        if rel_dir == Path("."):
            dirnames[:] = sorted(
                d for d in dirnames if d not in ignore_top and d not in ("__pycache__", ".DS_Store")
            )
        else:
            dirnames[:] = sorted(d for d in dirnames if d not in ("__pycache__", ".DS_Store"))
        for fname in sorted(filenames):
            if rel_dir == Path(".") and fname in ignore_top:
                continue
            if fname == ".DS_Store" or fname.endswith((".pyc", ".pyo")):
                continue
            full = Path(dirpath) / fname
            out[full.relative_to(root).as_posix()] = hashlib.sha256(full.read_bytes()).hexdigest()
    return out


def _assert_safe_dest_path(dest_root: Path, rel: str) -> Path:
    """Verify `dest_root / rel` and every intermediate ancestor inside `dest_root` is non-symlink & contained."""
    root_resolved = dest_root.resolve()
    parts = Path(rel).parts
    if not parts or any(p in ("..", "") for p in parts) or Path(rel).is_absolute():
        raise ValueError(f"Unsafe relative sync path: {rel!r}")
    cur = root_resolved
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"Refusing to follow symlink inside destination repo: {cur}")
    target_resolved = cur.resolve(strict=False)
    try:
        target_resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError(f"Destination path escapes target repository: {cur}") from exc
    return cur


def sync_bundle(
    src_bundle: Path,
    dest_repo: Path,
    *,
    apply: bool = False,
) -> dict[str, list[str]]:
    """Compare and optionally mirror `src_bundle` into `dest_repo` while preserving `.git`."""
    if not src_bundle.is_dir():
        raise FileNotFoundError(f"Generated bundle does not exist: {src_bundle}")
    if not dest_repo.is_dir():
        raise NotADirectoryError(f"Destination repository directory does not exist: {dest_repo}")

    src_hashes = _file_hashes(src_bundle)
    dst_hashes = _file_hashes(dest_repo, ignore_top=PRESERVED_TOP_ENTRIES)

    added: list[str] = []
    updated: list[str] = []
    removed: list[str] = []

    for rel in sorted(src_hashes):
        if rel not in dst_hashes:
            added.append(rel)
        elif src_hashes[rel] != dst_hashes[rel]:
            updated.append(rel)
    for rel in sorted(dst_hashes):
        if rel not in src_hashes:
            removed.append(rel)

    if apply:
        dest_resolved = dest_repo.resolve()
        for rel in [*added, *updated]:
            src = src_bundle / rel
            dst = _assert_safe_dest_path(dest_resolved, rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        for rel in removed:
            dst = _assert_safe_dest_path(dest_resolved, rel)
            if dst.is_file():
                dst.unlink()
            # Prune empty parent directories up to dest_resolved
            parent = dst.parent
            while parent != dest_resolved and parent.is_dir() and not parent.is_symlink():
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent

    return {"added": added, "updated": updated, "removed": removed}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Opt-in mirror helper from dist/<bundle>/ into a local standalone repo (never commits/pushes)."
    )
    parser.add_argument(
        "--bundle",
        required=True,
        choices=["codex-pair", "claude-pair", "agy-pair", "cli-pair"],
        help="Bundle name under dist/ to mirror.",
    )
    parser.add_argument(
        "--dest",
        required=True,
        help="Path to the target local standalone repository directory.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply filesystem changes (default is dry-run preview only).",
    )
    args = parser.parse_args(argv)

    src_bundle = (DIST_ROOT / args.bundle).resolve()
    dest_repo = Path(args.dest).expanduser().resolve()
    diff = sync_bundle(src_bundle, dest_repo, apply=args.apply)

    mode = "APPLIED" if args.apply else "DRY RUN"
    print(f"=== SYNC {args.bundle} -> {dest_repo} ({mode}) ===")
    print(f"added: {len(diff['added'])} | updated: {len(diff['updated'])} | removed: {len(diff['removed'])}")
    for rel in diff["added"]:
        print(f"  + {rel}")
    for rel in diff["updated"]:
        print(f"  ~ {rel}")
    for rel in diff["removed"]:
        print(f"  - {rel}")
    if args.apply:
        print("note: files synced only; inspect `git status` / `git diff` manually before any commit or push.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
