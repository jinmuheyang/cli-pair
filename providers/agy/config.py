"""Antigravity CLI (`agy`) binary discovery, effective settings builder, and network preflight."""

from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from pair_core.common import (
    RESERVED_GUARD_ENV_KEYS,
    _is_executable_file,
)

PROVIDER = "agy"
DEFAULT_BACKEND = "print"
SUPPORTED_BACKENDS: tuple[str, ...] = ("print", "stream")

CANDIDATE_AGY_BINS: tuple[str, ...] = (
    "~/.local/bin/agy",
    "/opt/homebrew/bin/agy",
    "/usr/local/bin/agy",
)

HEADLESS_DENY_RULES: tuple[str, ...] = (
    "mcp(*)",
    "execute_url(*)",
    "download_url(*)",
)

READ_ONLY_DENY_RULES: tuple[str, ...] = (
    "write_file(*)",
    "mcp(*)",
    "execute_url(*)",
    "download_url(*)",
    "read_url(*)",
)

READ_ONLY_ALLOW_COMMANDS: tuple[str, ...] = (
    "command(git status)",
    "command(git diff)",
    "command(git log)",
    "command(git show)",
    "command(git rev-parse)",
    "command(git branch --show-current)",
    "command(git branch --list)",
    "command(ls)",
    "command(wc)",
    "command(rg)",
    "command(head)",
    "command(tail)",
)

_UNSAFE_READ_ONLY_USER_ALLOWS: frozenset[str] = frozenset(
    {
        "command(*)",
        "command(regex:.*)",
        "command(regex:.+)",
        "unsandboxed(*)",
    }
)

_DEFAULT_PREFLIGHT_URL = "https://generativelanguage.googleapis.com"


def _windows_candidate_agy_bins() -> list[str]:
    candidates: list[str] = []
    user_profile = os.environ.get("USERPROFILE")
    local_app_data = os.environ.get("LOCALAPPDATA")
    app_data = os.environ.get("APPDATA")
    scoop_root = os.environ.get("SCOOP")

    if user_profile:
        up = Path(user_profile)
        candidates.append(str(up / ".local" / "bin" / "agy.exe"))
        candidates.append(str(up / "scoop" / "shims" / "agy.exe"))
    if local_app_data:
        lad = Path(local_app_data)
        candidates.extend(
            [
                str(lad / "Programs" / "Antigravity" / "agy.exe"),
                str(lad / "Microsoft" / "WinGet" / "Links" / "agy.exe"),
            ]
        )
    if scoop_root:
        candidates.append(str(Path(scoop_root) / "shims" / "agy.exe"))
    if app_data:
        npm_dir = Path(app_data) / "npm"
        candidates.extend([str(npm_dir / "agy.exe"), str(npm_dir / "agy.cmd")])
    return candidates


def find_agy_bin(explicit_bin: str | None = None) -> str:
    """Resolve the local Antigravity CLI (`agy`) executable path."""
    if explicit_bin:
        expanded = str(Path(explicit_bin).expanduser())
        if _is_executable_file(expanded):
            return expanded
        raise FileNotFoundError(f"Specified --agy-bin is not an executable file: {expanded}")

    env_bin = os.environ.get("AGY_BIN")
    if env_bin:
        expanded = str(Path(env_bin).expanduser())
        if _is_executable_file(expanded):
            return expanded
        raise FileNotFoundError(f"AGY_BIN is not an executable file: {expanded}")

    if sys.platform == "win32":
        found_exe = shutil.which("agy.exe")
        if found_exe:
            return found_exe
        found = shutil.which("agy")
        if found and _is_executable_file(found):
            return found
        for candidate in _windows_candidate_agy_bins():
            if _is_executable_file(candidate):
                return candidate
    else:
        found = shutil.which("agy")
        if found:
            return found
        for candidate in CANDIDATE_AGY_BINS:
            expanded = str(Path(candidate).expanduser())
            if _is_executable_file(expanded):
                return expanded

    raise FileNotFoundError(
        "Could not find `agy` CLI in PATH or standard install locations "
        "(~/.local/bin, Homebrew, WinGet, Scoop). Set --agy-bin or AGY_BIN."
    )


def _user_settings_path(override_path: Path | None = None) -> Path:
    if override_path is not None:
        return override_path
    env_override = os.environ.get("AGY_SETTINGS_PATH", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    return Path.home() / ".gemini" / "antigravity-cli" / "settings.json"


def _load_base_user_settings(override_path: Path | None = None) -> dict[str, Any]:
    path = _user_settings_path(override_path)
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_settings_arg(settings_arg: str | dict[str, Any] | None) -> dict[str, Any] | None:
    if settings_arg is None:
        return None
    if isinstance(settings_arg, dict):
        return copy.deepcopy(settings_arg)
    raw = str(settings_arg).strip()
    if not raw:
        return None
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON passed to --settings: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("--settings JSON must be an object.")
        return parsed
    p = Path(raw).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"--settings file does not exist: {p}")
    try:
        parsed = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to parse --settings JSON file {p}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"--settings JSON root must be an object: {p}")
    return parsed


def _merge_unique(base: list[str], extra: Any) -> list[str]:
    out = list(base)
    if isinstance(extra, list):
        for item in extra:
            if isinstance(item, str) and item.strip() and item.strip() not in out:
                out.append(item.strip())
    return out


def _normalize_agy_path_rule(path: Path) -> str:
    raw = str(path.resolve())
    if sys.platform == "win32":
        raw = raw.replace("\\", "/")
        if len(raw) >= 2 and raw[1] == ":":
            raw = raw[2:]
    return f"read_file({raw})"


def _validate_user_settings_override(
    parsed_user: dict[str, Any],
    mode: str,
    *,
    allow_desktop: bool,
    no_sandbox: bool,
) -> None:
    env_tbl = parsed_user.get("env")
    if isinstance(env_tbl, dict):
        for k in env_tbl:
            if str(k).strip().upper() in RESERVED_GUARD_ENV_KEYS:
                raise ValueError(
                    f"--settings env may not override reserved recursion-guard variable {k!r}."
                )

    if mode == "read-only":
        if "agentMode" in parsed_user and parsed_user["agentMode"] != "":
            raise ValueError(
                "--settings may not set agentMode other than '' in read-only mode."
            )
        if parsed_user.get("toolPermission") in ("always-proceed", "proceed-in-sandbox"):
            raise ValueError(
                "--settings may not weaken toolPermission in read-only mode."
            )
        if parsed_user.get("allowNonWorkspaceAccess") is True:
            raise ValueError(
                "--settings may not enable allowNonWorkspaceAccess in read-only mode."
            )
        if not no_sandbox and parsed_user.get("enableTerminalSandbox") is False:
            raise ValueError(
                "--settings may not disable enableTerminalSandbox while sandbox is active; pass --no-sandbox explicitly."
            )
        perms = parsed_user.get("permissions")
        if isinstance(perms, dict):
            allowed_exact = set(READ_ONLY_ALLOW_COMMANDS)
            for rule in perms.get("allow") or []:
                r_str = str(rule).strip()
                if r_str not in allowed_exact:
                    raise ValueError(
                        f"--settings permissions.allow entry {r_str!r} is disallowed in read-only mode "
                        "(only built-in read-only commands, --image, and --add-dir are permitted)."
                    )
    elif mode == "workspace-write":
        if parsed_user.get("toolPermission") == "always-proceed":
            raise ValueError(
                "--settings may not set toolPermission='always-proceed' in workspace-write mode; use --mode full-access."
            )
        if not no_sandbox and parsed_user.get("enableTerminalSandbox") is False:
            raise ValueError(
                "--settings may not disable enableTerminalSandbox while sandbox is active; pass --no-sandbox explicitly."
            )

    if not allow_desktop:
        perms = parsed_user.get("permissions")
        if isinstance(perms, dict):
            for rule in perms.get("allow") or []:
                r_str = str(rule).strip()
                if r_str.startswith(("mcp(", "execute_url(", "download_url(")):
                    raise ValueError(
                        f"--settings permissions.allow entry {r_str!r} conflicts with headless isolation; pass --allow-desktop explicitly."
                    )


def _check_persistent_user_settings_conflicts(
    base_user: dict[str, Any],
    mode: str,
) -> None:
    """Fail closed in read-only mode if user-global settings.json carries unsafe global overrides or broad allows."""
    if mode != "read-only":
        return
    if base_user.get("toolPermission") == "always-proceed":
        raise ValueError(
            "Persistent ~/.gemini/antigravity-cli/settings.json sets toolPermission='always-proceed', "
            "which conflicts with fail-closed read-only containment. Lower toolPermission before running `agy` in read-only mode."
        )
    perms = base_user.get("permissions")
    if not isinstance(perms, dict):
        return
    allows = perms.get("allow")
    if not isinstance(allows, list):
        return
    for rule in allows:
        r_str = str(rule).strip()
        if r_str in _UNSAFE_READ_ONLY_USER_ALLOWS:
            raise ValueError(
                f"Persistent ~/.gemini/antigravity-cli/settings.json contains broad allow rule {r_str!r}, "
                "which can weaken read-only containment if merged by `agy --settings`. "
                "Narrow that rule in settings.json before running `agy` in read-only mode."
            )


def build_effective_settings(
    mode: str,
    cwd: Path,
    *,
    images: list[Path] | None = None,
    extra_dirs: list[Path] | None = None,
    allow_desktop: bool = False,
    no_sandbox: bool = False,
    user_settings: str | dict[str, Any] | None = None,
    base_user_settings_path: Path | None = None,
) -> dict[str, Any]:
    """Build wrapper-owned `effective_settings.json` for `agy --settings <path>`.

    Key guarantees (Contract §3.3):
    - `read-only` ALWAYS pins `agentMode: ""` (preventing silent `auto` mode fallback),
      `toolPermission: "request-review"`, `allowNonWorkspaceAccess: False`,
      `enableTerminalSandbox: not no_sandbox`, `artifactReviewPolicy: "always-proceed"`,
      `disableSlashCommands: True`, hard denies `write_file(*)`, `mcp(*)`, `execute_url(*)`,
      `download_url(*)`, `read_url(*)`, and unions the user's own `permissions.deny` rules.
    - `workspace-write` pins `agentMode: "accept-edits"`, `toolPermission: "proceed-in-sandbox"`,
      `enableTerminalSandbox: not no_sandbox`, `allowNonWorkspaceAccess: False`, and headless denies
      unless `--allow-desktop` is explicitly passed.
    - `full-access` sets `artifactReviewPolicy: "always-proceed"` and preserves user `permissions.deny`.
    - Image attachments (`--image`) add targeted `read_file(<abs>)` allow rules.
    """
    del cwd
    if mode not in ("workspace-write", "read-only", "full-access"):
        raise ValueError(f"Unsupported mode: {mode}")

    base_user = _load_base_user_settings(base_user_settings_path)
    _check_persistent_user_settings_conflicts(base_user, mode)

    parsed_override = _parse_settings_arg(user_settings) or {}
    if parsed_override:
        _validate_user_settings_override(
            parsed_override,
            mode,
            allow_desktop=allow_desktop,
            no_sandbox=no_sandbox,
        )

    user_base_perms = base_user.get("permissions") if isinstance(base_user.get("permissions"), dict) else {}
    override_perms = (
        parsed_override.get("permissions") if isinstance(parsed_override.get("permissions"), dict) else {}
    )

    image_allow_rules = [_normalize_agy_path_rule(p) for p in (images or [])]
    extra_dir_read_rules = [_normalize_agy_path_rule(d) for d in (extra_dirs or [])]

    effective: dict[str, Any] = copy.deepcopy(parsed_override)
    effective["artifactReviewPolicy"] = "always-proceed"
    effective["disableSlashCommands"] = True

    if mode == "read-only":
        effective["agentMode"] = ""
        effective["enableTerminalSandbox"] = not no_sandbox
        effective["toolPermission"] = "request-review"
        effective["allowNonWorkspaceAccess"] = False

        deny_rules = _merge_unique(list(READ_ONLY_DENY_RULES), user_base_perms.get("deny"))
        deny_rules = _merge_unique(deny_rules, override_perms.get("deny"))

        allow_rules = _merge_unique(list(READ_ONLY_ALLOW_COMMANDS), image_allow_rules)
        allow_rules = _merge_unique(allow_rules, extra_dir_read_rules)
        allow_rules = _merge_unique(allow_rules, override_perms.get("allow"))

        perms_obj: dict[str, Any] = {"deny": deny_rules, "allow": allow_rules}
        if isinstance(override_perms.get("ask"), list) and override_perms["ask"]:
            perms_obj["ask"] = _merge_unique([], override_perms["ask"])
        effective["permissions"] = perms_obj

    elif mode == "workspace-write":
        effective["agentMode"] = "accept-edits"
        effective["enableTerminalSandbox"] = not no_sandbox
        effective["toolPermission"] = "proceed-in-sandbox"
        effective["allowNonWorkspaceAccess"] = False

        base_deny = [] if allow_desktop else list(HEADLESS_DENY_RULES)
        deny_rules = _merge_unique(base_deny, user_base_perms.get("deny"))
        deny_rules = _merge_unique(deny_rules, override_perms.get("deny"))

        allow_rules = _merge_unique(image_allow_rules, override_perms.get("allow"))
        perms_obj = {}
        if deny_rules:
            perms_obj["deny"] = deny_rules
        if allow_rules:
            perms_obj["allow"] = allow_rules
        if isinstance(override_perms.get("ask"), list) and override_perms["ask"]:
            perms_obj["ask"] = _merge_unique([], override_perms["ask"])
        if perms_obj:
            effective["permissions"] = perms_obj

    else:  # full-access
        deny_rules = _merge_unique([], user_base_perms.get("deny"))
        deny_rules = _merge_unique(deny_rules, override_perms.get("deny"))
        allow_rules = _merge_unique(image_allow_rules, override_perms.get("allow"))
        perms_obj = {}
        if deny_rules:
            perms_obj["deny"] = deny_rules
        if allow_rules:
            perms_obj["allow"] = allow_rules
        if perms_obj:
            effective["permissions"] = perms_obj

    return effective


def summarize_effective_settings(effective: dict[str, Any]) -> dict[str, Any]:
    """Return a sanitized metadata summary of effective agy settings for `meta.json`."""
    perms = effective.get("permissions") if isinstance(effective.get("permissions"), dict) else {}
    return {
        "agentMode": effective.get("agentMode"),
        "toolPermission": effective.get("toolPermission"),
        "enableTerminalSandbox": effective.get("enableTerminalSandbox"),
        "allowNonWorkspaceAccess": effective.get("allowNonWorkspaceAccess"),
        "artifactReviewPolicy": effective.get("artifactReviewPolicy"),
        "disableSlashCommands": effective.get("disableSlashCommands"),
        "deny_count": len(perms.get("deny") or []),
        "allow_count": len(perms.get("allow") or []),
    }


def _sanitize_preflight_target(raw_url: str) -> tuple[str | None, str | None]:
    """Validate an HTTPS preflight URL and return `(sanitized_host, error_message)` without credentials/query."""
    try:
        parsed = urllib.parse.urlparse(raw_url)
    except ValueError:
        return None, "AGY_PREFLIGHT_URL is not a valid https:// URL."
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return None, "AGY_PREFLIGHT_URL must be an https:// URL with a valid hostname."
    try:
        port = parsed.port
    except ValueError:
        return None, "AGY_PREFLIGHT_URL contains an invalid port."
    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    sanitized = f"{host}:{port}" if port is not None else host
    return sanitized, None


def _sanitize_network_error(exc: Exception) -> str:
    """Return a generic error class/OS reason without echoing any URL path, query, fragment, or credentials."""
    inner: Any = exc.reason if isinstance(exc, urllib.error.URLError) and getattr(exc, "reason", None) is not None else exc
    if isinstance(inner, OSError):
        cls_name = type(inner).__name__
        if inner.strerror:
            return f"{cls_name}: {inner.strerror}"
        return cls_name
    if isinstance(inner, BaseException):
        return type(inner).__name__
    return type(exc).__name__


def preflight_network_check(timeout: float = 5.0) -> tuple[bool, str]:
    """Verify basic HTTPS reachability before launching `agy` (never exposes URL credentials/query/path)."""
    target = os.environ.get("AGY_PREFLIGHT_URL", "").strip() or _DEFAULT_PREFLIGHT_URL
    sanitized_host, url_err = _sanitize_preflight_target(target)
    if url_err or not sanitized_host:
        return False, url_err or "Invalid AGY_PREFLIGHT_URL."
    req = urllib.request.Request(target, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return True, f"HTTPS reachable ({resp.status}) at {sanitized_host}"
    except urllib.error.HTTPError as exc:
        # Any HTTP status code confirms TLS + network connectivity
        return True, f"HTTPS reachable (HTTP {exc.code}) at {sanitized_host}"
    except Exception as exc:
        safe_detail = _sanitize_network_error(exc)
        return False, f"Cannot reach {sanitized_host}: {safe_detail}"


def inspect_config() -> dict[str, Any]:
    """Read-only inspection of `~/.gemini/antigravity-cli/settings.json` (or `AGY_SETTINGS_PATH`)."""
    config_path = _user_settings_path()
    config_exists = config_path.is_file()

    warnings: list[str] = []
    errors: list[str] = []
    notes: list[str] = []
    base_user: dict[str, Any] = {}

    if config_exists:
        try:
            parsed = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"Invalid JSON in {config_path}: {exc}")
        else:
            if not isinstance(parsed, dict):
                errors.append(f"Expected a JSON object in {config_path}.")
            else:
                base_user = parsed

    if base_user:
        try:
            _check_persistent_user_settings_conflicts(base_user, "read-only")
        except ValueError as exc:
            warnings.append(
                f"read-only runs will fail closed: {exc} Update {config_path} to tighten this setting."
            )
            # Also surface broad allow conflicts if toolPermission triggered first.
            if base_user.get("toolPermission") == "always-proceed":
                without_tp = {k: v for k, v in base_user.items() if k != "toolPermission"}
                try:
                    _check_persistent_user_settings_conflicts(without_tp, "read-only")
                except ValueError as exc2:
                    warnings.append(
                        f"read-only runs will fail closed: {exc2} Update {config_path} to tighten this setting."
                    )

        if base_user.get("enableTerminalSandbox") is False:
            notes.append(
                "User settings set enableTerminalSandbox=false; wrapper will re-enable OS terminal sandbox "
                "per run unless --no-sandbox is explicitly passed."
            )

    if sys.platform == "win32":
        warnings.append(
            "OS terminal sandbox may be unavailable on Windows "
            "(sandbox_degraded=true; workspace-write commands can be auto-denied unless --no-sandbox is approved)."
        )

    return {
        "config_path": str(config_path),
        "config_exists": config_exists,
        "warnings": warnings,
        "errors": errors,
        "notes": notes,
    }
