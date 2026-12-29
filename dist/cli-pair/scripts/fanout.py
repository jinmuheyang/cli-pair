"""Unified read-only multi-provider parallel fan-out (`cli_pair.py fanout`) and fanout ops.

Lives exclusively under `orchestrator/cli_pair/` so standalone single-provider bundles
(`codex-pair`, `claude-pair`, `agy-pair`) remain completely free of multi-provider baggage.
"""

from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import math
import os
import posixpath
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO

from pair_core.common import (
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_MAX_INLINE_BYTES,
    DEFAULT_TIMEOUT_SECONDS,
    SUPPORTED_PROVIDERS,
    _dir_size_bytes,
    _format_bytes,
    _format_command_for_display,
    _is_run_dir,
    _one_line,
    _pid_alive,
    _popen_process_group_kwargs,
    _read_json_safe,
    _run_sort_key,
    _run_started_timestamp,
    _signal_process_group_interrupt,
    _force_kill_process_group,
    _write_json_atomic,
    check_recursion_guard,
    detect_host_provider,
    find_non_empty_legacy_root,
    load_prompt,
    resolve_images,
    resolve_provider_runs_root,
    tail_text,
    truncate_utf8_bytes,
)
from pair_core.contract import ExitCode
from pair_core.git_ops import git_repo_root
from pair_core.ops import (
    ProviderOpsConfig,
    _emit_legacy_hint_if_present,
    _format_run_line,
    _prune_single_root,
    collect_run_summary,
)
from pair_core.log_format import (
    format_log_line,
    parse_log_line,
    sanitize_for_stream,
    strip_terminal_controls,
    supports_color,
    supports_unicode,
    write_line_safe,
)
from pair_core.progress import (
    DEFAULT_ACTIVITY_INTERVAL_SECONDS,
    DEFAULT_HEARTBEAT_SECONDS,
    DEFAULT_LINE_MAX_CHARS,
    DEFAULT_POLL_INTERVAL_SECONDS,
    DEFAULT_REASONING_INTERVAL_SECONDS,
    _clip_line_to_utf8_bytes,
    _short_path,
    classify_compact_event_tagged,
    redact_preview_text,
    resolve_progress_mode,
)
from pair_core.watch import format_watch_command

FANOUT_RUNS_NAMESPACE = "fanout"
DEFAULT_PROGRESS_COMPACT_MAX_BYTES = 4800
DEFAULT_PROGRESS_FULL_MAX_BYTES = 8192
DEFAULT_LOCATION_TOLERANCE = 3
DEFAULT_SIGNAL_GRACE_SECONDS = 5.0
BUDGET_SUPPORTED_PROVIDERS: frozenset[str] = frozenset({"claude"})
_SEVERITY_RANK: dict[str, int] = {
    "critical": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
}
_WS_RE = re.compile(r"\s+")


def resolve_fanout_runs_root(
    explicit: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve the fanout runs root following the canonical 5-level precedence."""
    return resolve_provider_runs_root(FANOUT_RUNS_NAMESPACE, explicit=explicit, env=env)


def _format_duration_short(seconds: float) -> str:
    secs = max(0.0, float(seconds))
    if secs < 60.0:
        return f"{secs:.1f}s"
    mins, rem = divmod(int(secs), 60)
    if mins < 60:
        return f"{mins}m{rem:02d}s"
    hours, mins = divmod(mins, 60)
    return f"{hours}h{mins:02d}m{rem:02d}s"


def _write_text_utf8_lf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _parse_provider_kv_overrides(
    raw_items: list[str],
    *,
    flag_name: str,
    known_providers: tuple[str, ...],
    allowed_providers: frozenset[str] | None = None,
    parse_positive_float: bool = False,
) -> dict[str, Any]:
    """Parse repeatable `--provider-* <provider>=<value>` overrides strictly (no duplicates/unknowns)."""
    result: dict[str, Any] = {}
    known_set = set(known_providers)
    for raw in raw_items or []:
        if "=" not in raw:
            raise ValueError(f"{flag_name} expects '<provider>=<value>', got {raw!r}.")
        prov_raw, val_raw = raw.split("=", 1)
        prov = prov_raw.strip().lower()
        val = val_raw.strip()
        if not prov or prov not in known_set:
            raise ValueError(
                f"{flag_name} received unknown provider {prov_raw!r}. "
                f"Expected one of: {', '.join(known_providers)}."
            )
        if allowed_providers is not None and prov not in allowed_providers:
            raise ValueError(
                f"{flag_name} is not supported for provider {prov!r} "
                f"(supported: {', '.join(sorted(allowed_providers))})."
            )
        if not val:
            raise ValueError(f"{flag_name} requires a non-empty value for provider {prov!r}.")
        if prov in result:
            raise ValueError(f"Duplicate {flag_name} override for provider {prov!r}.")
        if parse_positive_float:
            try:
                num = float(val)
            except ValueError as exc:
                raise ValueError(f"{flag_name} value for {prov!r} must be a positive number: {val!r}") from exc
            if not math.isfinite(num) or num <= 0:
                raise ValueError(f"{flag_name} value for {prov!r} must be > 0, got {val!r}.")
            result[prov] = num
        else:
            result[prov] = val
    return result


def resolve_fanout_providers(
    raw_providers: str,
    provider_adapters: Mapping[str, Any],
    *,
    allow_nested: bool = False,
    env: Mapping[str, str] | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Resolve and validate target providers for fanout (`auto` or explicit comma-separated list).

    Returns `(selected_providers, resolution_meta)` and raises `ValueError` or `RuntimeError`
    when fewer than 2 valid peer providers are available or recursion guard blocks a target.
    """
    source = os.environ if env is None else env
    canonical = tuple(p for p in SUPPORTED_PROVIDERS if p in provider_adapters)
    raw = str(raw_providers or "auto").strip()
    if not raw:
        raise ValueError("--providers must be 'auto' or a comma-separated list of 2-3 providers.")

    detected_host = detect_host_provider(source)
    raw_stack = str(source.get("PAIR_CALL_STACK") or "").strip()
    stack_entries = [entry.strip().lower() for entry in raw_stack.split(":") if entry.strip()]

    discovered_bins: dict[str, str | None] = {}
    for prov in canonical:
        doc_cfg = provider_adapters[prov].get_doctor_config()
        env_bin = str(source.get(f"{prov.upper()}_BIN") or "").strip() or None
        try:
            discovered_bins[prov] = doc_cfg.find_bin(env_bin)
        except FileNotFoundError:
            discovered_bins[prov] = None

    is_auto = raw.lower() == "auto"
    excluded: list[str] = []
    missing_bins: list[str] = []
    selected: list[str] = []

    if is_auto:
        # `auto` never includes the current host or active call-stack providers.
        exclude_set: set[str] = set(stack_entries)
        if detected_host:
            exclude_set.add(detected_host)
        for prov in canonical:
            if prov in exclude_set:
                excluded.append(prov)
                continue
            if discovered_bins.get(prov):
                selected.append(prov)
            else:
                missing_bins.append(prov)
        if len(selected) < 2:
            parts = [f"fanout --providers auto requires at least 2 available peer providers (found {len(selected)}"]
            if selected:
                parts.append(f": {', '.join(selected)}")
            parts.append(").")
            if excluded:
                parts.append(
                    f" Excluded host/stack: {', '.join(excluded)} "
                    "(pass an explicit --providers list with --allow-nested to include the host)."
                )
            if missing_bins:
                parts.append(f" Not installed on PATH/defaults: {', '.join(missing_bins)}.")
            if len(selected) == 1:
                parts.append(f" Use `cli_pair.py {selected[0]} start` for single-provider runs.")
            raise ValueError("".join(parts))
    else:
        tokens = [tok.strip().lower() for tok in raw.split(",")]
        if any(not tok for tok in tokens):
            raise ValueError(f"Invalid --providers list {raw!r}: contains empty entry.")
        seen: set[str] = set()
        for tok in tokens:
            if tok not in provider_adapters:
                raise ValueError(
                    f"Unknown provider {tok!r} in --providers. Expected subset of: {', '.join(canonical)}."
                )
            if tok in seen:
                raise ValueError(f"Duplicate provider {tok!r} in --providers.")
            seen.add(tok)
            selected.append(tok)
        if len(selected) < 2:
            raise ValueError(
                f"fanout requires at least 2 distinct providers (got {selected[0]!r}). "
                f"Use `cli_pair.py {selected[0]} start` for single-provider runs."
            )
        missing_selected = [prov for prov in selected if not discovered_bins.get(prov)]
        if missing_selected:
            raise ValueError(
                f"Requested fanout provider binary not found: {', '.join(missing_selected)}. "
                "Run `cli_pair.py doctor` to inspect installed CLIs."
            )

    # Fail-fast recursion guard preflight using the ORIGINAL unmodified environment
    # (never chained/mutated across sibling targets).
    for prov in selected:
        check_recursion_guard(prov, allow_nested=allow_nested, env=source)

    return selected, {
        "mode": "auto" if is_auto else "explicit",
        "detected_host": detected_host,
        "excluded_host_or_stack": excluded,
        "missing_bins": missing_bins,
        "resolved_bins": {p: discovered_bins[p] for p in selected},
    }


def allocate_inline_report_budgets(
    providers: list[str],
    report_byte_lengths: Mapping[str, int],
    total_budget: int,
) -> dict[str, int]:
    """Fairly allocate a global UTF-8 inline report byte budget via water-filling.

    Guarantees `sum(allocated.values()) <= max(0, total_budget)` while letting shorter
    reports stay untruncated and redistributing unused slack to longer reports.
    """
    budget = max(0, int(total_budget))
    allocated: dict[str, int] = {p: 0 for p in providers}
    if not providers or budget == 0:
        return allocated

    # Deterministic tie-breaking order (canonical first, then input order)
    canonical_rank = {p: idx for idx, p in enumerate(SUPPORTED_PROVIDERS)}
    undecided = sorted(providers, key=lambda p: (canonical_rank.get(p, 999), providers.index(p)))
    remaining = budget

    while undecided and remaining > 0:
        n = len(undecided)
        base = remaining // n
        rem = remaining % n
        shares = {p: base + (1 if idx < rem else 0) for idx, p in enumerate(undecided)}

        settled = [p for p in undecided if int(report_byte_lengths.get(p, 0)) <= shares[p]]
        if not settled:
            for p in undecided:
                allocated[p] = shares[p]
            break

        for p in settled:
            need = max(0, int(report_byte_lengths.get(p, 0)))
            allocated[p] = need
            remaining -= need
        undecided = [p for p in undecided if p not in set(settled)]

    return allocated


_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):/(.*)$")


def _normalize_posix_like_path(raw: str) -> tuple[str, bool, bool]:
    """Normalize slashes and dot segments platform-independently.

    Returns `(norm_path, is_abs, is_windows_style)`.
    """
    s = str(raw or "").strip().replace("\\", "/")
    if not s:
        return "", False, False
    m = _WIN_DRIVE_RE.match(s)
    if m:
        drive = m.group(1).lower()
        rest = posixpath.normpath("/" + m.group(2))
        return f"{drive}:{rest}", True, True
    if s.startswith("//"):
        tail = s.lstrip("/")
        norm_tail = posixpath.normpath("/" + tail).lstrip("/")
        return f"//{norm_tail}", True, True
    if s.startswith("/"):
        return posixpath.normpath(s), True, False
    norm = posixpath.normpath(s)
    if norm == ".":
        return "", False, False
    while norm.startswith("./"):
        norm = norm[2:]
    return norm, False, False


def _strip_root_prefix(path_norm: str, root_norm: str, *, case_insensitive: bool) -> str | None:
    if not path_norm or not root_norm:
        return None
    root_clean = root_norm.rstrip("/")
    p_cmp = path_norm.casefold() if case_insensitive else path_norm
    r_cmp = root_clean.casefold() if case_insensitive else root_clean
    if p_cmp == r_cmp:
        return ""
    prefix = r_cmp + "/"
    if p_cmp.startswith(prefix):
        return path_norm[len(root_clean) + 1 :]
    return None


def _normalize_finding_file(raw_file: str, *, cwd: Path, repo_root: Path | None) -> str:
    norm, is_abs, is_win_style = _normalize_posix_like_path(raw_file)
    if not norm:
        return ""
    if is_abs:
        # Compare against both repo_root and cwd (normalizing host paths the same way)
        bases: list[Path] = []
        if repo_root is not None:
            bases.append(repo_root)
        bases.append(cwd)
        ci = is_win_style or sys.platform in ("win32", "darwin")
        for base in bases:
            try:
                base_str = str(base.resolve())
            except OSError:
                base_str = str(base)
            base_norm, _, _ = _normalize_posix_like_path(base_str)
            rel = _strip_root_prefix(norm, base_norm, case_insensitive=ci)
            if rel is not None:
                return rel
            # Also try unresolved base path in case symlinked cwd matches receipt path
            raw_base_norm, _, _ = _normalize_posix_like_path(str(base))
            rel2 = _strip_root_prefix(norm, raw_base_norm, case_insensitive=ci)
            if rel2 is not None:
                return rel2
        return norm
    return norm


def _normalize_title(title: str) -> str:
    return _WS_RE.sub(" ", str(title or "").strip()).casefold()


def _finding_interval(finding: Mapping[str, Any]) -> tuple[int | None, int | None]:
    raw_line = finding.get("line")
    raw_end = finding.get("end_line")
    line = raw_line if isinstance(raw_line, int) and not isinstance(raw_line, bool) and raw_line >= 1 else None
    end_line = (
        raw_end if isinstance(raw_end, int) and not isinstance(raw_end, bool) and raw_end >= 1 else None
    )
    if line is None:
        return None, None
    if end_line is None or end_line < line:
        return line, line
    return line, end_line


def _intervals_close(
    a_start: int,
    a_end: int,
    b_start: int,
    b_end: int,
    tolerance: int,
) -> int | None:
    """Return non-negative line gap if intervals overlap or are within `tolerance`, else None."""
    if b_start <= a_end and b_end >= a_start:
        return 0
    gap = min(abs(b_start - a_end), abs(a_start - b_end))
    return gap if gap <= tolerance else None


def build_review_comparison(
    providers: list[str],
    member_results: Mapping[str, Mapping[str, Any]],
    *,
    cwd: Path,
    line_tolerance: int = DEFAULT_LOCATION_TOLERANCE,
) -> dict[str, Any]:
    """Deterministically compare validated `--receipt review` payloads across providers (zero LLM tokens).

    Uses non-chaining anchor-based location-overlap clustering (`±3` lines default) so two models
    flagging the same code region are surfaced side by side without claiming semantic equivalence.
    """
    repo_root = git_repo_root(cwd)
    valid_receipts: list[str] = []
    invalid_receipts: list[str] = []
    verdicts: dict[str, str] = {}
    checked_files_by_provider: dict[str, list[str]] = {}
    checked_files_union: set[str] = set()
    residual_risks: list[dict[str, str]] = []
    grounding_warnings: list[dict[str, Any]] = []
    normalized_findings: list[dict[str, Any]] = []

    prov_order = {p: idx for idx, p in enumerate(providers)}

    for prov in providers:
        res = member_results.get(prov) or {}
        receipt = res.get("receipt")
        if res.get("receipt_valid") is True and isinstance(receipt, dict):
            valid_receipts.append(prov)
            verdict = str(receipt.get("verdict") or "")
            if verdict:
                verdicts[prov] = verdict

            raw_checked = receipt.get("checked_files")
            prov_checked: list[str] = []
            if isinstance(raw_checked, list):
                for item in raw_checked:
                    norm = _normalize_finding_file(str(item), cwd=cwd, repo_root=repo_root)
                    if norm and norm not in prov_checked:
                        prov_checked.append(norm)
                        checked_files_union.add(norm)
            checked_files_by_provider[prov] = prov_checked

            raw_risks = receipt.get("residual_risks")
            if isinstance(raw_risks, list):
                for risk in raw_risks:
                    rtxt = str(risk).strip()
                    if rtxt:
                        residual_risks.append({"provider": prov, "risk": rtxt})

            grounding = res.get("grounding")
            if isinstance(grounding, dict) and isinstance(grounding.get("warnings"), list):
                for warn in grounding["warnings"]:
                    grounding_warnings.append({"provider": prov, "warning": str(warn)})

            raw_findings = receipt.get("findings")
            if isinstance(raw_findings, list):
                for idx, item in enumerate(raw_findings):
                    if not isinstance(item, dict):
                        continue
                    norm_file = _normalize_finding_file(
                        str(item.get("file") or ""),
                        cwd=cwd,
                        repo_root=repo_root,
                    )
                    start_line, end_line = _finding_interval(item)
                    normalized_findings.append(
                        {
                            "provider": prov,
                            "id": str(item.get("id") or f"{prov}-{idx + 1}"),
                            "severity": str(item.get("severity") or "low").lower(),
                            "confidence": str(item.get("confidence") or "low").lower(),
                            "category": str(item.get("category") or "").strip(),
                            "file": norm_file,
                            "raw_file": str(item.get("file") or ""),
                            "line": start_line,
                            "end_line": end_line,
                            "title": str(item.get("title") or "").strip(),
                            "evidence": str(item.get("evidence") or "").strip(),
                            "impact": str(item.get("impact") or "").strip(),
                            "suggested_fix": str(item.get("suggested_fix") or "").strip(),
                        }
                    )
        else:
            invalid_receipts.append(prov)

    # Conservative verdict rule: unanimous only when ALL selected providers yielded valid receipts
    # and all verdicts match; never majority-vote `approve`.
    unique_verdicts = set(verdicts.values())
    if not invalid_receipts and len(valid_receipts) >= 2 and len(unique_verdicts) == 1:
        consensus_verdict = next(iter(unique_verdicts))
    else:
        consensus_verdict = "needs_discussion"

    # Group findings per normalized file without transitive chaining drift
    by_file_lined: dict[str, list[dict[str, Any]]] = {}
    by_file_level: dict[str, list[dict[str, Any]]] = {}
    for f in normalized_findings:
        fkey = f["file"].casefold() if sys.platform in ("win32", "darwin") else f["file"]
        if f["line"] is None:
            by_file_level.setdefault(fkey, []).append(f)
        else:
            by_file_lined.setdefault(fkey, []).append(f)

    raw_clusters: list[dict[str, Any]] = []

    for _fkey, items in sorted(by_file_lined.items()):
        items.sort(
            key=lambda x: (
                int(x["line"]),
                int(x["end_line"]),
                prov_order.get(x["provider"], 999),
                x["id"],
            )
        )
        file_clusters: list[dict[str, Any]] = []
        for item in items:
            best_idx: int | None = None
            best_gap: int | None = None
            for idx, cl in enumerate(file_clusters):
                gap = _intervals_close(
                    cl["anchor_start"],
                    cl["anchor_end"],
                    int(item["line"]),
                    int(item["end_line"]),
                    line_tolerance,
                )
                if gap is not None and (best_gap is None or gap < best_gap):
                    best_gap = gap
                    best_idx = idx
            if best_idx is None:
                file_clusters.append(
                    {
                        "file": item["file"],
                        "anchor_start": int(item["line"]),
                        "anchor_end": int(item["end_line"]),
                        "span_start": int(item["line"]),
                        "span_end": int(item["end_line"]),
                        "match_basis": "location_overlap",
                        "members": [item],
                    }
                )
            else:
                cl = file_clusters[best_idx]
                cl["members"].append(item)
                cl["span_start"] = min(cl["span_start"], int(item["line"]))
                cl["span_end"] = max(cl["span_end"], int(item["end_line"]))
        raw_clusters.extend(file_clusters)

    for _fkey, items in sorted(by_file_level.items()):
        # Sub-cluster file-level findings by `(category, normalized_title)` so unrelated
        # `line=None` notes in the same file never falsely inflate `multi_provider_clusters`.
        subgroups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for item in items:
            skey = (item["category"].casefold(), _normalize_title(item["title"]))
            subgroups.setdefault(skey, []).append(item)
        for _skey, sub_items in sorted(subgroups.items()):
            sub_items.sort(key=lambda x: (prov_order.get(x["provider"], 999), x["id"]))
            raw_clusters.append(
                {
                    "file": sub_items[0]["file"],
                    "anchor_start": None,
                    "anchor_end": None,
                    "span_start": None,
                    "span_end": None,
                    "match_basis": "file_level",
                    "members": sub_items,
                }
            )

    formatted_clusters: list[dict[str, Any]] = []
    for cl in raw_clusters:
        members: list[dict[str, Any]] = cl["members"]
        distinct_provs = sorted({m["provider"] for m in members}, key=lambda p: prov_order.get(p, 999))
        support_count = len(distinct_provs)

        sev_by_prov: dict[str, str] = {}
        conf_by_prov: dict[str, str] = {}
        ids_by_prov: dict[str, list[str]] = {}
        titles_by_prov: dict[str, list[str]] = {}
        for m in members:
            p = m["provider"]
            cur_sev = sev_by_prov.get(p)
            if cur_sev is None or _SEVERITY_RANK.get(m["severity"], 9) < _SEVERITY_RANK.get(cur_sev, 9):
                sev_by_prov[p] = m["severity"]
            if p not in conf_by_prov:
                conf_by_prov[p] = m["confidence"]
            ids_by_prov.setdefault(p, []).append(m["id"])
            if m["title"] and m["title"] not in titles_by_prov.get(p, []):
                titles_by_prov.setdefault(p, []).append(m["title"])

        max_sev = min(
            (m["severity"] for m in members),
            key=lambda s: _SEVERITY_RANK.get(s, 9),
        )
        exact_keys = {
            (
                m["file"].casefold() if sys.platform in ("win32", "darwin") else m["file"],
                m["line"],
                m["end_line"],
                m["category"].casefold(),
                _normalize_title(m["title"]),
            )
            for m in members
        }
        exact_match = support_count >= 2 and len(exact_keys) == 1

        formatted_clusters.append(
            {
                "file": cl["file"],
                "line": cl["span_start"],
                "end_line": cl["span_end"],
                "match_basis": cl["match_basis"],
                "exact_match": exact_match,
                "providers": distinct_provs,
                "support_count": support_count,
                "is_multi_provider": support_count >= 2,
                "unique_to": distinct_provs[0] if support_count == 1 else None,
                "max_severity": max_sev,
                "severity_by_provider": sev_by_prov,
                "confidence_by_provider": conf_by_prov,
                "finding_ids_by_provider": ids_by_prov,
                "titles_by_provider": titles_by_prov,
                "findings": members,
            }
        )

    formatted_clusters.sort(
        key=lambda c: (
            not c["is_multi_provider"],
            _SEVERITY_RANK.get(str(c["max_severity"]), 9),
            str(c["file"]),
            int(c["line"]) if isinstance(c["line"], int) else 10**9,
        )
    )
    for idx, cl in enumerate(formatted_clusters, start=1):
        cl["cluster_id"] = f"C{idx}"

    multi_count = sum(1 for c in formatted_clusters if c["is_multi_provider"])
    unique_count = len(formatted_clusters) - multi_count

    return {
        "schema_version": 1,
        "line_tolerance": line_tolerance,
        "providers": list(providers),
        "valid_receipts": valid_receipts,
        "invalid_receipts": invalid_receipts,
        "all_receipts_valid": len(invalid_receipts) == 0 and len(valid_receipts) == len(providers),
        "verdicts": verdicts,
        "consensus_verdict": consensus_verdict,
        "total_findings": len(normalized_findings),
        "multi_provider_clusters": multi_count,
        "single_provider_clusters": unique_count,
        "finding_clusters": formatted_clusters,
        "checked_files": sorted(checked_files_union),
        "checked_files_by_provider": checked_files_by_provider,
        "residual_risks": residual_risks,
        "grounding_warnings": grounding_warnings,
    }


def aggregate_fanout_outcome(
    providers: list[str],
    member_results: Mapping[str, Mapping[str, Any]],
    *,
    receipt_preset: str | None,
    interrupted: bool = False,
) -> tuple[str, int]:
    """Compute canonical `(fanout_status, exit_code)` across all fanout members."""
    if interrupted:
        return "interrupted", int(ExitCode.INTERRUPTED)

    results = [member_results[p] for p in providers]
    if results and all(int(r.get("process_exit_code", 1)) == int(ExitCode.INTERRUPTED) for r in results):
        return "interrupted", int(ExitCode.INTERRUPTED)

    succeeded = [r for r in results if bool(r.get("member_ok"))]
    failed = [r for r in results if not bool(r.get("member_ok"))]

    if not failed:
        return "ok", int(ExitCode.OK)
    if succeeded:
        return "partial_failure", int(ExitCode.ERROR)

    # All members failed
    exit_codes = {int(r.get("process_exit_code", 1)) for r in failed}
    logical_statuses = {str(r.get("logical_status") or "error") for r in failed}
    if exit_codes == {int(ExitCode.NETWORK_ERROR)}:
        return "network_error", int(ExitCode.NETWORK_ERROR)
    if exit_codes == {int(ExitCode.LOCKED_BY_DESKTOP)}:
        return "locked_by_desktop", int(ExitCode.LOCKED_BY_DESKTOP)
    if exit_codes == {int(ExitCode.USAGE_OR_GUARD)}:
        return "usage_error", int(ExitCode.USAGE_OR_GUARD)
    if receipt_preset == "review" and logical_statuses == {"receipt_invalid"}:
        return "receipt_invalid", int(ExitCode.ERROR)
    return "error", int(ExitCode.ERROR)


class FanoutProgressMux:
    """Thread-safe multiplexed `stderr` progress emitter with strict global UTF-8 byte budget.

    Tails each member's `events.jsonl` directly (children run `--progress off`), applies
    provider-specific classification and secret redaction, reserves fair per-provider budget,
    and strictly enforces `max_bytes` in BOTH `compact` and `full` modes.
    """

    def __init__(
        self,
        *,
        providers: list[str],
        member_dirs: Mapping[str, Path],
        event_formatters: Mapping[str, Any],
        cwd: Path,
        fanout_dir: Path,
        progress_mode: str = "compact",
        max_bytes: int | None = None,
        stream: TextIO | None = None,
        activity_interval: float = DEFAULT_ACTIVITY_INTERVAL_SECONDS,
        reasoning_interval: float = DEFAULT_REASONING_INTERVAL_SECONDS,
        heartbeat_seconds: float = DEFAULT_HEARTBEAT_SECONDS,
        poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
    ) -> None:
        self.providers = list(providers)
        self.member_dirs = {p: Path(member_dirs[p]) for p in providers}
        self.event_formatters = dict(event_formatters)
        self.cwd = cwd
        self.fanout_dir = fanout_dir
        self.progress_mode = progress_mode
        if max_bytes is None:
            self.max_bytes = (
                DEFAULT_PROGRESS_FULL_MAX_BYTES
                if progress_mode == "full"
                else DEFAULT_PROGRESS_COMPACT_MAX_BYTES
            )
        else:
            self.max_bytes = max(0, int(max_bytes))
        self._explicit_stream = stream
        self.activity_interval = activity_interval
        self.reasoning_interval = reasoning_interval
        self.heartbeat_seconds = heartbeat_seconds
        self.poll_interval = poll_interval

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._closed = False
        self._thread: threading.Thread | None = None
        self._started_mono = 0.0
        self._last_emit_mono = 0.0
        self._bytes_emitted = 0
        self._cap_notice_emitted = False
        self._footer_emitted = False

        # Per-provider tail & rate-limit state
        self._offsets: dict[str, int] = {p: 0 for p in providers}
        self._events_seen: dict[str, int] = {p: 0 for p in providers}
        self._current_step: dict[str, str] = {p: "waiting" for p in providers}
        self._last_activity_mono: dict[str, float] = {p: -1e9 for p in providers}
        self._last_reasoning_mono: dict[str, float] = {p: -1e9 for p in providers}
        self._last_line_key: dict[str, tuple[str, str] | None] = {p: None for p in providers}
        self._member_bytes: dict[str, int] = {p: 0 for p in providers}
        self._overhead_bytes = 0
        self._member_done: dict[str, bool] = {p: False for p in providers}
        self._member_completion_emitted: dict[str, bool] = {p: False for p in providers}
        max_tail_budget = min(140 + 65 * len(providers), int(self.max_bytes * 0.4))
        self._footer_reserve_bytes = min(120, max_tail_budget // 2)
        self._member_completion_reserve_bytes = min(
            65,
            max(0, max_tail_budget - self._footer_reserve_bytes) // max(1, len(providers)),
        )

    @property
    def enabled(self) -> bool:
        return self.progress_mode != "off" and self.max_bytes > 0

    def _stream(self) -> TextIO:
        return self._explicit_stream if self._explicit_stream is not None else sys.stderr

    def _newline_extra_bytes(self, out: TextIO) -> int:
        # Windows text streams translate `\n` -> `\r\n` (+1 byte per line) unless plain StringIO.
        if sys.platform == "win32" and type(out) is not io.StringIO:
            return 1
        return 0

    def _ts(self) -> str:
        return dt.datetime.now().strftime("%H:%M:%S")

    def _reserved_tail_bytes_locked(self, *, for_footer: bool = False, for_member_done: bool = False) -> int:
        if for_footer:
            return 0
        pending_completions = sum(1 for p in self.providers if not self._member_completion_emitted[p])
        if for_member_done:
            pending_completions = max(0, pending_completions - 1)
        comp_reserve = pending_completions * self._member_completion_reserve_bytes
        return min(int(self.max_bytes * 0.4), self._footer_reserve_bytes + comp_reserve)

    def _remaining_bytes_locked(self, *, for_footer: bool = False, for_member_done: bool = False) -> int:
        reserve = self._reserved_tail_bytes_locked(
            for_footer=for_footer,
            for_member_done=for_member_done,
        )
        return max(0, (self.max_bytes - reserve) - self._bytes_emitted)

    def _write_tagged_line_locked(
        self,
        ts: str,
        tag: str,
        detail: str,
        *,
        for_footer: bool = False,
        for_member_done: bool = False,
        allow_clip: bool = False,
        provider_bucket: str | None = None,
        max_chars: int | None = DEFAULT_LINE_MAX_CHARS,
    ) -> bool:
        out = self._stream()
        nl_extra = self._newline_extra_bytes(out)
        rem = self._remaining_bytes_locked(
            for_footer=for_footer,
            for_member_done=for_member_done,
        )
        if rem <= 1 + nl_extra:
            return False

        # Fair per-provider floor while multiple providers are still running:
        # bounded strictly by available member body budget so small `--progress-max-bytes`
        # never starves per-member output.
        if provider_bucket is not None:
            active_peers = [p for p in self.providers if not self._member_done[p] and p != provider_bucket]
            if active_peers:
                member_budget = max(
                    0,
                    self.max_bytes - self._reserved_tail_bytes_locked() - self._overhead_bytes,
                )
                per_prov_fair = member_budget // max(1, len(self.providers))
                peer_unspent_floor = sum(
                    max(0, per_prov_fair - self._member_bytes[p]) for p in active_peers
                )
                effective_rem = max(0, rem - peer_unspent_floor)
                if effective_rem <= 1 + nl_extra:
                    return False
                rem = effective_rem

        use_unicode = supports_unicode(out)
        use_color = supports_color(out)
        clipped_detail = sanitize_for_stream(strip_terminal_controls(detail), out)
        if max_chars is not None and clipped_detail:
            prefix_len = len(format_log_line(ts, tag, "X", unicode=use_unicode, color=False)) - 1
            clipped_detail = _one_line(clipped_detail, max(1, max_chars - prefix_len))

        plain_line = format_log_line(ts, tag, clipped_detail, unicode=use_unicode, color=False)
        can_color = use_color
        encoded_len = len((plain_line + "\n").encode("utf-8", errors="replace")) + nl_extra
        if encoded_len > rem:
            if not allow_clip:
                return False
            prefix_plain = format_log_line(ts, tag, "X", unicode=use_unicode, color=False)[:-1]
            prefix_bytes = len(prefix_plain.encode("utf-8", errors="replace"))
            detail_budget = rem - nl_extra - prefix_bytes
            clipped_d = (
                _clip_line_to_utf8_bytes(clipped_detail, detail_budget)
                if clipped_detail and detail_budget > 1
                else None
            )
            if clipped_d is not None:
                clipped_detail = clipped_d
                plain_line = format_log_line(ts, tag, clipped_detail, unicode=use_unicode, color=False)
            else:
                fallback = _clip_line_to_utf8_bytes(plain_line, rem - nl_extra)
                if fallback is None:
                    return False
                plain_line = fallback
                can_color = False

        text_to_write = plain_line
        if can_color:
            styled = format_log_line(ts, tag, clipped_detail, unicode=use_unicode, color=True)
            styled_cost = len((styled + "\n").encode("utf-8", errors="replace")) + nl_extra
            if styled_cost <= rem and self._bytes_emitted + styled_cost <= self.max_bytes:
                text_to_write = styled

        planned_cost = len((text_to_write + "\n").encode("utf-8", errors="replace")) + nl_extra
        if self._bytes_emitted + planned_cost > self.max_bytes:
            return False
        ok, written_bytes = write_line_safe(out, text_to_write)
        if not ok:
            return False
        emitted_cost = written_bytes + nl_extra
        self._bytes_emitted += emitted_cost
        if provider_bucket is not None:
            self._member_bytes[provider_bucket] += emitted_cost
        elif not for_footer and not for_member_done:
            self._overhead_bytes += emitted_cost
        self._last_emit_mono = time.monotonic()
        return True

    def _emit_header_locked(self) -> None:
        ts = self._ts()
        prov_list = ",".join(self.providers)
        cwd_short = redact_preview_text(_short_path(str(self.cwd)))
        self._write_tagged_line_locked(
            ts,
            "start",
            f"fanout | providers={prov_list} | read-only | {cwd_short}",
            allow_clip=True,
        )
        fanout_short = redact_preview_text(_short_path(str(self.fanout_dir)))
        line2_plain = format_log_line(ts, "dir", fanout_short, unicode=supports_unicode(self._stream()), color=False)
        # Emit line 2 only when enough body budget remains for every member to show progress
        line2_bytes = len((line2_plain + "\n").encode("utf-8", errors="replace"))
        if self._remaining_bytes_locked() - line2_bytes >= 50 * len(self.providers):
            self._write_tagged_line_locked(ts, "dir", fanout_short, allow_clip=False)

    def _emit_member_line_locked(self, prov: str, tag: str, detail: str) -> None:
        clean = _one_line(redact_preview_text(detail), DEFAULT_LINE_MAX_CHARS)
        key = (tag, clean)
        if not clean or key == self._last_line_key[prov]:
            return
        if self._write_tagged_line_locked(
            self._ts(),
            tag,
            f"[{prov}] {clean}",
            allow_clip=True,
            provider_bucket=prov,
        ):
            self._last_line_key[prov] = key
        elif not self._cap_notice_emitted and self._remaining_bytes_locked() < 90:
            self._cap_notice_emitted = True
            self._write_tagged_line_locked(
                self._ts(),
                "limit",
                "fanout progress near cap; keeping completion lines and summary only",
                allow_clip=True,
            )

    def _process_member_event_locked(self, prov: str, obj: dict[str, Any]) -> None:
        self._events_seen[prov] += 1
        if self.progress_mode == "full":
            fmt = self.event_formatters.get(prov)
            if callable(fmt):
                try:
                    formatted, step_hint = fmt(obj, self._ts())
                except Exception:
                    formatted, step_hint = None, None
                if step_hint:
                    self._current_step[prov] = strip_terminal_controls(redact_preview_text(step_hint))
                if formatted:
                    for raw_ln in str(formatted).splitlines():
                        ln = raw_ln.strip()
                        if not ln:
                            continue
                        parsed = parse_log_line(ln)
                        if parsed is not None:
                            _ts, tag, det = parsed
                            self._emit_member_line_locked(prov, tag, det or tag)
                        else:
                            self._emit_member_line_locked(prov, "msg", ln.lstrip("›> "))
            return

        kind, tag, detail, step_hint = classify_compact_event_tagged(prov, obj, cwd=self.cwd)
        if step_hint:
            self._current_step[prov] = step_hint
        if kind in ("skip", "result") or tag is None:
            return
        text_detail = detail or ""
        now = time.monotonic()
        if kind == "milestone":
            self._emit_member_line_locked(prov, tag, text_detail)
            return
        if kind == "activity":
            if (now - self._last_activity_mono[prov]) >= self.activity_interval:
                self._last_activity_mono[prov] = now
                self._emit_member_line_locked(prov, tag, text_detail)
            return
        if kind == "reasoning":
            if (now - self._last_reasoning_mono[prov]) >= self.reasoning_interval:
                self._last_reasoning_mono[prov] = now
                self._emit_member_line_locked(prov, tag, text_detail)

    def _drain_member_locked(self, prov: str, *, allow_partial: bool = False) -> None:
        events_path = self.member_dirs[prov] / "events.jsonl"
        try:
            if not events_path.exists():
                return
            with events_path.open("rb") as f:
                f.seek(self._offsets[prov])
                while True:
                    if not allow_partial and self._stop_event.is_set():
                        break
                    raw_line = f.readline()
                    if not raw_line:
                        break
                    if not raw_line.endswith(b"\n") and not allow_partial:
                        break
                    self._offsets[prov] = f.tell()
                    text = raw_line.decode("utf-8", errors="replace").strip()
                    if not text:
                        continue
                    try:
                        obj = json.loads(text)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj, dict):
                        self._process_member_event_locked(prov, obj)
        except OSError:
            return

    def _maybe_emit_heartbeat_locked(self) -> None:
        if self.heartbeat_seconds <= 0:
            return
        now = time.monotonic()
        if (now - self._last_emit_mono) < self.heartbeat_seconds:
            return
        active = [p for p in self.providers if not self._member_done[p]]
        if not active:
            return
        elapsed = int(max(0.0, now - self._started_mono))
        summary = redact_preview_text(
            " | ".join(f"{p}:{self._events_seen[p]}ev({self._current_step[p]})" for p in active)
        )
        self._write_tagged_line_locked(
            self._ts(),
            "wait",
            f"{elapsed}s | {summary}",
            allow_clip=False,
        )

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                if self._closed:
                    return
                for prov in self.providers:
                    if not self._member_done[prov]:
                        self._drain_member_locked(prov, allow_partial=False)
                if not self._stop_event.is_set():
                    self._maybe_emit_heartbeat_locked()
            self._stop_event.wait(self.poll_interval)

    def emit_global_milestone(self, message: str, *, tag: str = "warn") -> None:
        if not self.enabled:
            return
        with self._lock:
            if self._closed:
                return
            self._write_tagged_line_locked(
                self._ts(),
                tag,
                redact_preview_text(message),
                allow_clip=True,
            )

    def mark_member_done(
        self,
        prov: str,
        *,
        member_ok: bool,
        logical_status: str,
        process_exit_code: int,
        elapsed_seconds: float,
        findings_count: int | None = None,
        startup_error_hint: str | None = None,
    ) -> None:
        if not self.enabled:
            return
        with self._lock:
            if self._closed or self._member_completion_emitted.get(prov):
                self._member_done[prov] = True
                return
            self._drain_member_locked(prov, allow_partial=True)
            self._member_done[prov] = True
            self._member_completion_emitted[prov] = True

            dur = _format_duration_short(elapsed_seconds)
            if member_ok:
                extra = f", {findings_count} findings" if findings_count is not None else ""
                tag = "done"
                detail = f"[{prov}] ok ({dur}, {self._events_seen[prov]} events{extra})"
            else:
                hint = (
                    f": {_one_line(redact_preview_text(startup_error_hint), 56)}"
                    if startup_error_hint
                    else ""
                )
                tag = "fail"
                detail = f"[{prov}] {logical_status} (exit={process_exit_code}, {dur}){hint}"
            self._write_tagged_line_locked(
                self._ts(),
                tag,
                detail,
                for_member_done=True,
                allow_clip=True,
            )

    def start(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._started_mono = time.monotonic()
            self._last_emit_mono = self._started_mono
            self._emit_header_locked()
        self._thread = threading.Thread(
            target=self._loop,
            name="cli-pair-fanout-progress",
            daemon=True,
        )
        self._thread.start()

    def stop(
        self,
        *,
        status: str,
        exit_code: int,
        ok_count: int,
        total_count: int,
        consensus_verdict: str | None = None,
    ) -> None:
        if not self.enabled:
            return
        self._stop_event.set()
        worker = self._thread
        if worker is not None:
            worker.join(timeout=2.0)
            if worker.is_alive():
                if self._lock.acquire(timeout=0.2):
                    try:
                        self._closed = True
                    finally:
                        self._lock.release()
                return
            self._thread = None

        with self._lock:
            if self._closed:
                return
            for prov in self.providers:
                self._drain_member_locked(prov, allow_partial=True)
            if not self._footer_emitted:
                self._footer_emitted = True
                elapsed = _format_duration_short(time.monotonic() - self._started_mono)
                tag = "done" if exit_code == 0 else ("stop" if exit_code == int(ExitCode.INTERRUPTED) else "fail")
                parts = [f"{ok_count}/{total_count} ok", elapsed]
                if consensus_verdict:
                    parts.append(f"verdict={consensus_verdict}")
                if exit_code != 0:
                    parts.append(f"status={status} exit={exit_code}")
                self._write_tagged_line_locked(
                    self._ts(),
                    tag,
                    f"[fanout] {' | '.join(parts)}",
                    for_footer=True,
                    allow_clip=True,
                )
            self._closed = True


def _build_member_resume_command(
    *,
    entrypoint: Path,
    provider: str,
    cwd: Path,
    session_id: str,
) -> str:
    py_exe = Path(sys.executable).name if Path(sys.executable).name.lower().startswith("python") else sys.executable
    return _format_command_for_display(
        [
            py_exe,
            str(entrypoint.resolve()),
            provider,
            "resume",
            "--cwd",
            str(cwd),
            "--mode",
            "read-only",
            "--session-id",
            session_id,
            "--prompt-file",
            "<followup.md>",
        ]
    )


def _build_member_status_command(
    *,
    entrypoint: Path,
    provider: str,
    member_dir: Path,
) -> str:
    py_exe = Path(sys.executable).name if Path(sys.executable).name.lower().startswith("python") else sys.executable
    return _format_command_for_display(
        [
            py_exe,
            str(entrypoint.resolve()),
            provider,
            "status",
            "--run-dir",
            str(member_dir),
        ]
    )


def _collect_member_result(
    *,
    provider: str,
    member_dir: Path,
    adapter_mod: Any,
    entrypoint: Path,
    cwd: Path,
    process_exit_code: int,
    elapsed_seconds: float,
    receipt_preset: str | None,
    ephemeral: bool,
    watchdog_timed_out: bool,
    interrupted: bool,
) -> dict[str, Any]:
    meta = _read_json_safe(member_dir / "meta.json")
    wrapper_stderr_path = member_dir / "wrapper.stderr.log"
    wrapper_stdout_path = member_dir / "wrapper.stdout.log"
    cli_stderr_path = member_dir / "stderr.log"
    events_path = member_dir / "events.jsonl"
    report_path = member_dir / "report.md"

    ops_cfg: ProviderOpsConfig = adapter_mod.get_ops_config()
    raw_status: str
    session_id: str | None = None
    effective_model: str | None = None
    usage_totals: dict[str, Any] = {}
    permission_denials: list[Any] = []
    sandbox_degraded = False
    ephemeral_cleanup_ok: Any = None
    receipt_valid: bool | None = None
    receipt_errors: list[str] = []
    receipt_path_str: str | None = None
    receipt_obj: dict[str, Any] | None = None
    grounding: dict[str, Any] | None = None
    events_count: int | None = None

    if isinstance(meta, dict):
        raw_status = str(meta.get("status") or ("ok" if process_exit_code == 0 else "error"))
        for key in ("session_id", "thread_id", "conversation_id"):
            val = meta.get(key)
            if isinstance(val, str) and val.strip():
                session_id = val.strip()
                break
        eff = meta.get("effective_model") or meta.get("model")
        if isinstance(eff, str) and eff.strip():
            effective_model = eff.strip()
        raw_cost = meta.get("total_cost_usd")
        if raw_cost is None:
            raw_cost = meta.get("cost_usd")
        usage_totals = ops_cfg.normalize_usage_totals(meta.get("usage"), raw_cost)
        if isinstance(meta.get("permission_denials"), list):
            permission_denials = list(meta["permission_denials"])
        sandbox_degraded = bool(meta.get("sandbox_degraded", False))
        ephemeral_cleanup_ok = meta.get("ephemeral_cleanup_ok")
        if isinstance(meta.get("receipt_valid"), bool):
            receipt_valid = meta["receipt_valid"]
        if isinstance(meta.get("receipt_errors"), list):
            receipt_errors = [str(e) for e in meta["receipt_errors"]]
        if isinstance(meta.get("receipt_path"), str) and meta["receipt_path"]:
            receipt_path_str = meta["receipt_path"]
        for gkey in ("grounding", "grounding_result", "receipt_grounding"):
            if isinstance(meta.get(gkey), dict):
                grounding = meta[gkey]
                break
        if isinstance(meta.get("events_count"), int):
            events_count = meta["events_count"]
        if isinstance(meta.get("elapsed_seconds"), (int, float)):
            elapsed_seconds = float(meta["elapsed_seconds"])
    else:
        if interrupted or process_exit_code == int(ExitCode.INTERRUPTED):
            raw_status = "interrupted"
        elif watchdog_timed_out:
            raw_status = "timeout"
        elif process_exit_code == int(ExitCode.NETWORK_ERROR):
            raw_status = "network_error"
        elif process_exit_code == int(ExitCode.LOCKED_BY_DESKTOP):
            raw_status = "locked_by_desktop"
        elif process_exit_code == int(ExitCode.USAGE_OR_GUARD):
            raw_status = "usage_error"
        else:
            raw_status = "wrapper_exit_without_meta"

    if receipt_valid is True:
        rp = Path(receipt_path_str) if receipt_path_str else (member_dir / "receipt.json")
        if rp.is_file():
            receipt_obj = _read_json_safe(rp)
            receipt_path_str = str(rp)
            if not isinstance(receipt_obj, dict):
                receipt_valid = False
                receipt_errors.append(f"Validated receipt file is not a valid JSON object: {rp}")
        else:
            receipt_valid = False
            receipt_errors.append(f"Validated receipt file missing on disk: {rp}")

    if receipt_preset == "review":
        if process_exit_code == 0 and raw_status == "ok" and receipt_valid is True:
            logical_status = "ok"
            member_ok = True
        elif process_exit_code == 0 and raw_status == "ok" and receipt_valid is not True:
            logical_status = "receipt_invalid"
            member_ok = False
        else:
            logical_status = raw_status
            member_ok = False
    else:
        if process_exit_code == 0 and raw_status == "ok":
            logical_status = "ok"
            member_ok = True
        else:
            logical_status = raw_status
            member_ok = False

    report_text = ""
    report_bytes = 0
    if report_path.is_file():
        try:
            report_text = report_path.read_text(encoding="utf-8", errors="replace")
            report_bytes = len(report_text.encode("utf-8"))
        except OSError:
            report_text = ""
            report_bytes = 0

    startup_error_hint: str | None = None
    if not member_ok:
        err_tail = ""
        for err_path in (wrapper_stderr_path, cli_stderr_path):
            try:
                err_tail = tail_text(err_path, max_chars=400)
            except OSError:
                err_tail = ""
            if err_tail:
                break
        if err_tail:
            non_empty = [ln.strip() for ln in err_tail.splitlines() if ln.strip()]
            if non_empty:
                startup_error_hint = redact_preview_text(non_empty[-1])
        elif receipt_errors:
            startup_error_hint = redact_preview_text(receipt_errors[0])

    findings_count: int | None = None
    if isinstance(receipt_obj, dict) and isinstance(receipt_obj.get("findings"), list):
        findings_count = len(receipt_obj["findings"])

    return {
        "provider": provider,
        "member_ok": member_ok,
        "logical_status": logical_status,
        "raw_status": raw_status,
        "process_exit_code": int(process_exit_code),
        "session_id": session_id,
        "effective_model": effective_model,
        "elapsed_seconds": round(max(0.0, float(elapsed_seconds)), 2),
        "events_count": events_count,
        "usage_totals": usage_totals,
        "permission_denials": permission_denials,
        "sandbox_degraded": sandbox_degraded,
        "ephemeral_cleanup_ok": ephemeral_cleanup_ok,
        "run_dir": str(member_dir),
        "meta_exists": isinstance(meta, dict),
        "report_path": str(report_path) if report_path.is_file() else None,
        "report_bytes": report_bytes,
        "report_text": report_text,
        "events_path": str(events_path) if events_path.is_file() else None,
        "stderr_path": str(cli_stderr_path) if cli_stderr_path.is_file() else None,
        "wrapper_stderr_path": str(wrapper_stderr_path),
        "wrapper_stdout_path": str(wrapper_stdout_path),
        "receipt_valid": receipt_valid,
        "receipt_errors": receipt_errors,
        "receipt_path": receipt_path_str,
        "receipt": receipt_obj,
        "findings_count": findings_count,
        "grounding": grounding,
        "error_hint": startup_error_hint,
        "watch_command": format_watch_command(member_dir, entrypoint, (provider,)),
        "status_command": _build_member_status_command(
            entrypoint=entrypoint,
            provider=provider,
            member_dir=member_dir,
        ),
        "resume_command": (
            _build_member_resume_command(
                entrypoint=entrypoint,
                provider=provider,
                cwd=cwd,
                session_id=session_id,
            )
            if (session_id and not ephemeral)
            else None
        ),
    }


def _strip_transient_member_fields(member: Mapping[str, Any]) -> dict[str, Any]:
    """Return persisted/JSON-safe member dict without raw full `report_text` bloat."""
    return {k: v for k, v in member.items() if k != "report_text"}


def _render_fanout_text_output(
    *,
    meta: Mapping[str, Any],
    member_results: Mapping[str, Mapping[str, Any]],
    comparison: Mapping[str, Any] | None,
    inline_budgets: Mapping[str, int],
) -> str:
    lines: list[str] = []
    lines.append("=== FANOUT COMPLETE ===")
    lines.append(f"status: {meta['status']} (exit_code={meta['exit_code']})")
    lines.append(f"fanout_id: {meta['fanout_id']}")
    lines.append(f"providers: {', '.join(meta['providers'])}")
    lines.append(f"mode: {meta['mode']}")
    if meta.get("receipt"):
        lines.append(f"receipt: {meta['receipt']} (all_valid={meta.get('receipt_valid')})")
    lines.append(f"cwd: {meta['cwd']}")
    lines.append(f"elapsed_seconds: {meta['elapsed_seconds']}")
    lines.append(f"fanout_dir: {meta['fanout_dir']}")
    lines.append(f"report_path: {meta['report_path']}")
    if meta.get("comparison_path"):
        lines.append(f"comparison_path: {meta['comparison_path']}")
    if meta.get("ignored_flags"):
        lines.append(f"ignored_flags: {', '.join(meta['ignored_flags'])}")
    if meta.get("ignored_overrides"):
        lines.append(f"ignored_overrides: {', '.join(meta['ignored_overrides'])}")

    lines.append("")
    lines.append("=== MEMBER SUMMARY ===")
    for prov in meta["providers"]:
        m = member_results[prov]
        parts = [
            f"{prov}: {m['logical_status']}",
            f"exit={m['process_exit_code']}",
            f"elapsed={m['elapsed_seconds']}s",
        ]
        if m.get("session_id"):
            parts.append(f"session_id={m['session_id']}")
        if m.get("receipt_valid") is not None:
            parts.append(f"receipt_valid={m['receipt_valid']}")
        if m.get("findings_count") is not None:
            parts.append(f"findings={m['findings_count']}")
        if m.get("permission_denials"):
            parts.append(f"permission_denials={len(m['permission_denials'])}")
        if m.get("sandbox_degraded"):
            parts.append("sandbox_degraded=True")
        lines.append("- " + " | ".join(parts))
        lines.append(f"  run_dir: {m['run_dir']}")
        if m.get("report_path"):
            lines.append(f"  report_path: {m['report_path']} ({m['report_bytes']} bytes)")
        if m.get("receipt_path"):
            lines.append(f"  receipt_path: {m['receipt_path']}")
        if m.get("receipt_errors"):
            lines.append(f"  receipt_errors: {'; '.join(m['receipt_errors'][:3])}")
        if m.get("error_hint") and not m.get("member_ok"):
            lines.append(f"  error_hint: {m['error_hint']}")
        lines.append(f"  watch: {m['watch_command']}")
        if m.get("resume_command"):
            lines.append(f"  resume: {m['resume_command']}")

    if comparison is not None:
        lines.append("")
        lines.append(
            f"=== REVIEW COMPARISON (LOCATION OVERLAP ±{comparison['line_tolerance']} LINES) ==="
        )
        lines.append(f"consensus_verdict: {comparison['consensus_verdict']}")
        verdicts = comparison.get("verdicts") or {}
        if verdicts:
            verdict_str = ", ".join(f"{p}={v}" for p, v in verdicts.items())
            lines.append(f"verdicts: {verdict_str}")
        if comparison.get("invalid_receipts"):
            lines.append(f"invalid_receipts: {', '.join(comparison['invalid_receipts'])}")
        lines.append(
            f"clusters: {comparison['multi_provider_clusters']} multi-provider location overlap(s), "
            f"{comparison['single_provider_clusters']} single-provider finding(s) "
            f"(total raw findings={comparison['total_findings']})"
        )
        if comparison.get("grounding_warnings"):
            lines.append(f"grounding_warnings: {len(comparison['grounding_warnings'])}")
            for gw in comparison["grounding_warnings"][:10]:
                lines.append(f"  - [{gw['provider']}] {gw['warning']}")

        clusters = comparison.get("finding_clusters") or []
        if not clusters:
            lines.append("No findings reported across valid review receipts.")
        else:
            for cl in clusters:
                loc = cl["file"] or "<unspecified>"
                if cl["line"] is not None:
                    loc += (
                        f":{cl['line']}-{cl['end_line']}"
                        if cl["end_line"] != cl["line"]
                        else f":{cl['line']}"
                    )
                if cl.get("match_basis") == "file_level":
                    tag = (
                        f"FILE-LEVEL OVERLAP ({cl['support_count']}/{len(comparison['valid_receipts'])})"
                        if cl["is_multi_provider"]
                        else f"FILE-LEVEL ({cl['unique_to']})"
                    )
                else:
                    tag = (
                        f"OVERLAP ({cl['support_count']}/{len(comparison['valid_receipts'])})"
                        if cl["is_multi_provider"]
                        else f"UNIQUE ({cl['unique_to']})"
                    )
                exact_tag = " [exact]" if cl.get("exact_match") else ""
                lines.append(
                    f"- [{cl['cluster_id']}] {tag}{exact_tag} | max_sev={cl['max_severity']} | {loc}"
                )
                for f in cl["findings"]:
                    floc = f"{f['line']}-{f['end_line']}" if f["line"] is not None else "file"
                    lines.append(
                        f"    * {f['provider']} ({f['id']}, {f['severity']}/{f['confidence']}, L{floc}): {f['title']}"
                    )

    for prov in meta["providers"]:
        m = member_results[prov]
        budget = int(inline_budgets.get(prov, 0))
        lines.append("")
        lines.append(f"=== PROVIDER REPORT: {prov} ===")
        raw_text = str(m.get("report_text") or "")
        if not raw_text:
            lines.append(
                f"(no report written; status={m['logical_status']}, see {m['wrapper_stderr_path']})"
            )
            continue
        if budget <= 0:
            lines.append(
                f"(inline report omitted by --max-inline-bytes; full report at {m['report_path']}, {m['report_bytes']} bytes)"
            )
            continue
        clipped = truncate_utf8_bytes(raw_text, budget)
        if len(clipped.encode("utf-8")) < len(raw_text.encode("utf-8")):
            lines.append(clipped.rstrip())
            lines.append(
                f"\n...(truncated to {budget} UTF-8 bytes; full report at {m['report_path']}, {m['report_bytes']} bytes)..."
            )
        else:
            lines.append(raw_text.rstrip())

    return "\n".join(lines) + "\n"


class _ArgParseError(Exception):
    """Raised by `_JsonAwareArgumentParser` when `--json` requests structured parse errors."""


class _JsonAwareArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args: Any, json_errors: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._json_errors = json_errors

    def error(self, message: str) -> Any:  # type: ignore[override]
        if self._json_errors:
            raise _ArgParseError(message)
        return super().error(message)


def build_fanout_parser(*, json_errors: bool = False) -> argparse.ArgumentParser:
    parser = _JsonAwareArgumentParser(
        prog="cli_pair.py fanout",
        json_errors=json_errors,
        description=(
            "Run a read-only prompt across 2-3 local peer CLIs in parallel, streaming bounded "
            "live progress to stderr and emitting a unified comparison report on stdout."
        ),
    )
    parser.add_argument("--cwd", required=True, help="Target project or workspace directory.")
    parser.add_argument("--prompt-file", default=None, help="Path to UTF-8 prompt file.")
    parser.add_argument("--prompt", default=None, help="Inline prompt text (or '-' to read stdin).")
    parser.add_argument(
        "--providers",
        default="auto",
        help="Target providers: 'auto' (all installed non-host peers) or comma-separated list (e.g. codex,claude).",
    )
    parser.add_argument(
        "--mode",
        default="read-only",
        help="Execution mode (v1 supports 'read-only' only; use single-provider --worktree for parallel edits).",
    )
    parser.add_argument(
        "--receipt",
        default=None,
        help="Structured receipt preset (v1 supports 'review' only).",
    )
    parser.add_argument(
        "--provider-model",
        action="append",
        default=[],
        metavar="PROVIDER=MODEL",
        help="Per-provider model override (repeatable, e.g. --provider-model claude=opus).",
    )
    parser.add_argument(
        "--provider-effort",
        action="append",
        default=[],
        metavar="PROVIDER=EFFORT",
        help="Per-provider reasoning effort override (repeatable, e.g. --provider-effort claude=medium).",
    )
    parser.add_argument(
        "--provider-budget-usd",
        action="append",
        default=[],
        metavar="claude=USD",
        help="Per-provider USD spend cap (repeatable; currently supported for claude only).",
    )
    parser.add_argument(
        "-i",
        "--image",
        action="append",
        default=[],
        help="Attach local image path(s) to all providers (repeatable).",
    )
    parser.add_argument(
        "--ephemeral",
        action="store_true",
        help="Forward --ephemeral to all selected providers.",
    )
    parser.add_argument(
        "--skip-git-repo-check",
        action="store_true",
        help="Forward --skip-git-repo-check to codex when running outside a Git repository.",
    )
    parser.add_argument(
        "--no-preflight",
        action="store_true",
        help="Forward --no-preflight to all providers (for custom proxies or offline gateways).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"Wall-clock timeout in seconds (default: {DEFAULT_TIMEOUT_SECONDS}).",
    )
    parser.add_argument(
        "--idle-timeout",
        type=float,
        default=DEFAULT_IDLE_TIMEOUT_SECONDS,
        help="Idle timeout in seconds forwarded to each provider (0 = disabled).",
    )
    parser.add_argument(
        "--progress",
        default=None,
        choices=("compact", "full", "off"),
        help="Live multiplexed stderr progress mode (default: compact, or CLI_PAIR_PROGRESS env).",
    )
    parser.add_argument(
        "--progress-max-bytes",
        type=int,
        default=None,
        help=(
            f"Global UTF-8 byte cap for stderr progress "
            f"(default: {DEFAULT_PROGRESS_COMPACT_MAX_BYTES} compact, {DEFAULT_PROGRESS_FULL_MAX_BYTES} full)."
        ),
    )
    parser.add_argument(
        "--max-inline-bytes",
        type=int,
        default=DEFAULT_MAX_INLINE_BYTES,
        help=f"Global UTF-8 byte cap shared across all inline member reports on stdout (default: {DEFAULT_MAX_INLINE_BYTES}).",
    )
    parser.add_argument(
        "--runs-root",
        default=None,
        help="Override parent directory for fanout runs (default: ~/.cli-pair/runs/fanout).",
    )
    parser.add_argument(
        "--run-dir",
        default=None,
        help="Explicit directory for this fanout run.",
    )
    parser.add_argument(
        "--allow-nested",
        action="store_true",
        help=(
            "Allow nested recursion stack or calling the current host when listed explicitly "
            "via --providers (requires explicit user approval; --providers auto always excludes the host)."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate configuration and print planned member commands without spawning providers.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit a single structured JSON summary to stdout.",
    )
    return parser


def _emit_error(
    message: str,
    *,
    as_json: bool,
    status: str = "usage_error",
    exit_code: int = int(ExitCode.USAGE_OR_GUARD),
    extra: Mapping[str, Any] | None = None,
) -> int:
    if as_json:
        payload: dict[str, Any] = {
            "status": status,
            "exit_code": int(exit_code),
            "error": message,
        }
        if extra:
            payload.update(extra)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"cli_pair.py fanout error: {message}", file=sys.stderr)
    return int(exit_code)


def _emit_usage_error(message: str, *, as_json: bool) -> int:
    return _emit_error(
        message,
        as_json=as_json,
        status="usage_error",
        exit_code=int(ExitCode.USAGE_OR_GUARD),
    )


def run_fanout(
    argv: list[str],
    provider_adapters: Mapping[str, Any],
    *,
    entrypoint: Path,
) -> int:
    wants_json = "--json" in argv
    parser = build_fanout_parser(json_errors=wants_json)
    try:
        args = parser.parse_args(argv)
    except _ArgParseError as exc:
        return _emit_usage_error(str(exc), as_json=True)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else int(ExitCode.USAGE_OR_GUARD)

    as_json = bool(args.json)
    try:
        if str(args.mode).strip() != "read-only":
            raise ValueError(
                f"fanout v1 supports --mode read-only only (got {args.mode!r}). "
                "Use single-provider `--worktree` runs for parallel code edits."
            )
        if args.receipt is not None and str(args.receipt).strip() != "review":
            raise ValueError(
                f"fanout v1 supports --receipt review only (got {args.receipt!r})."
            )
        if args.prompt_file is not None and args.prompt is not None:
            raise ValueError("Pass either --prompt-file or --prompt, not both.")
        if args.timeout <= 0 or not math.isfinite(args.timeout):
            raise ValueError("--timeout must be a finite number > 0.")
        if args.idle_timeout < 0 or not math.isfinite(args.idle_timeout):
            raise ValueError("--idle-timeout must be a finite number >= 0.")
        if args.max_inline_bytes < 0:
            raise ValueError("--max-inline-bytes must be >= 0.")
        if args.progress_max_bytes is not None and args.progress_max_bytes < 0:
            raise ValueError("--progress-max-bytes must be >= 0.")

        progress_mode = resolve_progress_mode(args.progress)
        cwd = Path(args.cwd).expanduser().resolve()
        if not cwd.is_dir():
            raise FileNotFoundError(f"--cwd directory does not exist: {cwd}")

        resolved_images = resolve_images(args.image)
        known_providers = tuple(p for p in SUPPORTED_PROVIDERS if p in provider_adapters)

        provider_models = _parse_provider_kv_overrides(
            args.provider_model,
            flag_name="--provider-model",
            known_providers=known_providers,
        )
        provider_efforts = _parse_provider_kv_overrides(
            args.provider_effort,
            flag_name="--provider-effort",
            known_providers=known_providers,
        )
        provider_budgets = _parse_provider_kv_overrides(
            args.provider_budget_usd,
            flag_name="--provider-budget-usd",
            known_providers=known_providers,
            allowed_providers=BUDGET_SUPPORTED_PROVIDERS,
            parse_positive_float=True,
        )

        selected_providers, resolution = resolve_fanout_providers(
            args.providers,
            provider_adapters,
            allow_nested=bool(args.allow_nested),
            env=os.environ,
        )

        ignored_overrides: list[str] = []
        selected_set = set(selected_providers)
        for flag_label, mapping in (
            ("--provider-model", provider_models),
            ("--provider-effort", provider_efforts),
            ("--provider-budget-usd", provider_budgets),
        ):
            for prov in list(mapping.keys()):
                if prov not in selected_set:
                    if resolution["mode"] == "explicit":
                        raise ValueError(
                            f"{flag_label} targets unselected provider {prov!r} "
                            f"(selected: {', '.join(selected_providers)})."
                        )
                    ignored_overrides.append(f"{flag_label} {prov}={mapping.pop(prov)}")

        ignored_flags: list[str] = []
        if args.skip_git_repo_check and "codex" not in selected_set:
            ignored_flags.append("--skip-git-repo-check (codex not selected)")

        if args.run_dir:
            explicit_run_dir = Path(args.run_dir).expanduser().resolve()
            if explicit_run_dir.exists():
                if not explicit_run_dir.is_dir():
                    raise ValueError(f"--run-dir exists and is not a directory: {explicit_run_dir}")
                if any(explicit_run_dir.iterdir()):
                    raise ValueError(
                        f"--run-dir already exists and is not empty: {explicit_run_dir}. "
                        "Pass a new or empty directory to avoid cross-run contamination."
                    )

        prompt_text = load_prompt(
            args.prompt,
            args.prompt_file,
            allow_empty_dry_run=bool(args.dry_run),
        )
        if not prompt_text.strip() and not args.dry_run:
            raise ValueError("Prompt text is empty.")
    except Exception as exc:
        return _emit_usage_error(str(exc), as_json=as_json)

    # Prepare planned commands (reused for both dry-run and actual spawn)
    eff_entry = entrypoint.resolve()

    def _build_child_cmd(prov: str, member_dir: Path, prompt_path: Path) -> list[str]:
        cmd = [
            sys.executable,
            str(eff_entry),
            prov,
            "start",
            "--cwd",
            str(cwd),
            "--mode",
            "read-only",
            "--prompt-file",
            str(prompt_path),
            "--run-dir",
            str(member_dir),
            "--progress",
            "off",
            "--timeout",
            f"{float(args.timeout):g}",
        ]
        if float(args.idle_timeout) > 0:
            cmd += ["--idle-timeout", f"{float(args.idle_timeout):g}"]
        if args.receipt:
            cmd += ["--receipt", str(args.receipt)]
        if prov in provider_models:
            cmd += ["--model", str(provider_models[prov])]
        if prov in provider_efforts:
            cmd += ["--effort", str(provider_efforts[prov])]
        if prov in provider_budgets:
            cmd += ["--max-budget-usd", f"{float(provider_budgets[prov]):g}"]
        for img in resolved_images:
            cmd += ["--image", str(img)]
        if args.ephemeral:
            cmd += ["--ephemeral"]
        if args.skip_git_repo_check and prov == "codex":
            cmd += ["--skip-git-repo-check"]
        if args.no_preflight:
            cmd += ["--no-preflight"]
        if args.allow_nested:
            cmd += ["--allow-nested"]
        return cmd

    if args.dry_run:
        planned_runs_root = resolve_fanout_runs_root(args.runs_root)
        planned_dir = (
            Path(args.run_dir).expanduser().resolve()
            if args.run_dir
            else (planned_runs_root / "<timestamp>-<job_id>")
        )
        planned_prompt = planned_dir / "prompt.md"
        planned_cmds = {
            prov: _build_child_cmd(prov, planned_dir / "members" / prov, planned_prompt)
            for prov in selected_providers
        }
        payload = {
            "status": "dry_run",
            "exit_code": 0,
            "providers": selected_providers,
            "resolution": resolution,
            "cwd": str(cwd),
            "mode": "read-only",
            "receipt": args.receipt,
            "progress_mode": progress_mode,
            "progress_max_bytes": (
                args.progress_max_bytes
                if args.progress_max_bytes is not None
                else (
                    DEFAULT_PROGRESS_FULL_MAX_BYTES
                    if progress_mode == "full"
                    else DEFAULT_PROGRESS_COMPACT_MAX_BYTES
                )
            ),
            "max_inline_bytes": args.max_inline_bytes,
            "fanout_dir": str(planned_dir),
            "ignored_flags": ignored_flags,
            "ignored_overrides": ignored_overrides,
            "commands": planned_cmds,
        }
        if as_json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("=== FANOUT DRY RUN ===")
            print(f"providers: {', '.join(selected_providers)} ({resolution['mode']})")
            print(f"cwd: {cwd}")
            print("mode: read-only")
            if args.receipt:
                print(f"receipt: {args.receipt}")
            print(f"fanout_dir: {planned_dir}")
            if ignored_flags:
                print(f"ignored_flags: {', '.join(ignored_flags)}")
            if ignored_overrides:
                print(f"ignored_overrides: {', '.join(ignored_overrides)}")
            for prov in selected_providers:
                print(f"command[{prov}]: {_format_command_for_display(planned_cmds[prov])}")
        return 0

    # Create self-contained fanout directory
    started_epoch = time.time()
    started_mono = time.monotonic()
    if args.run_dir:
        fanout_dir = Path(args.run_dir).expanduser().resolve()
        fanout_dir.mkdir(parents=True, exist_ok=True)
        fanout_id = fanout_dir.name
    else:
        runs_root = resolve_fanout_runs_root(args.runs_root)
        runs_root.mkdir(parents=True, exist_ok=True)
        fanout_id = f"{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
        fanout_dir = runs_root / fanout_id
        fanout_dir.mkdir(parents=True, exist_ok=True)

    prompt_path = fanout_dir / "prompt.md"
    _write_text_utf8_lf(prompt_path, prompt_text)

    member_dirs = {prov: fanout_dir / "members" / prov for prov in selected_providers}
    for mdir in member_dirs.values():
        mdir.mkdir(parents=True, exist_ok=True)

    live_path = fanout_dir / "live.json"
    _write_json_atomic(
        live_path,
        {
            "run_kind": "fanout",
            "fanout_id": fanout_id,
            "wrapper_pid": os.getpid(),
            "started_at": started_epoch,
            "cwd": str(cwd),
            "mode": "read-only",
            "receipt": args.receipt,
            "providers": selected_providers,
            "member_dirs": {p: str(d) for p, d in member_dirs.items()},
        },
    )

    # Note ignored flags/overrides on stderr only when progress is enabled and not JSON-silent
    if not as_json and progress_mode != "off":
        if ignored_flags:
            print(f"cli_pair.py fanout note: ignored {', '.join(ignored_flags)}", file=sys.stderr)
        if ignored_overrides:
            print(f"cli_pair.py fanout note: ignored {', '.join(ignored_overrides)}", file=sys.stderr)

    event_formatters = {
        prov: getattr(provider_adapters[prov], "format_event_line", None)
        for prov in selected_providers
    }
    mux = FanoutProgressMux(
        providers=selected_providers,
        member_dirs=member_dirs,
        event_formatters=event_formatters,
        cwd=cwd,
        fanout_dir=fanout_dir,
        progress_mode=progress_mode,
        max_bytes=args.progress_max_bytes,
    )

    # Transparent recursion-guard forwarding: pass unmodified host/guard env vars
    # so each child provider wrapper performs the single canonical `build_child_env`.
    child_env = dict(os.environ)
    child_env["CLI_PAIR_SILENCE_SIBLING_WARNING"] = "1"
    child_env["PYTHONUNBUFFERED"] = "1"

    procs: dict[str, subprocess.Popen[Any]] = {}
    file_handles: list[Any] = []
    member_start_mono: dict[str, float] = {}
    member_exit_codes: dict[str, int] = {}
    member_results: dict[str, dict[str, Any]] = {}
    interrupted = False
    watchdog_timed_out = False

    prev_sigint: Any = None
    prev_sigterm: Any = None
    in_main_thread = threading.current_thread() is threading.main_thread()

    def _handle_signal(_signum: int, _frame: Any) -> None:
        nonlocal interrupted
        interrupted = True

    if in_main_thread:
        prev_sigint = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGINT, _handle_signal)
        if hasattr(signal, "SIGTERM"):
            prev_sigterm = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGTERM, _handle_signal)

    mux_stopped = False

    def _stop_mux_once(
        *,
        status: str,
        exit_code: int,
        ok_count: int,
        consensus_verdict: str | None = None,
    ) -> None:
        nonlocal mux_stopped
        if mux_stopped:
            return
        mux_stopped = True
        mux.stop(
            status=status,
            exit_code=exit_code,
            ok_count=ok_count,
            total_count=len(selected_providers),
            consensus_verdict=consensus_verdict,
        )

    mux.start()
    try:
        try:
            for prov in selected_providers:
                mdir = member_dirs[prov]
                cmd = _build_child_cmd(prov, mdir, prompt_path)
                out_f = (mdir / "wrapper.stdout.log").open("wb")
                err_f = (mdir / "wrapper.stderr.log").open("wb")
                file_handles.extend([out_f, err_f])
                member_start_mono[prov] = time.monotonic()
                procs[prov] = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=out_f,
                    stderr=err_f,
                    env=child_env,
                    **_popen_process_group_kwargs(),
                )

            watchdog_grace = min(10.0, max(1.5, float(args.timeout) * 0.25))
            watchdog_deadline = started_mono + float(args.timeout) + watchdog_grace
            signal_forwarded = False
            signal_deadline: float | None = None

            while len(member_results) < len(selected_providers):
                now = time.monotonic()

                if interrupted and not signal_forwarded:
                    signal_forwarded = True
                    signal_deadline = now + DEFAULT_SIGNAL_GRACE_SECONDS
                    mux.emit_global_milestone("interrupt received, stopping all members...", tag="stop")
                    for prov, proc in procs.items():
                        if prov not in member_results and proc.poll() is None:
                            _signal_process_group_interrupt(proc)
                elif not interrupted and not watchdog_timed_out and now >= watchdog_deadline:
                    watchdog_timed_out = True
                    signal_deadline = now + DEFAULT_SIGNAL_GRACE_SECONDS
                    mux.emit_global_milestone("fanout timeout reached, stopping active members...", tag="stop")
                    for prov, proc in procs.items():
                        if prov not in member_results and proc.poll() is None:
                            _signal_process_group_interrupt(proc)

                if signal_deadline is not None and now >= signal_deadline:
                    for prov, proc in procs.items():
                        if prov not in member_results and proc.poll() is None:
                            _force_kill_process_group(proc)

                for prov, proc in procs.items():
                    if prov in member_results:
                        continue
                    rc = proc.poll()
                    if rc is None:
                        continue
                    member_exit_codes[prov] = int(rc)
                    elapsed = time.monotonic() - member_start_mono[prov]
                    res = _collect_member_result(
                        provider=prov,
                        member_dir=member_dirs[prov],
                        adapter_mod=provider_adapters[prov],
                        entrypoint=eff_entry,
                        cwd=cwd,
                        process_exit_code=int(rc),
                        elapsed_seconds=elapsed,
                        receipt_preset=args.receipt,
                        ephemeral=bool(args.ephemeral),
                        watchdog_timed_out=watchdog_timed_out,
                        interrupted=interrupted,
                    )
                    member_results[prov] = res
                    mux.mark_member_done(
                        prov,
                        member_ok=bool(res["member_ok"]),
                        logical_status=str(res["logical_status"]),
                        process_exit_code=int(res["process_exit_code"]),
                        elapsed_seconds=float(res["elapsed_seconds"]),
                        findings_count=res.get("findings_count"),
                        startup_error_hint=res.get("error_hint"),
                    )

                if len(member_results) < len(selected_providers):
                    time.sleep(0.15)
        finally:
            # Ensure zero orphaned child processes survive on unexpected exceptions
            for prov, proc in procs.items():
                if proc.poll() is None:
                    _force_kill_process_group(proc)
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        pass
                if prov not in member_results:
                    rc = proc.returncode if proc.returncode is not None else int(ExitCode.ERROR)
                    try:
                        member_results[prov] = _collect_member_result(
                            provider=prov,
                            member_dir=member_dirs[prov],
                            adapter_mod=provider_adapters[prov],
                            entrypoint=eff_entry,
                            cwd=cwd,
                            process_exit_code=int(rc),
                            elapsed_seconds=time.monotonic() - member_start_mono.get(prov, started_mono),
                            receipt_preset=args.receipt,
                            ephemeral=bool(args.ephemeral),
                            watchdog_timed_out=watchdog_timed_out,
                            interrupted=interrupted,
                        )
                    except Exception:
                        pass
            for fh in file_handles:
                try:
                    fh.close()
                except OSError:
                    pass
            if in_main_thread:
                if prev_sigint is not None:
                    signal.signal(signal.SIGINT, prev_sigint)
                if prev_sigterm is not None and hasattr(signal, "SIGTERM"):
                    signal.signal(signal.SIGTERM, prev_sigterm)

        comparison: dict[str, Any] | None = None
        comparison_path: Path | None = None
        if args.receipt == "review":
            comparison = build_review_comparison(
                selected_providers,
                member_results,
                cwd=cwd,
            )
            comparison_path = fanout_dir / "comparison.json"
            _write_json_atomic(comparison_path, comparison)

        fanout_status, exit_code = aggregate_fanout_outcome(
            selected_providers,
            member_results,
            receipt_preset=args.receipt,
            interrupted=interrupted,
        )

        ok_count = sum(1 for p in selected_providers if member_results[p]["member_ok"])
        _stop_mux_once(
            status=fanout_status,
            exit_code=exit_code,
            ok_count=ok_count,
            consensus_verdict=(comparison["consensus_verdict"] if comparison else None),
        )

        elapsed_total = round(max(0.0, time.monotonic() - started_mono), 2)
        inline_budgets = allocate_inline_report_budgets(
            selected_providers,
            {p: int(member_results[p]["report_bytes"]) for p in selected_providers},
            int(args.max_inline_bytes),
        )

        # Record per-member inline truncation metadata
        for prov in selected_providers:
            raw_bytes = int(member_results[prov]["report_bytes"])
            member_results[prov]["inline_budget_bytes"] = int(inline_budgets[prov])
            member_results[prov]["inline_truncated"] = raw_bytes > int(inline_budgets[prov])

        report_path = fanout_dir / "report.md"
        receipt_all_valid: bool | None = (
            bool(comparison["all_receipts_valid"]) if comparison is not None else None
        )
        receipt_errors_all = {
            p: member_results[p]["receipt_errors"]
            for p in selected_providers
            if member_results[p]["receipt_errors"]
        }

        meta_payload: dict[str, Any] = {
            "run_kind": "fanout",
            "fanout_id": fanout_id,
            "status": fanout_status,
            "exit_code": exit_code,
            "started_at": started_epoch,
            "ended_at": time.time(),
            "elapsed_seconds": elapsed_total,
            "cwd": str(cwd),
            "mode": "read-only",
            "receipt": args.receipt,
            "receipt_valid": receipt_all_valid,
            "receipt_errors": receipt_errors_all,
            "ephemeral": bool(args.ephemeral),
            "cancelled": bool(interrupted),
            "watchdog_timeout": bool(watchdog_timed_out),
            "providers": list(selected_providers),
            "resolution": resolution,
            "ignored_flags": ignored_flags,
            "ignored_overrides": ignored_overrides,
            "fanout_dir": str(fanout_dir),
            "prompt_path": str(prompt_path),
            "report_path": str(report_path),
            "comparison_path": str(comparison_path) if comparison_path else None,
            "max_inline_bytes": int(args.max_inline_bytes),
            "children_ok": ok_count,
            "children_failed": len(selected_providers) - ok_count,
            "members": {p: _strip_transient_member_fields(member_results[p]) for p in selected_providers},
        }
        if comparison is not None:
            meta_payload["comparison"] = comparison

        text_output = _render_fanout_text_output(
            meta=meta_payload,
            member_results=member_results,
            comparison=comparison,
            inline_budgets=inline_budgets,
        )
        _write_text_utf8_lf(report_path, text_output)
        _write_json_atomic(fanout_dir / "meta.json", meta_payload)

        if as_json:
            print(json.dumps(meta_payload, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(text_output)
            sys.stdout.flush()

        return exit_code
    except Exception as exc:
        ok_count = sum(1 for p in selected_providers if (member_results.get(p) or {}).get("member_ok"))
        _stop_mux_once(
            status="error",
            exit_code=int(ExitCode.ERROR),
            ok_count=ok_count,
        )
        err_meta: dict[str, Any] = {
            "run_kind": "fanout",
            "fanout_id": fanout_id,
            "status": "error",
            "exit_code": int(ExitCode.ERROR),
            "error": str(exc),
            "started_at": started_epoch,
            "ended_at": time.time(),
            "elapsed_seconds": round(max(0.0, time.monotonic() - started_mono), 2),
            "cwd": str(cwd),
            "mode": "read-only",
            "receipt": args.receipt,
            "providers": list(selected_providers),
            "fanout_dir": str(fanout_dir),
            "children_ok": ok_count,
            "children_failed": len(selected_providers) - ok_count,
            "members": {
                p: _strip_transient_member_fields(member_results[p])
                for p in selected_providers
                if p in member_results
            },
        }
        try:
            _write_json_atomic(fanout_dir / "meta.json", err_meta)
        except OSError:
            pass
        return _emit_error(
            str(exc),
            as_json=as_json,
            status="error",
            exit_code=int(ExitCode.ERROR),
            extra={"fanout_id": fanout_id, "fanout_dir": str(fanout_dir)},
        )
    finally:
        _stop_mux_once(
            status="error",
            exit_code=int(ExitCode.ERROR),
            ok_count=sum(1 for p in selected_providers if (member_results.get(p) or {}).get("member_ok")),
        )


# ---------------------------------------------------------------------------
# Unified maintenance helpers (`runs --all` & `prune --all` fanout awareness)
# ---------------------------------------------------------------------------


def _is_fanout_run_active(run_dir: Path) -> bool:
    """Return True if the fanout parent OR any member wrapper/CLI child PID is still alive."""
    meta = _read_json_safe(run_dir / "meta.json")
    live = _read_json_safe(run_dir / "live.json") or {}
    if meta is None and _pid_alive(live.get("wrapper_pid")):
        return True
    members_root = run_dir / "members"
    if members_root.is_dir():
        try:
            for mdir in members_root.iterdir():
                if not mdir.is_dir() or mdir.is_symlink():
                    continue
                mmeta = _read_json_safe(mdir / "meta.json")
                mlive = _read_json_safe(mdir / "live.json") or {}
                check_pids = (
                    mmeta is None
                    or meta is None
                    or str(mmeta.get("status") or "").lower() != "ok"
                )
                if not check_pids:
                    continue
                if _pid_alive(mlive.get("wrapper_pid")) or _pid_alive(mlive.get("child_pid")):
                    return True
        except OSError:
            pass
    return False


def collect_fanout_summary(run_dir: Path) -> dict[str, Any]:
    """Build a normalized summary dict for a single fanout run directory."""
    meta = _read_json_safe(run_dir / "meta.json")
    live = _read_json_safe(run_dir / "live.json") or {}
    running = _is_fanout_run_active(run_dir)
    started_at = _run_started_timestamp(run_dir)

    if isinstance(meta, dict):
        providers = list(meta.get("providers") or [])
        members = meta.get("members") if isinstance(meta.get("members"), dict) else {}
        member_states = {
            p: str((members.get(p) or {}).get("logical_status") or "unknown")
            for p in providers
        }
        return {
            "kind": "fanout",
            "provider": "fanout",
            "name": run_dir.name,
            "fanout_id": str(meta.get("fanout_id") or run_dir.name),
            "run_dir": str(run_dir),
            "running": running,
            "status": str(meta.get("status") or "done"),
            "exit_code": meta.get("exit_code"),
            "mode": str(meta.get("mode") or "read-only"),
            "receipt": meta.get("receipt"),
            "receipt_valid": meta.get("receipt_valid"),
            "providers": providers,
            "member_states": member_states,
            "children_ok": int(meta.get("children_ok") or 0),
            "children_failed": int(meta.get("children_failed") or 0),
            "elapsed_seconds": meta.get("elapsed_seconds"),
            "cwd": meta.get("cwd"),
            "started_at": started_at,
        }

    providers = list(live.get("providers") or [])
    return {
        "kind": "fanout",
        "provider": "fanout",
        "name": run_dir.name,
        "fanout_id": str(live.get("fanout_id") or run_dir.name),
        "run_dir": str(run_dir),
        "running": running,
        "status": "running" if running else "incomplete",
        "exit_code": None,
        "mode": str(live.get("mode") or "read-only"),
        "receipt": live.get("receipt"),
        "receipt_valid": None,
        "providers": providers,
        "member_states": {},
        "children_ok": 0,
        "children_failed": 0,
        "elapsed_seconds": None,
        "cwd": live.get("cwd"),
        "started_at": started_at,
    }


def _prune_fanout_root(
    runs_root: Path,
    *,
    days: float,
    keep: int,
    dry_run: bool,
) -> dict[str, Any]:
    if not runs_root.is_dir():
        return {
            "runs_root": str(runs_root),
            "exists": False,
            "removed": [],
            "total_bytes": 0,
            "kept_recent": 0,
            "skipped_active": 0,
        }

    dirs = [p for p in runs_root.iterdir() if _is_run_dir(p)]
    dirs.sort(key=_run_sort_key, reverse=True)
    cutoff = time.time() - (days * 86400.0)
    removed: list[tuple[Path, int]] = []
    skipped_active = 0
    kept_recent = 0

    for idx, d in enumerate(dirs):
        if _is_fanout_run_active(d):
            skipped_active += 1
            continue
        if idx < keep:
            kept_recent += 1
            continue
        if _run_started_timestamp(d) >= cutoff:
            continue
        size = _dir_size_bytes(d)
        if not dry_run:
            shutil.rmtree(d)
        removed.append((d, size))

    return {
        "runs_root": str(runs_root),
        "exists": True,
        "removed": removed,
        "total_bytes": sum(sz for _, sz in removed),
        "kept_recent": kept_recent,
        "skipped_active": skipped_active,
    }


def run_runs_all_with_fanout(
    args: argparse.Namespace,
    provider_configs: Mapping[str, ProviderOpsConfig],
) -> int:
    """List runs across all providers plus unified `runs/fanout`."""
    explicit_root = getattr(args, "runs_root", None)
    resolved_roots: dict[str, Path] = {}
    all_summaries: list[dict[str, Any]] = []

    for prov in SUPPORTED_PROVIDERS:
        cfg = provider_configs.get(prov)
        if cfg is None:
            continue
        root = (
            (Path(str(explicit_root)).expanduser() / prov).resolve()
            if explicit_root
            else resolve_provider_runs_root(prov)
        )
        resolved_roots[prov] = root
        if not root.is_dir():
            continue
        for d in [p for p in root.iterdir() if _is_run_dir(p)]:
            s = collect_run_summary(d, cfg)
            s["runs_root"] = str(root)
            all_summaries.append(s)

    fanout_root = (
        (Path(str(explicit_root)).expanduser() / FANOUT_RUNS_NAMESPACE).resolve()
        if explicit_root
        else resolve_fanout_runs_root()
    )
    resolved_roots[FANOUT_RUNS_NAMESPACE] = fanout_root
    fanout_summaries: list[dict[str, Any]] = []
    if fanout_root.is_dir():
        for d in [p for p in fanout_root.iterdir() if _is_run_dir(p)]:
            fs = collect_fanout_summary(d)
            fs["runs_root"] = str(fanout_root)
            fanout_summaries.append(fs)

    combined: list[tuple[str, dict[str, Any]]] = [
        ("provider", s) for s in all_summaries
    ] + [("fanout", fs) for fs in fanout_summaries]
    combined.sort(
        key=lambda item: (
            float(item[1].get("started_at") or 0.0),
            str(item[1].get("name") or ""),
            item[0],
        ),
        reverse=True,
    )
    if args.active:
        combined = [item for item in combined if item[1]["running"]]
    if args.limit and args.limit > 0:
        combined = combined[: args.limit]

    all_summaries = [item[1] for item in combined if item[0] == "provider"]
    fanout_summaries = [item[1] for item in combined if item[0] == "fanout"]

    if args.json:
        legacy_roots = {
            prov: str(leg)
            for prov in SUPPORTED_PROVIDERS
            if prov in resolved_roots
            and (leg := find_non_empty_legacy_root(prov, "runs", active_root=resolved_roots[prov]))
            is not None
        }
        print(
            json.dumps(
                {
                    "resolved_roots": {k: str(v) for k, v in resolved_roots.items()},
                    "legacy_roots": legacy_roots,
                    "runs": all_summaries,
                    "fanouts": fanout_summaries,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print("=== CLI-PAIR RUNS (--all) ===")
    for name, root in resolved_roots.items():
        print(f"root[{name}]: {root}")
    if not combined:
        label = "active " if args.active else ""
        print(f"No {label}runs found across resolved roots.")
    else:
        for entry_kind, entry in combined:
            if entry_kind == "fanout":
                state = "RUNNING" if entry["running"] else f"DONE ({entry['status']})"
                ms = entry.get("member_states") or {}
                detail = (
                    " ".join(f"{p}={st}" for p, st in ms.items())
                    if ms
                    else ",".join(entry.get("providers") or [])
                )
                print(f"fanout | {entry['name']} | {state:<18} | {detail}")
            else:
                print(_format_run_line(entry, id_prefix="id", show_provider=True))
                if entry.get("worktree_path"):
                    print(f"  ↳ worktree: {entry['worktree_path']}")
    for prov in SUPPORTED_PROVIDERS:
        if prov in resolved_roots:
            _emit_legacy_hint_if_present(prov, "runs", resolved_roots[prov])
    return 0


def run_prune_all_with_fanout(
    args: argparse.Namespace,
    provider_configs: Mapping[str, ProviderOpsConfig],
) -> int:
    """Prune stale run logs across all providers plus atomic `runs/fanout` units."""
    if args.days < 0:
        raise ValueError("--days must be >= 0.")
    if args.keep < 0:
        raise ValueError("--keep must be >= 0.")

    explicit_root = getattr(args, "runs_root", None)
    header = "=== CLI-PAIR PRUNE --all (DRY RUN) ===" if args.dry_run else "=== CLI-PAIR PRUNE --all ==="
    print(header)
    print(f"policy: older than {args.days:g} day(s), keep newest {args.keep}")

    total_removed = 0
    total_bytes = 0
    verb = "would_remove" if args.dry_run else "removed"

    for prov in SUPPORTED_PROVIDERS:
        cfg = provider_configs.get(prov)
        if cfg is None:
            continue
        root = (
            (Path(str(explicit_root)).expanduser() / prov).resolve()
            if explicit_root
            else resolve_provider_runs_root(prov)
        )
        res = _prune_single_root(root, cfg, days=args.days, keep=args.keep, dry_run=args.dry_run)
        total_removed += len(res["removed"])
        total_bytes += res["total_bytes"]
        status_note = (
            f"{verb}={len(res['removed'])} ({_format_bytes(res['total_bytes'])}), "
            f"kept_recent={res['kept_recent']}, skipped_active={res['skipped_active']}, "
            f"skipped_worktree={res['skipped_worktree']}"
            if res["exists"]
            else "directory not present"
        )
        print(f"root[{prov}]: {root} -> {status_note}")
        for path, size in res["removed"]:
            print(f"  - [{prov}] {path.name} ({_format_bytes(size)})")

    fanout_root = (
        (Path(str(explicit_root)).expanduser() / FANOUT_RUNS_NAMESPACE).resolve()
        if explicit_root
        else resolve_fanout_runs_root()
    )
    fres = _prune_fanout_root(
        fanout_root,
        days=args.days,
        keep=args.keep,
        dry_run=args.dry_run,
    )
    total_removed += len(fres["removed"])
    total_bytes += fres["total_bytes"]
    fnote = (
        f"{verb}={len(fres['removed'])} ({_format_bytes(fres['total_bytes'])}), "
        f"kept_recent={fres['kept_recent']}, skipped_active={fres['skipped_active']}"
        if fres["exists"]
        else "directory not present"
    )
    print(f"root[fanout]: {fanout_root} -> {fnote}")
    for path, size in fres["removed"]:
        print(f"  - [fanout] {path.name} ({_format_bytes(size)})")

    print(
        f"total {verb}: {total_removed} run(s) "
        f"({_format_bytes(total_bytes)})"
    )
    return 0
