"""Antigravity CLI (`agy`) sequential NDJSON `stream` backend (`--input-format stream-json`)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from .print_backend import build_command, run_agy_process


def run_stream_backend(
    args: argparse.Namespace,
    agy_bin: str,
    cwd: Path,
    prompt_text: str,
    run_dir: Path,
    events_path: Path,
    stderr_path: Path,
    report_path: Path,
    live_path: Path,
    *,
    effective_settings_path: Path | None = None,
    schema_path: Path | None = None,
    child_env: dict[str, str] | None = None,
    live_extra: dict[str, Any] | None = None,
    entrypoint: Path | None = None,
    prefix_args: tuple[str, ...] = (),
) -> tuple[list[str], dict[str, Any]]:
    """Run `agy --input-format stream-json --output-format stream-json` for stdin prompt delivery & live interrupt."""
    cmd = build_command(
        args,
        agy_bin,
        cwd,
        prompt_text=prompt_text,
        effective_settings_path=effective_settings_path,
        schema_path=schema_path,
        use_stream_stdin=True,
    )
    state = run_agy_process(
        args,
        cmd,
        cwd,
        prompt_text,
        run_dir,
        events_path,
        stderr_path,
        report_path,
        live_path,
        use_stream_stdin=True,
        child_env=child_env,
        live_extra=live_extra,
        entrypoint=entrypoint,
        prefix_args=prefix_args,
    )
    return cmd, state
