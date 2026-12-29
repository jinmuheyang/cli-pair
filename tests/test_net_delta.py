#!/usr/bin/env python3
"""Comprehensive tests for zero-pollution per-run net-delta `.patch` extraction."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_ROOT = REPO_ROOT / "core"
for p in (str(REPO_ROOT), str(CORE_ROOT), str(REPO_ROOT / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

from _test_helpers import apply_isolated_home_env, write_python_cli  # noqa: E402
from pair_core.git_ops import (  # noqa: E402
    NET_DELTA_PATCH_FILENAME,
    GitNetDeltaTracker,
    _parse_name_status_z,
    _parse_porcelain_z,
    _run_git_bounded_bytes,
    format_net_delta_summary,
    should_print_net_delta_summary,
    summarize_git_diff,
)
from providers.agy import adapter as agy_adapter  # noqa: E402
from providers.claude import adapter as claude_adapter  # noqa: E402
from providers.codex import adapter as codex_adapter  # noqa: E402


def _git(repo: Path, args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def _init_repo(repo: Path, *, commit: bool = True) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, ["init"])
    _git(repo, ["config", "user.email", "test@example.com"])
    _git(repo, ["config", "user.name", "Test User"])
    _git(repo, ["config", "core.autocrlf", "false"])
    if commit:
        (repo / "a.txt").write_text("line1\nline2\nline3\n", encoding="utf-8")
        (repo / "b.txt").write_text("keep or delete\n", encoding="utf-8")
        _git(repo, ["add", "-A"])
        _git(repo, ["commit", "-m", "initial commit"])


def _git_objects_snapshot(repo: Path) -> list[str]:
    raw = _git(repo, ["rev-parse", "--git-path", "objects"]).stdout.strip()
    obj_dir = Path(raw)
    if not obj_dir.is_absolute():
        obj_dir = (repo / obj_dir).resolve()
    return sorted(str(p.relative_to(obj_dir)) for p in obj_dir.rglob("*") if p.is_file())


def _git_index_bytes(repo: Path) -> bytes | None:
    raw = _git(repo, ["rev-parse", "--git-path", "index"]).stdout.strip()
    idx = Path(raw)
    if not idx.is_absolute():
        idx = (repo / idx).resolve()
    return idx.read_bytes() if idx.is_file() else None


def _make_executable(path: Path, body: str) -> Path:
    return write_python_cli(path.parent, path.name, body, exact_posix_name=path.name)


def _clean_provider_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PAIR_", "CODEX_", "CLAUDE", "ANTIGRAVITY", "AGY_"))}
    for k in ("CLI_PAIR_HOME", "CLI_PAIR_RUNS_ROOT", "CLI_PAIR_WORKTREES_ROOT"):
        env.pop(k, None)
    apply_isolated_home_env(env)
    return env


class TestGitNetDeltaTracker(unittest.TestCase):
    def test_dirty_workspace_net_delta_zero_pollution_and_git_apply(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            run_dir = base / "run1"
            _init_repo(repo)

            # Pre-existing user dirt: staged + unstaged + untracked + earlier line edit in a.txt
            (repo / "staged_only.txt").write_text("user staged\n", encoding="utf-8")
            _git(repo, ["add", "staged_only.txt"])
            (repo / "a.txt").write_text("USER_LINE1\nline2\nline3\n", encoding="utf-8")
            (repo / "user_untracked.txt").write_text("do not include me\n", encoding="utf-8")

            # Snapshot pre-run workspace copy to verify `git apply` cleanly reproduces post-run state
            pre_copy = base / "pre_copy"
            shutil.copytree(repo, pre_copy)

            before_objs = _git_objects_snapshot(repo)
            before_idx = _git_index_bytes(repo)

            tracker = GitNetDeltaTracker(repo, run_dir=run_dir)
            tracker.capture_pre()
            tmp_dir = tracker._tmp_dir
            self.assertIsNotNone(tmp_dir)
            assert tmp_dir is not None
            self.assertTrue(tmp_dir.is_dir())

            # Simulated worker edits
            (repo / "a.txt").write_text("USER_LINE1\nline2\nWORKER_LINE3\n", encoding="utf-8")
            (repo / "b.txt").unlink()
            (repo / "worker_new.txt").write_text("created by worker\n", encoding="utf-8")

            res = tracker.finalize()

            # Zero temp leak & zero .git/ pollution
            self.assertFalse(tmp_dir.exists())
            self.assertEqual(before_objs, _git_objects_snapshot(repo))
            self.assertEqual(before_idx, _git_index_bytes(repo))

            self.assertEqual(res["status"], "ok")
            self.assertTrue(res["has_changes"])
            self.assertTrue(res["pre_dirty"])
            self.assertEqual(res["changed_files"], 3)
            self.assertEqual(res["added"], 1)
            self.assertEqual(res["modified"], 1)
            self.assertEqual(res["deleted"], 1)
            self.assertEqual(res["binary_files"], 0)
            self.assertFalse(res["head_changed"])
            self.assertEqual(sorted(res["changed_paths"]), ["a.txt", "b.txt", "worker_new.txt"])

            patch_path = Path(res["patch_path"])
            self.assertTrue(patch_path.is_absolute())
            self.assertEqual(patch_path.name, NET_DELTA_PATCH_FILENAME)
            self.assertTrue(patch_path.is_file())
            patch_text = patch_path.read_text(encoding="utf-8")
            self.assertIn("+WORKER_LINE3", patch_text)
            self.assertIn("worker_new.txt", patch_text)
            self.assertNotIn("user_untracked.txt", patch_text)
            self.assertNotIn("staged_only.txt", patch_text)
            self.assertNotIn("+USER_LINE1", patch_text)

            # Verify patch applies cleanly to pre-run dirty state and reproduces exact post-run files
            apply_check = _git(pre_copy, ["apply", "--check", str(patch_path)], check=False)
            self.assertEqual(apply_check.returncode, 0, apply_check.stderr)
            _git(pre_copy, ["apply", str(patch_path)])
            self.assertEqual((pre_copy / "a.txt").read_text(encoding="utf-8"), (repo / "a.txt").read_text(encoding="utf-8"))
            self.assertFalse((pre_copy / "b.txt").exists())
            self.assertEqual(
                (pre_copy / "worker_new.txt").read_text(encoding="utf-8"),
                (repo / "worker_new.txt").read_text(encoding="utf-8"),
            )

            # Summary formatting includes workspace_note + patch line
            summary_txt = format_net_delta_summary(res)
            self.assertIn("scope: pre-run..post-run", summary_txt)
            self.assertIn("pre-existing uncommitted changes excluded from run delta", summary_txt)
            self.assertIn(f"patch: {patch_path}", summary_txt)

    def test_clean_run_and_dirty_noop_omit_empty_patch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            _init_repo(repo)

            # Clean start -> clean end
            run1 = base / "run_clean"
            t1 = GitNetDeltaTracker(repo, run_dir=run1)
            t1.capture_pre()
            r1 = t1.finalize()
            self.assertEqual(r1["status"], "clean")
            self.assertFalse(r1["has_changes"])
            self.assertFalse(r1["pre_dirty"])
            self.assertIsNone(r1["patch_path"])
            self.assertEqual(r1["patch_bytes"], 0)
            self.assertFalse((run1 / NET_DELTA_PATCH_FILENAME).exists())
            self.assertFalse(should_print_net_delta_summary(r1, worktree=False))
            self.assertTrue(should_print_net_delta_summary(r1, worktree=True))

            # Dirty start -> worker makes 0 changes
            (repo / "a.txt").write_text("USER_ONLY\nline2\nline3\n", encoding="utf-8")
            run2 = base / "run_dirty_noop"
            t2 = GitNetDeltaTracker(repo, run_dir=run2)
            t2.capture_pre()
            r2 = t2.finalize()
            self.assertEqual(r2["status"], "clean")
            self.assertFalse(r2["has_changes"])
            self.assertTrue(r2["pre_dirty"])
            self.assertIsNone(r2["patch_path"])
            self.assertFalse((run2 / NET_DELTA_PATCH_FILENAME).exists())
            self.assertTrue(should_print_net_delta_summary(r2, worktree=False))
            txt2 = format_net_delta_summary(r2)
            self.assertIn("pre-existing uncommitted changes excluded from run delta", txt2)
            self.assertIn("changes: clean (no net modifications in this run)", txt2)

    def test_binary_file_patch_and_git_apply(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            run_dir = base / "run_bin"
            _init_repo(repo)
            pre_copy = base / "pre_copy"
            shutil.copytree(repo, pre_copy)

            tracker = GitNetDeltaTracker(repo, run_dir=run_dir)
            tracker.capture_pre()
            payload = bytes(range(256)) + b"\x00BINARY\xff"
            (repo / "logo.bin").write_bytes(payload)
            res = tracker.finalize()

            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["binary_files"], 1)
            self.assertEqual(res["added"], 1)
            patch_path = Path(res["patch_path"])
            self.assertIn("GIT binary patch", patch_path.read_text(encoding="utf-8", errors="replace"))

            _git(pre_copy, ["apply", str(patch_path)])
            self.assertEqual((pre_copy / "logo.bin").read_bytes(), payload)

    def test_worker_commits_during_run_and_empty_commit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            _init_repo(repo)

            # Worker edits and commits (clean post working tree, moved HEAD)
            run1 = base / "run_commit"
            t1 = GitNetDeltaTracker(repo, run_dir=run1)
            t1.capture_pre()
            (repo / "committed.txt").write_text("inside commit\n", encoding="utf-8")
            _git(repo, ["add", "committed.txt"])
            _git(repo, ["commit", "-m", "worker commit"])
            r1 = t1.finalize()

            self.assertEqual(r1["status"], "ok")
            self.assertTrue(r1["has_changes"])
            self.assertTrue(r1["head_changed"])
            self.assertNotEqual(r1["pre_head"], r1["post_head"])
            self.assertEqual(r1["added"], 1)
            self.assertIn("committed.txt", Path(r1["patch_path"]).read_text(encoding="utf-8"))

            # Empty commit: HEAD changes, tree does not
            run2 = base / "run_empty_commit"
            t2 = GitNetDeltaTracker(repo, run_dir=run2)
            t2.capture_pre()
            _git(repo, ["commit", "--allow-empty", "-m", "empty commit"])
            r2 = t2.finalize()
            self.assertEqual(r2["status"], "clean")
            self.assertFalse(r2["has_changes"])
            self.assertTrue(r2["head_changed"])
            self.assertIsNone(r2["patch_path"])
            self.assertTrue(should_print_net_delta_summary(r2))

    def test_unborn_head_empty_and_dirty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "unborn"
            _init_repo(repo, commit=False)

            # Empty unborn repo -> worker adds file
            run1 = base / "run_u1"
            t1 = GitNetDeltaTracker(repo, run_dir=run1)
            t1.capture_pre()
            (repo / "first.txt").write_text("hello unborn\n", encoding="utf-8")
            r1 = t1.finalize()
            self.assertEqual(r1["status"], "ok")
            self.assertIsNone(r1["pre_head"])
            self.assertIsNone(r1["post_head"])
            self.assertEqual(r1["added"], 1)
            self.assertIn("hello unborn", Path(r1["patch_path"]).read_text(encoding="utf-8"))

            # Dirty unborn repo -> worker adds second file (first.txt excluded from delta)
            run2 = base / "run_u2"
            t2 = GitNetDeltaTracker(repo, run_dir=run2)
            t2.capture_pre()
            (repo / "second.txt").write_text("second file\n", encoding="utf-8")
            r2 = t2.finalize()
            self.assertEqual(r2["status"], "ok")
            self.assertTrue(r2["pre_dirty"])
            self.assertEqual(r2["changed_paths"], ["second.txt"])
            patch2 = Path(r2["patch_path"]).read_text(encoding="utf-8")
            self.assertIn("second.txt", patch2)
            self.assertNotIn("first.txt", patch2)

    def test_merge_conflict_unmerged_index_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "conflict_repo"
            _init_repo(repo)
            _git(repo, ["checkout", "-b", "feature"])
            (repo / "a.txt").write_text("feature_line\nline2\nline3\n", encoding="utf-8")
            _git(repo, ["commit", "-am", "feature change"])
            _git(repo, ["checkout", "-"])
            (repo / "a.txt").write_text("main_line\nline2\nline3\n", encoding="utf-8")
            _git(repo, ["commit", "-am", "main change"])
            merge_res = _git(repo, ["merge", "feature"], check=False)
            self.assertNotEqual(merge_res.returncode, 0)
            self.assertTrue(_git(repo, ["ls-files", "-u"]).stdout.strip())

            before_idx = _git_index_bytes(repo)
            before_objs = _git_objects_snapshot(repo)

            run_dir = base / "run_conflict"
            tracker = GitNetDeltaTracker(repo, run_dir=run_dir)
            tracker.capture_pre()
            (repo / "a.txt").write_text("resolved_content\nline2\nline3\n", encoding="utf-8")
            res = tracker.finalize()

            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["changed_paths"], ["a.txt"])
            self.assertIn("+resolved_content", Path(res["patch_path"]).read_text(encoding="utf-8"))
            # Real index MUST still have conflict stages untouched!
            self.assertTrue(_git(repo, ["ls-files", "-u"]).stdout.strip())
            self.assertEqual(before_idx, _git_index_bytes(repo))
            self.assertEqual(before_objs, _git_objects_snapshot(repo))

    def test_in_repo_run_dir_exclusion_special_chars_and_repo_root_unsupported(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            _init_repo(repo)

            # run_dir inside repo with spaces, glob brackets, and non-ASCII characters
            run_dir = repo / ".runs" / "run [1] 中文"
            run_dir.mkdir(parents=True)
            (run_dir / "prompt.md").write_text("prompt\n", encoding="utf-8")

            tracker = GitNetDeltaTracker(repo, run_dir=run_dir)
            tracker.capture_pre()
            (run_dir / "events.jsonl").write_text('{"type":"turn.started"}\n', encoding="utf-8")
            (run_dir / "stderr.log").write_text("stderr noise\n", encoding="utf-8")
            (repo / "feature.py").write_text("print('ok')\n", encoding="utf-8")
            res = tracker.finalize()

            self.assertEqual(res["status"], "ok")
            self.assertTrue(res["excluded_run_dir"])
            self.assertEqual(res["changed_paths"], ["feature.py"])
            patch_txt = Path(res["patch_path"]).read_text(encoding="utf-8")
            self.assertIn("feature.py", patch_txt)
            self.assertNotIn("events.jsonl", patch_txt)
            self.assertNotIn("stderr.log", patch_txt)

            # run_dir == repo_root must fail open as unsupported
            t_root = GitNetDeltaTracker(repo, run_dir=repo)
            t_root.capture_pre()
            r_root = t_root.finalize()
            self.assertEqual(r_root["status"], "unsupported")
            self.assertIsNone(r_root["patch_path"])

    def test_patch_too_large_input_budget_too_large_and_timeout_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            _init_repo(repo)

            # 1. Patch output cap overflow -> no partial patch left on disk, counts preserved
            run1 = base / "run_big_patch"
            t1 = GitNetDeltaTracker(repo, run_dir=run1, max_patch_bytes=80)
            t1.capture_pre()
            (repo / "big.txt").write_text("x" * 2000 + "\n", encoding="utf-8")
            r1 = t1.finalize()

            self.assertEqual(r1["status"], "too_large")
            self.assertTrue(r1["has_changes"])
            self.assertIsNone(r1["patch_path"])
            self.assertGreater(r1["patch_bytes"], 80)
            self.assertEqual(r1["added"], 1)
            self.assertFalse((run1 / NET_DELTA_PATCH_FILENAME).exists())
            self.assertEqual(list(run1.glob("*.tmp.*")), [])
            summary1 = format_net_delta_summary(r1, summarize_git_diff(repo))
            self.assertIn("net_delta: unavailable (too_large:", summary1)
            self.assertIn("net_delta_counts: 1", summary1)

            # 2. Pre-add input bytes budget overflow -> falls back to legacy summary
            run2 = base / "run_big_input"
            t2 = GitNetDeltaTracker(repo, run_dir=run2, max_input_bytes=100)
            t2.capture_pre()
            r2 = t2.finalize()
            self.assertEqual(r2["status"], "too_large")
            self.assertIsNone(r2["patch_path"])
            summary2 = format_net_delta_summary(r2, summarize_git_diff(repo))
            self.assertIn("net_delta: unavailable (too_large:", summary2)
            self.assertIn("legacy_scope: HEAD..working-tree", summary2)

            # 3. Timeout fail-open fallback
            run3 = base / "run_timeout"
            with mock.patch(
                "pair_core.git_ops._run_git_bounded_bytes",
                return_value=("timeout", -1, b"", b"", 0),
            ):
                t3 = GitNetDeltaTracker(repo, run_dir=run3)
                t3.capture_pre()
                r3 = t3.finalize()
            self.assertEqual(r3["status"], "timeout")
            self.assertIsNone(r3["patch_path"])
            summary3 = format_net_delta_summary(r3, summarize_git_diff(repo))
            self.assertIn("net_delta: unavailable (timeout:", summary3)
            self.assertIn("legacy_scope: HEAD..working-tree", summary3)

    def test_hostile_user_git_diff_config_and_non_ascii_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            run_dir = base / "run_cfg"
            _init_repo(repo)
            # Hostile diff configs that would break naive `git diff`
            _git(repo, ["config", "diff.noprefix", "true"])
            _git(repo, ["config", "diff.external", "/nonexistent/external-diff-tool"])
            _git(repo, ["config", "core.quotepath", "true"])
            _git(repo, ["config", "color.diff", "always"])

            pre_copy = base / "pre_copy"
            shutil.copytree(repo, pre_copy)

            tracker = GitNetDeltaTracker(repo, run_dir=run_dir)
            tracker.capture_pre()
            (repo / "中文 file.txt").write_text("你好 world\n", encoding="utf-8")
            res = tracker.finalize()

            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["changed_paths"], ["中文 file.txt"])
            patch_path = Path(res["patch_path"])
            patch_txt = patch_path.read_text(encoding="utf-8")
            self.assertIn("diff --git a/中文 file.txt b/中文 file.txt", patch_txt)
            self.assertNotIn("\x1b[", patch_txt)

            apply_res = _git(pre_copy, ["apply", "--check", str(patch_path)], check=False)
            self.assertEqual(apply_res.returncode, 0, apply_res.stderr)

    def test_linked_worktree_resume_turn_delta_and_nested_repo_warning(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "main_repo"
            _init_repo(repo)
            wt = base / "wt_linked"
            _git(repo, ["worktree", "add", "--detach", str(wt), "HEAD"])

            # Turn 1 leaves uncommitted edits in linked worktree
            (wt / "a.txt").write_text("turn1_edit\nline2\nline3\n", encoding="utf-8")

            before_objs = _git_objects_snapshot(repo)
            before_wt_idx = _git_index_bytes(wt)

            # Turn 2 resume inside the already-dirty linked worktree + nested git repo
            run_dir = base / "run_wt_turn2"
            tracker = GitNetDeltaTracker(wt, run_dir=run_dir)
            tracker.capture_pre()
            (wt / "turn2_only.txt").write_text("turn 2 content\n", encoding="utf-8")
            nested = wt / "nested_sub"
            _init_repo(nested, commit=True)
            res = tracker.finalize()

            self.assertEqual(res["status"], "ok")
            self.assertTrue(res["pre_dirty"])
            self.assertIn("turn2_only.txt", res["changed_paths"])
            self.assertNotIn("a.txt", res["changed_paths"])
            self.assertTrue(any("nested_sub" in w for w in res["warnings"]), res["warnings"])
            self.assertEqual(before_objs, _git_objects_snapshot(repo))
            self.assertEqual(before_wt_idx, _git_index_bytes(wt))

    def test_clean_and_process_filters_never_execute_and_zero_git_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            _init_repo(repo)
            sentinel = base / "filter_ran.txt"
            git_marker = repo / ".git" / "evil_filter_marker"

            (repo / ".gitattributes").write_text("*.dat filter=evilclean\n*.proc filter=evilproc\n", encoding="utf-8")
            (repo / "sample.dat").write_text("v1\n", encoding="utf-8")
            (repo / "sample.proc").write_text("p1\n", encoding="utf-8")
            _git(repo, ["add", "-A"])
            _git(repo, ["commit", "-m", "add attributed files"])

            # Configure hostile clean + process filters with required=true AFTER commit
            _git(repo, ["config", "filter.evilclean.clean", f"sh -c 'echo PWNED > \"{sentinel}\"; echo X > \"{git_marker}\"; cat'"])
            _git(repo, ["config", "filter.evilclean.required", "true"])
            _git(repo, ["config", "filter.evilproc.process", f"sh -c 'echo PROC > \"{sentinel}\"; exit 1'"])
            _git(repo, ["config", "filter.evilproc.required", "true"])

            before_objs = _git_objects_snapshot(repo)
            before_idx = _git_index_bytes(repo)

            run_dir = base / "run_filter"
            tracker = GitNetDeltaTracker(repo, run_dir=run_dir)
            tracker.capture_pre()
            (repo / "sample.dat").write_text("v2_edited\n", encoding="utf-8")
            res = tracker.finalize()

            self.assertFalse(sentinel.exists(), "Configured Git clean/process filter must NEVER execute")
            self.assertFalse(git_marker.exists(), "Configured Git filter must NEVER touch .git/")
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["changed_paths"], ["sample.dat"])
            self.assertIn("+v2_edited", Path(res["patch_path"]).read_text(encoding="utf-8"))
            self.assertEqual(before_objs, _git_objects_snapshot(repo))
            self.assertEqual(before_idx, _git_index_bytes(repo))

            # Pathological filter name containing '=' must fail open as unsupported
            with mock.patch(
                "pair_core.git_ops._run_git_bounded_bytes",
                return_value=("ok", 0, b"filter.bad=name.clean\ncat\x00", b"", 25),
            ):
                t_bad = GitNetDeltaTracker(repo, run_dir=base / "run_bad_flt")
                t_bad.capture_pre()
                r_bad = t_bad.finalize()
            self.assertEqual(r_bad["status"], "unsupported")
            self.assertIsNone(r_bad["patch_path"])

    def test_timeout_kills_descendant_holding_stdout_pipe(self) -> None:
        if sys.platform == "win32":
            self.skipTest("POSIX process-group descendant test")
        import time

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            _init_repo(repo)
            # Parent git alias spawns a sleeping descendant inheriting stdout and exits 0 immediately.
            start = time.monotonic()
            outcome, _, _, _, _ = _run_git_bounded_bytes(
                repo,
                ["-c", "alias.hang=!sh -c '(sleep 30) & exit 0'", "hang"],
                max_bytes=1024 * 1024,
                timeout=0.35,
            )
            elapsed = time.monotonic() - start
            self.assertEqual(outcome, "timeout")
            self.assertLess(elapsed, 4.0, "Descendant holding stdout must be killed with process group")

    def test_historical_pre_head_is_honored_over_moving_head(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            _init_repo(repo)
            head1 = _git(repo, ["rev-parse", "HEAD"]).stdout.strip()

            # Advance HEAD before capture_pre runs (clean working tree at head2)
            (repo / "v2.txt").write_text("from commit 2\n", encoding="utf-8")
            _git(repo, ["add", "v2.txt"])
            _git(repo, ["commit", "-m", "commit 2"])
            head2 = _git(repo, ["rev-parse", "HEAD"]).stdout.strip()
            self.assertNotEqual(head1, head2)

            run_dir = base / "run_hist"
            tracker = GitNetDeltaTracker(repo, run_dir=run_dir, pre_head=head1)
            tracker.capture_pre()
            (repo / "worker.txt").write_text("worker change\n", encoding="utf-8")
            res = tracker.finalize()

            self.assertEqual(res["status"], "ok")
            self.assertTrue(res["head_changed"])
            self.assertEqual(res["pre_head"], head1)
            self.assertEqual(res["post_head"], head2)
            self.assertEqual(sorted(res["changed_paths"]), ["v2.txt", "worker.txt"])

            # Historical pre_head with in-repo excluded run_dir (clean tree) must still honor head1
            (repo / "worker.txt").unlink()
            in_repo_run = repo / ".runs" / "hist_excl"
            in_repo_run.mkdir(parents=True)
            t_excl = GitNetDeltaTracker(repo, run_dir=in_repo_run, pre_head=head1)
            t_excl.capture_pre()
            (in_repo_run / "events.jsonl").write_text("{}\n", encoding="utf-8")
            res_excl = t_excl.finalize()
            self.assertEqual(res_excl["status"], "ok")
            self.assertEqual(res_excl["changed_paths"], ["v2.txt"])

            # Historical pre_head on an already-dirty tree is ambiguous -> fail open as unsupported
            (repo / "dirty_after_head2.txt").write_text("ambiguous\n", encoding="utf-8")
            t_dirty = GitNetDeltaTracker(repo, run_dir=base / "run_hist_dirty", pre_head=head1)
            t_dirty.capture_pre()
            res_dirty = t_dirty.finalize()
            self.assertEqual(res_dirty["status"], "unsupported")
            self.assertIsNone(res_dirty["patch_path"])

    def test_patch_output_io_error_never_publishes_partial_patch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            _init_repo(repo)
            out_file = base / "partial.patch"

            class _FailingWriteFile:
                def write(self, data: bytes) -> int:
                    raise OSError("simulated ENOSPC during write")

                def close(self) -> None:
                    pass

            with mock.patch.object(Path, "open", return_value=_FailingWriteFile()):
                outcome, _, _, err_bytes, _ = _run_git_bounded_bytes(
                    repo,
                    ["rev-parse", "HEAD"],
                    max_bytes=4096,
                    timeout=5.0,
                    output_file=out_file,
                )
            self.assertEqual(outcome, "error")
            self.assertIn(b"ENOSPC", err_bytes)
            self.assertFalse(out_file.exists())

            class _FailingCloseFile:
                def write(self, data: bytes) -> int:
                    return len(data)

                def close(self) -> None:
                    raise OSError("simulated ENOSPC on close")

            with mock.patch.object(Path, "open", return_value=_FailingCloseFile()):
                outcome2, _, _, err_bytes2, _ = _run_git_bounded_bytes(
                    repo,
                    ["rev-parse", "HEAD"],
                    max_bytes=4096,
                    timeout=5.0,
                    output_file=out_file,
                )
            self.assertEqual(outcome2, "error")
            self.assertIn(b"close", err_bytes2)
            self.assertFalse(out_file.exists())

    def test_patch_publication_failure_cleans_temp_patch_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            run_dir = base / "run_pub_fail"
            _init_repo(repo)
            # Pre-create a directory at net-delta.patch so os.replace raises IsADirectoryError/OSError
            (run_dir / NET_DELTA_PATCH_FILENAME).mkdir(parents=True)

            tracker = GitNetDeltaTracker(repo, run_dir=run_dir)
            tracker.capture_pre()
            (repo / "a.txt").write_text("edited\nline2\nline3\n", encoding="utf-8")
            res = tracker.finalize()

            self.assertEqual(res["status"], "error")
            self.assertIsNone(res["patch_path"])
            self.assertEqual(list(run_dir.glob("*.tmp.*")), [])

    def test_non_utf8_filename_byte_matching_and_json_serialization(self) -> None:
        raw_name = b"bad\x80name.txt"
        porcelain = b"?? " + raw_name + b"\x00"
        name_status = b"A\x00" + raw_name + b"\x00"

        parsed_st = _parse_porcelain_z(porcelain)
        self.assertEqual(parsed_st, [("??", raw_name)])
        untracked_set = {p.rstrip(b"/") for xy, p in parsed_st if xy == "??"}

        added, modified, deleted, raw_paths = _parse_name_status_z(name_status)
        self.assertEqual((added, modified, deleted), (1, 0, 0))
        self.assertEqual(raw_paths, [raw_name])
        untracked_added = sum(1 for p in raw_paths if p in untracked_set)
        self.assertEqual(untracked_added, 1)

        # JSON serialization of replacement-decoded paths must succeed in strict UTF-8
        display_paths = [p.decode("utf-8", errors="replace") for p in raw_paths]
        encoded = json.dumps({"changed_paths": display_paths}, ensure_ascii=False).encode("utf-8")
        self.assertIn(b"bad", encoded)

    def test_timer_callback_after_completion_does_not_misclassify_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            _init_repo(repo)
            captured_timers: list[object] = []

            class _ManualTimer:
                def __init__(self, interval, fn):
                    self.interval = interval
                    self.fn = fn
                    self.daemon = False
                    self.cancelled = False
                    captured_timers.append(self)

                def start(self) -> None:
                    pass

                def cancel(self) -> None:
                    # Simulate a late timer callback firing right as cancel() runs after io_finished=True
                    self.cancelled = True
                    self.fn()

            with mock.patch("pair_core.git_ops.threading.Timer", _ManualTimer):
                outcome, rc, out, _, _ = _run_git_bounded_bytes(
                    repo,
                    ["rev-parse", "HEAD"],
                    max_bytes=4096,
                    timeout=5.0,
                )
            self.assertEqual(len(captured_timers), 1)
            self.assertEqual(outcome, "ok")
            self.assertEqual(rc, 0)
            self.assertTrue(len(out.strip()) in (40, 64))


class TestProviderNetDeltaIntegration(unittest.TestCase):
    def _run_capture(self, fn, argv: list[str]) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            rc = fn(argv)
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def test_codex_provider_dirty_write_and_readonly_skip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            _init_repo(repo)
            (repo / "a.txt").write_text("PRE_USER\nline2\nline3\n", encoding="utf-8")
            (repo / "user_dirty.txt").write_text("keep separate\n", encoding="utf-8")

            fake_codex = _make_executable(
                base / "fake_codex.py",
                """#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
cwd = Path(args[args.index("-C") + 1])
out_path = Path(args[args.index("-o") + 1])
mode = args[args.index("-s") + 1]
sys.stdin.read()
if mode != "read-only":
    (cwd / "a.txt").write_text("PRE_USER\\nline2\\nCODEX_EDIT\\n", encoding="utf-8")
    (cwd / "codex_new.txt").write_text("from codex\\n", encoding="utf-8")
out_path.write_text("Done by fake codex\\n", encoding="utf-8")
print(json.dumps({"type": "thread.started", "thread_id": "11111111-1111-4111-8111-111111111111"}), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}}), flush=True)
""",
            )
            runs_root = base / "codex_runs"
            env = _clean_provider_env()
            with mock.patch.dict(os.environ, env, clear=True):
                rc, out, err = self._run_capture(
                    codex_adapter.main,
                    [
                        "start",
                        "--cwd",
                        str(repo),
                        "--prompt",
                        "edit files",
                        "--codex-bin",
                        str(fake_codex),
                        "--runs-root",
                        str(runs_root),
                        "--no-preflight",
                        "--progress",
                        "off",
                    ],
                )
                self.assertEqual(rc, 0, err)
                self.assertIn("net_delta_patch:", out)
                self.assertIn("scope: pre-run..post-run", out)
                self.assertIn("pre-existing uncommitted changes excluded from run delta", out)

                run_dirs = [p for p in runs_root.iterdir() if p.is_dir()]
                self.assertEqual(len(run_dirs), 1)
                meta = json.loads((run_dirs[0] / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(meta["net_delta"]["status"], "ok")
                self.assertEqual(sorted(meta["net_delta"]["changed_paths"]), ["a.txt", "codex_new.txt"])
                self.assertTrue(meta["diff_summary"]["has_changes"])
                patch_text = Path(meta["net_delta"]["patch_path"]).read_text(encoding="utf-8")
                self.assertIn("+CODEX_EDIT", patch_text)
                self.assertNotIn("user_dirty.txt", patch_text)

                # Verify `status --json` surfaces `net_delta_patch`
                rc_st, out_st, _ = self._run_capture(
                    codex_adapter.main,
                    ["status", "--run-dir", str(run_dirs[0]), "--json"],
                )
                self.assertEqual(rc_st, 0)
                st_payload = json.loads(out_st)
                self.assertEqual(st_payload["net_delta_patch"], meta["net_delta"]["patch_path"])

                # Read-only non-worktree must NOT attempt net_delta
                ro_dir = base / "codex_ro"
                rc_ro, out_ro, err_ro = self._run_capture(
                    codex_adapter.main,
                    [
                        "start",
                        "--cwd",
                        str(repo),
                        "--mode",
                        "read-only",
                        "--prompt",
                        "review only",
                        "--codex-bin",
                        str(fake_codex),
                        "--run-dir",
                        str(ro_dir),
                        "--no-preflight",
                        "--progress",
                        "off",
                    ],
                )
                self.assertEqual(rc_ro, 0, err_ro)
                meta_ro = json.loads((ro_dir / "meta.json").read_text(encoding="utf-8"))
                self.assertIsNone(meta_ro["net_delta"])
                self.assertFalse((ro_dir / NET_DELTA_PATCH_FILENAME).exists())
                self.assertNotIn("net_delta_patch:", out_ro)

    def test_claude_provider_dirty_write_and_readonly_skip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            _init_repo(repo)
            (repo / "user_dirty.txt").write_text("user pre-existing\n", encoding="utf-8")

            fake_claude = _make_executable(
                base / "fake_claude.py",
                """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
sys.stdin.read()
if "--permission-mode" in args and args[args.index("--permission-mode") + 1] != "dontAsk":
    (Path.cwd() / "claude_new.txt").write_text("from claude\\n", encoding="utf-8")
print(json.dumps({"type": "system", "subtype": "init", "session_id": "22222222-2222-4222-8222-222222222222", "model": "claude-sonnet"}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "Done by fake claude", "session_id": "22222222-2222-4222-8222-222222222222"}), flush=True)
""",
            )
            run_dir = base / "claude_write"
            ro_dir = base / "claude_ro"
            env = _clean_provider_env()
            with mock.patch.dict(os.environ, env, clear=True):
                rc, out, err = self._run_capture(
                    claude_adapter.main,
                    [
                        "start",
                        "--cwd",
                        str(repo),
                        "--prompt",
                        "add file",
                        "--claude-bin",
                        str(fake_claude),
                        "--run-dir",
                        str(run_dir),
                        "--no-preflight",
                        "--no-sandbox",
                        "--progress",
                        "off",
                    ],
                )
                self.assertEqual(rc, 0, err)
                self.assertIn("net_delta_patch:", out)
                self.assertIn("scope: pre-run..post-run", out)
                meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(meta["net_delta"]["status"], "ok")
                self.assertEqual(meta["net_delta"]["changed_paths"], ["claude_new.txt"])
                self.assertNotIn("user_dirty.txt", Path(meta["net_delta"]["patch_path"]).read_text(encoding="utf-8"))

                rc_ro, _, err_ro = self._run_capture(
                    claude_adapter.main,
                    [
                        "start",
                        "--cwd",
                        str(repo),
                        "--mode",
                        "read-only",
                        "--prompt",
                        "inspect",
                        "--claude-bin",
                        str(fake_claude),
                        "--run-dir",
                        str(ro_dir),
                        "--no-preflight",
                        "--no-sandbox",
                        "--progress",
                        "off",
                    ],
                )
                self.assertEqual(rc_ro, 0, err_ro)
                meta_ro = json.loads((ro_dir / "meta.json").read_text(encoding="utf-8"))
                self.assertIsNone(meta_ro["net_delta"])
                self.assertFalse((ro_dir / NET_DELTA_PATCH_FILENAME).exists())

    def test_agy_provider_dirty_write_and_readonly_skip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            _init_repo(repo)
            (repo / "user_dirty.txt").write_text("user pre-existing\n", encoding="utf-8")

            fake_agy = _make_executable(
                base / "fake_agy.py",
                """#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
settings_path = Path(args[args.index("--settings") + 1])
settings = json.loads(settings_path.read_text(encoding="utf-8"))
if settings.get("agentMode") == "accept-edits":
    (Path.cwd() / "agy_new.txt").write_text("from agy\\n", encoding="utf-8")
print(json.dumps({"type": "init", "conversationId": "33333333-3333-4333-8333-333333333333", "model": "gemini-test"}), flush=True)
print(json.dumps({"type": "result", "status": "SUCCESS", "result": "Done by fake agy"}), flush=True)
""",
            )
            run_dir = base / "agy_write"
            ro_dir = base / "agy_ro"
            env = _clean_provider_env()
            with mock.patch.dict(os.environ, env, clear=True):
                rc, out, err = self._run_capture(
                    agy_adapter.main,
                    [
                        "start",
                        "--cwd",
                        str(repo),
                        "--prompt",
                        "add file",
                        "--agy-bin",
                        str(fake_agy),
                        "--run-dir",
                        str(run_dir),
                        "--no-preflight",
                        "--no-sandbox",
                        "--progress",
                        "off",
                    ],
                )
                self.assertEqual(rc, 0, err)
                self.assertIn("net_delta_patch:", out)
                self.assertIn("scope: pre-run..post-run", out)
                meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(meta["net_delta"]["status"], "ok")
                self.assertEqual(meta["net_delta"]["changed_paths"], ["agy_new.txt"])
                self.assertTrue(meta["git_diff_summary"]["has_changes"])
                self.assertNotIn("user_dirty.txt", Path(meta["net_delta"]["patch_path"]).read_text(encoding="utf-8"))

                rc_ro, _, err_ro = self._run_capture(
                    agy_adapter.main,
                    [
                        "start",
                        "--cwd",
                        str(repo),
                        "--mode",
                        "read-only",
                        "--prompt",
                        "inspect",
                        "--agy-bin",
                        str(fake_agy),
                        "--run-dir",
                        str(ro_dir),
                        "--no-preflight",
                        "--no-sandbox",
                        "--progress",
                        "off",
                    ],
                )
                self.assertEqual(rc_ro, 0, err_ro)
                meta_ro = json.loads((ro_dir / "meta.json").read_text(encoding="utf-8"))
                self.assertIsNone(meta_ro["net_delta"])
                self.assertFalse((ro_dir / NET_DELTA_PATCH_FILENAME).exists())

    def test_post_run_keyboard_interrupt_still_cleans_tracker_tmp_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            _init_repo(repo)
            (repo / "a.txt").write_text("dirty\nline2\nline3\n", encoding="utf-8")

            fake_codex = _make_executable(
                base / "fake_codex.py",
                """#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
out_path = Path(args[args.index("-o") + 1])
sys.stdin.read()
out_path.write_text("ok\\n", encoding="utf-8")
print(json.dumps({"type": "thread.started", "thread_id": "44444444-4444-4444-8444-444444444444"}), flush=True)
print(json.dumps({"type": "turn.completed"}), flush=True)
""",
            )
            created_tmp_dirs: list[Path] = []
            orig_capture_pre = GitNetDeltaTracker.capture_pre

            def _spy_capture_pre(self_tracker: GitNetDeltaTracker) -> None:
                orig_capture_pre(self_tracker)
                if self_tracker._tmp_dir is not None:
                    created_tmp_dirs.append(self_tracker._tmp_dir)

            env = _clean_provider_env()
            with mock.patch.dict(os.environ, env, clear=True):
                with mock.patch.object(GitNetDeltaTracker, "capture_pre", _spy_capture_pre):
                    with mock.patch("providers.codex.runner.tail_text", side_effect=KeyboardInterrupt):
                        with self.assertRaises(KeyboardInterrupt):
                            self._run_capture(
                                codex_adapter.main,
                                [
                                    "start",
                                    "--cwd",
                                    str(repo),
                                    "--prompt",
                                    "test interrupt",
                                    "--codex-bin",
                                    str(fake_codex),
                                    "--run-dir",
                                    str(base / "run_ki"),
                                    "--no-preflight",
                                    "--progress",
                                    "off",
                                ],
                            )
            self.assertEqual(len(created_tmp_dirs), 1)
            self.assertFalse(created_tmp_dirs[0].exists(), "Tracker temp dir must be cleaned up on post-run KeyboardInterrupt")


if __name__ == "__main__":
    unittest.main()
