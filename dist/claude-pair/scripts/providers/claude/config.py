"""Claude Code CLI discovery, settings/sandbox policy builder, and HTTPS network preflight."""

from __future__ import annotations

import copy
import json
import os
import platform
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from pair_core.common import RESERVED_GUARD_ENV_KEYS, _is_executable_file

PROVIDER = "claude"
DEFAULT_BACKEND = "print"

CANDIDATE_CLAUDE_BINS: tuple[str, ...] = (
    "~/.local/bin/claude",
    "/opt/homebrew/bin/claude",
    "/usr/local/bin/claude",
)

# Wrapper-managed worktrees replace Claude's built-in worktree tools; Chrome/browser MCP
# servers are isolated by default via `--no-chrome` and `--strict-mcp-config` unless
# `--allow-desktop` is explicitly passed.
HEADLESS_BLOCKED_TOOLS: tuple[str, ...] = (
    "EnterWorktree",
    "ExitWorktree",
)

READ_ONLY_DISALLOWED_TOOLS: tuple[str, ...] = (
    "Edit",
    "Write",
    "NotebookEdit",
    "EnterWorktree",
    "ExitWorktree",
)

READ_ONLY_ALLOWED_TOOLS: tuple[str, ...] = (
    "Read",
    "Glob",
    "Grep",
    "Bash(git diff)",
    "Bash(git diff *)",
    "Bash(git log)",
    "Bash(git log *)",
    "Bash(git status)",
    "Bash(git status *)",
    "Bash(git show)",
    "Bash(git show *)",
    "Bash(git rev-parse *)",
    "Bash(git branch --show-current)",
    "Bash(git branch --list)",
    "Bash(git branch --list *)",
    "Bash(ls)",
    "Bash(ls *)",
    "Bash(wc *)",
    "Bash(rg *)",
)

_CLOUD_PROVIDER_ENV_FLAGS: tuple[str, ...] = (
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)

_TRUTHY_VALUES: frozenset[str] = frozenset({"1", "true", "yes"})
_DEFAULT_ANTHROPIC_TARGET = "https://api.anthropic.com/v1/messages"


def _windows_candidate_claude_bins() -> list[str]:
    candidates: list[str] = []
    user_profile = os.environ.get("USERPROFILE")
    local_app_data = os.environ.get("LOCALAPPDATA")
    app_data = os.environ.get("APPDATA")
    program_files = os.environ.get("ProgramFiles") or os.environ.get("PROGRAMFILES")
    scoop_root = os.environ.get("SCOOP")

    if user_profile:
        up = Path(user_profile)
        candidates.append(str(up / ".local" / "bin" / "claude.exe"))
    if local_app_data:
        lad = Path(local_app_data)
        candidates.extend(
            [
                str(lad / "Programs" / "Claude" / "claude.exe"),
                str(lad / "Programs" / "Anthropic" / "Claude" / "claude.exe"),
                str(lad / "Microsoft" / "WinGet" / "Links" / "claude.exe"),
            ]
        )
    if scoop_root:
        candidates.append(str(Path(scoop_root) / "shims" / "claude.exe"))
    if user_profile:
        candidates.append(str(Path(user_profile) / "scoop" / "shims" / "claude.exe"))
    if program_files:
        candidates.append(str(Path(program_files) / "Claude" / "claude.exe"))
    if app_data:
        npm_dir = Path(app_data) / "npm"
        candidates.extend([str(npm_dir / "claude.exe"), str(npm_dir / "claude.cmd")])
    return candidates


def _unwrap_windows_claude_exe(shim_path: Path) -> str:
    """Resolve a Windows .cmd/.bat shim to its native claude.exe when available."""
    if shim_path.suffix.lower() not in (".cmd", ".bat"):
        return str(shim_path)
    sibling_exe = shim_path.with_suffix(".exe")
    if sibling_exe.is_file():
        return str(sibling_exe)
    if shim_path.name.lower() not in ("claude.cmd", "claude.bat"):
        return str(shim_path)

    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        pkg_names = ("claude-code-win32-arm64", "claude-code-win32-x64")
    else:
        pkg_names = ("claude-code-win32-x64", "claude-code-win32-arm64")

    parent = shim_path.parent
    candidates = [
        parent / "node_modules" / "@anthropic-ai" / "claude-code" / "claude.exe",
        parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe",
    ]
    for pkg in pkg_names:
        candidates.extend(
            [
                parent
                / "node_modules"
                / "@anthropic-ai"
                / "claude-code"
                / "node_modules"
                / "@anthropic-ai"
                / pkg
                / "claude.exe",
                parent / "node_modules" / "@anthropic-ai" / pkg / "claude.exe",
            ]
        )
    for exe in candidates:
        if exe.is_file():
            return str(exe)
    return str(shim_path)


def find_claude_bin(explicit_bin: str | None = None) -> str:
    """Resolve the local Claude Code CLI executable path."""
    if explicit_bin:
        expanded = str(Path(explicit_bin).expanduser())
        if _is_executable_file(expanded):
            return expanded
        raise FileNotFoundError(f"Specified --claude-bin is not an executable file: {expanded}")

    env_bin = os.environ.get("CLAUDE_BIN")
    if env_bin:
        expanded = str(Path(env_bin).expanduser())
        if _is_executable_file(expanded):
            return expanded
        raise FileNotFoundError(f"CLAUDE_BIN is not an executable file: {expanded}")

    if sys.platform == "win32":
        found_exe = shutil.which("claude.exe")
        if found_exe:
            return found_exe
        found = shutil.which("claude")
        if found and _is_executable_file(found):
            return _unwrap_windows_claude_exe(Path(found))
        for candidate in _windows_candidate_claude_bins():
            if _is_executable_file(candidate):
                return _unwrap_windows_claude_exe(Path(candidate))
    else:
        found = shutil.which("claude")
        if found:
            return found
        for candidate in CANDIDATE_CLAUDE_BINS:
            expanded = str(Path(candidate).expanduser())
            if _is_executable_file(expanded):
                return expanded

    raise FileNotFoundError(
        "Could not find `claude` CLI in PATH or standard macOS/Linux/Windows install locations "
        "(~/.local/bin, Homebrew, WinGet, Scoop, or npm). Set --claude-bin or CLAUDE_BIN."
    )


def _is_truthy(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return False
    return str(val).strip().lower() in _TRUTHY_VALUES


def _deep_merge_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy of `base` with `override` recursively merged on top."""
    merged: dict[str, Any] = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge_dicts(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def _merge_unique_str_list(primary: list[str], extra: Any) -> list[str]:
    result = list(primary)
    if isinstance(extra, list):
        for item in extra:
            if isinstance(item, str) and item and item not in result:
                result.append(item)
    return result


def _user_settings_path() -> Path:
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    if config_dir and config_dir.strip():
        return Path(config_dir).expanduser() / "settings.json"
    return Path.home() / ".claude" / "settings.json"


def _load_base_user_settings() -> dict[str, Any]:
    path = _user_settings_path()
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_settings_arg(settings_arg: str | dict[str, Any] | None) -> dict[str, Any] | None:
    """Parse an explicit `--settings` argument (JSON object string, file path, or dict)."""
    if settings_arg is None:
        return None
    if isinstance(settings_arg, dict):
        return copy.deepcopy(settings_arg)
    raw = str(settings_arg).strip()
    if not raw:
        return None

    # Inline JSON literal
    if raw.startswith(("{", "[")):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid inline JSON for --settings: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("--settings JSON must decode to an object.")
        return parsed

    # File path
    path = Path(raw).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"Settings file does not exist: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"Could not read --settings file {path}: {exc}") from exc
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in --settings file {path}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"--settings file {path} must contain a JSON object.")
    return parsed


def load_claude_settings(settings_arg: str | None = None) -> dict[str, Any]:
    """Load `~/.claude/settings.json` merged with an optional explicit `--settings` path/JSON."""
    base = _load_base_user_settings()
    explicit = _parse_settings_arg(settings_arg)
    if explicit is None:
        return base
    return _deep_merge_dicts(base, explicit)


def _is_path_within(candidate: str, allowed_roots: list[str]) -> bool:
    """Return True if candidate path resolves inside any of allowed_roots."""
    try:
        cand_path = Path(candidate).expanduser().resolve()
    except OSError:
        return False
    for root in allowed_roots:
        try:
            root_path = Path(root).expanduser().resolve()
            cand_path.relative_to(root_path)
            return True
        except (OSError, ValueError):
            continue
    return False


def _validate_user_settings_against_policy(
    parsed_user: dict[str, Any],
    *,
    mode: str,
    sandbox_base: dict[str, Any] | None,
) -> None:
    """Reject explicit `--settings` overrides that weaken wrapper sandbox or reserved guard env keys."""
    env_tbl = parsed_user.get("env")
    if isinstance(env_tbl, dict):
        for k in env_tbl:
            if str(k).strip().upper() in RESERVED_GUARD_ENV_KEYS:
                raise ValueError(
                    f"--settings env may not override reserved recursion-guard variable {k!r}."
                )

    if sandbox_base is None:
        return

    user_sb = parsed_user.get("sandbox")
    if user_sb is None:
        return
    if not isinstance(user_sb, dict):
        raise ValueError("--settings 'sandbox' must be a JSON object.")

    if user_sb.get("enabled") is False:
        raise ValueError(
            "--settings may not disable sandbox.enabled while wrapper sandbox is active; pass --no-sandbox explicitly."
        )

    if mode == "read-only" and user_sb.get("autoAllowBashIfSandboxed") is True:
        raise ValueError(
            "--settings may not enable sandbox.autoAllowBashIfSandboxed in read-only mode; pass --no-sandbox explicitly."
        )

    user_net = user_sb.get("network")
    if isinstance(user_net, dict):
        if user_net.get("allowLocalBinding") is True:
            raise ValueError(
                "--settings may not enable sandbox.network.allowLocalBinding while wrapper sandbox is active; pass --no-sandbox explicitly."
            )
        if mode == "read-only" and "allowedDomains" in user_net:
            user_domains = user_net.get("allowedDomains")
            if not isinstance(user_domains, list) or len(user_domains) > 0:
                raise ValueError(
                    "--settings may not allow sandbox.network.allowedDomains in read-only mode; pass --no-sandbox explicitly."
                )

    user_fs = user_sb.get("filesystem")
    if isinstance(user_fs, dict):
        user_allow_write = user_fs.get("allowWrite")
        if user_allow_write is not None:
            if not isinstance(user_allow_write, list):
                raise ValueError("--settings 'sandbox.filesystem.allowWrite' must be a list.")
            if mode == "read-only" and len(user_allow_write) > 0:
                raise ValueError(
                    "--settings may not set sandbox.filesystem.allowWrite in read-only mode; pass --no-sandbox explicitly."
                )
            base_allow = sandbox_base["sandbox"]["filesystem"].get("allowWrite", [])
            for raw_entry in user_allow_write:
                entry = str(raw_entry).strip()
                if not entry or not _is_path_within(entry, base_allow):
                    raise ValueError(
                        f"--settings sandbox.filesystem.allowWrite entry {raw_entry!r} escapes workspace boundary; "
                        "use --add-dir or pass --no-sandbox explicitly."
                    )


def build_effective_settings(
    mode: str,
    cwd: Path,
    *,
    extra_dirs: list[Path] | None = None,
    user_settings: str | dict[str, Any] | None = None,
    disable_sandbox: bool = False,
    guard_env: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Build merged effective settings combining wrapper OS sandbox policy, guard env, and optional `--settings`.

    On POSIX systems (`sys.platform != "win32"`) when `disable_sandbox` is False:
    - `workspace-write`: enables OS sandbox allowing writes inside `cwd` and `extra_dirs`.
    - `read-only`: enables OS sandbox denying writes inside `cwd` and disabling Bash auto-allow.
    - `full-access`: applies no forced sandbox override.

    Wrapper-owned sandbox keys and all 7 reserved guard env keys (`RESERVED_GUARD_ENV_KEYS`)
    are authoritative and cannot be weakened or spoofed via `--settings`.
    """
    if mode not in ("workspace-write", "read-only", "full-access"):
        raise ValueError(f"Unsupported mode: {mode}")

    parsed_user = _parse_settings_arg(user_settings)
    sandbox_base: dict[str, Any] | None = None

    if sys.platform != "win32" and not disable_sandbox:
        if mode == "workspace-write":
            allow_write: list[str] = [str(cwd)]
            for extra in extra_dirs or []:
                extra_str = str(extra)
                if extra_str not in allow_write:
                    allow_write.append(extra_str)
            sandbox_base = {
                "sandbox": {
                    "enabled": True,
                    "autoAllowBashIfSandboxed": True,
                    "filesystem": {
                        "allowWrite": allow_write,
                    },
                    "network": {
                        "allowLocalBinding": False,
                    },
                }
            }
        elif mode == "read-only":
            sandbox_base = {
                "sandbox": {
                    "enabled": True,
                    "autoAllowBashIfSandboxed": False,
                    "filesystem": {
                        "denyWrite": [str(cwd)],
                    },
                    "network": {
                        "allowLocalBinding": False,
                        "allowedDomains": [],
                    },
                }
            }

    if parsed_user is not None:
        _validate_user_settings_against_policy(parsed_user, mode=mode, sandbox_base=sandbox_base)

    merged: dict[str, Any] | None
    if sandbox_base is None:
        merged = copy.deepcopy(parsed_user) if parsed_user is not None else None
    elif parsed_user is None:
        merged = copy.deepcopy(sandbox_base)
    else:
        merged = _deep_merge_dicts(sandbox_base, parsed_user)
        # Re-assert wrapper-owned sandbox keys authoritatively
        sandbox_tbl = merged.get("sandbox")
        if not isinstance(sandbox_tbl, dict):
            sandbox_tbl = copy.deepcopy(sandbox_base["sandbox"])
            merged["sandbox"] = sandbox_tbl
        sandbox_tbl["enabled"] = True
        sandbox_tbl["autoAllowBashIfSandboxed"] = sandbox_base["sandbox"]["autoAllowBashIfSandboxed"]

        fs_tbl = sandbox_tbl.get("filesystem")
        if not isinstance(fs_tbl, dict):
            fs_tbl = {}
            sandbox_tbl["filesystem"] = fs_tbl
        base_fs = sandbox_base["sandbox"]["filesystem"]
        if "allowWrite" in base_fs:
            fs_tbl["allowWrite"] = _merge_unique_str_list(base_fs["allowWrite"], fs_tbl.get("allowWrite"))
        if "denyWrite" in base_fs:
            fs_tbl["denyWrite"] = _merge_unique_str_list(base_fs["denyWrite"], fs_tbl.get("denyWrite"))

        net_tbl = sandbox_tbl.get("network")
        if not isinstance(net_tbl, dict):
            net_tbl = {}
            sandbox_tbl["network"] = net_tbl
        net_tbl["allowLocalBinding"] = False
        if mode == "read-only":
            net_tbl["allowedDomains"] = []

    if guard_env:
        if merged is None:
            merged = {}
        env_tbl = merged.get("env")
        if not isinstance(env_tbl, dict):
            env_tbl = {}
            merged["env"] = env_tbl
        for k, v in guard_env.items():
            env_tbl[k] = v

    return merged


def _extract_env_dict(settings: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(settings, dict):
        return {}
    env_tbl = settings.get("env")
    return env_tbl if isinstance(env_tbl, dict) else {}


def _lookup_effective_env(
    key: str,
    explicit_env: dict[str, Any],
    base_env: dict[str, Any],
) -> str | None:
    """Resolve an env var using precedence: explicit `--settings` env -> `os.environ` -> `~/.claude/settings.json` env."""
    for source in (explicit_env, os.environ, base_env):
        if key in source and source[key] is not None:
            raw = str(source[key]).strip()
            if raw:
                return raw
    return None


def resolve_preflight_targets(
    settings_arg: str | None = None,
) -> tuple[tuple[str, ...], str | None]:
    """Resolve HTTPS preflight target URLs and optional cloud-provider skip reason.

    Checks `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX`, and `CLAUDE_CODE_USE_FOUNDRY`
    across explicit `--settings` `env`, `os.environ`, and `~/.claude/settings.json` `env`.
    Resolves `ANTHROPIC_BASE_URL` with the same precedence, falling back to Anthropic's default
    messages endpoint.
    """
    explicit_settings = _parse_settings_arg(settings_arg)
    base_settings = _load_base_user_settings()
    explicit_env = _extract_env_dict(explicit_settings)
    base_env = _extract_env_dict(base_settings)

    for flag in _CLOUD_PROVIDER_ENV_FLAGS:
        val = _lookup_effective_env(flag, explicit_env, base_env)
        if _is_truthy(val):
            return (), f"{flag} is enabled; skipping direct Anthropic API preflight"

    base_url = _lookup_effective_env("ANTHROPIC_BASE_URL", explicit_env, base_env)
    if not base_url or not base_url.startswith(("http://", "https://")):
        return (_DEFAULT_ANTHROPIC_TARGET,), None

    trimmed = base_url.rstrip("/")
    parsed = urllib.parse.urlparse(trimmed)
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else trimmed
    messages_url = f"{trimmed}/messages" if trimmed.endswith("/v1") else f"{trimmed}/v1/messages"

    candidates: list[str] = []
    for url in (messages_url, trimmed, origin):
        if url and url not in candidates:
            candidates.append(url)
    return tuple(candidates), None


def preflight_network_check(
    timeout: float = 5.0,
    settings_arg: str | None = None,
) -> tuple[bool, str]:
    """Verify real HTTP(S) reachability to the configured Claude API endpoint before spawning Claude."""
    targets, skip_reason = resolve_preflight_targets(settings_arg=settings_arg)
    if skip_reason or not targets:
        return True, skip_reason or "preflight skipped"

    errors: list[str] = []
    for url in targets:
        host = urllib.parse.urlparse(url).hostname or url
        req = urllib.request.Request(url, headers={"User-Agent": "claude-pair-preflight/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return True, f"{host} reachable (HTTP {resp.status})"
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(256).decode("utf-8", errors="replace").strip()
            except OSError:
                body = ""
            has_upstream_headers = bool(
                exc.headers
                and any(exc.headers.get(h) for h in ("cf-ray", "server", "request-id", "x-request-id"))
            )
            is_blocked = (
                "not allowed by policy" in body.lower()
                or exc.code == 407
                or (exc.code in (502, 503, 504) and not has_upstream_headers)
            )
            if is_blocked:
                errors.append(f"{host}: HTTP {exc.code} ({body or 'blocked'})")
                continue
            return True, f"{host} reachable (HTTP {exc.code})"
        except (urllib.error.URLError, OSError) as exc:
            errors.append(f"{host}: {exc}")
    return False, "; ".join(errors)


def inspect_config() -> dict[str, Any]:
    """Read-only inspection of `$CLAUDE_CONFIG_DIR/settings.json`, endpoint mode, and platform sandbox support."""
    config_path = _user_settings_path()
    config_exists = config_path.is_file()

    warnings: list[str] = []
    errors: list[str] = []
    notes: list[str] = []

    if config_exists:
        try:
            parsed = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"Invalid JSON in {config_path}: {exc}")
        else:
            if not isinstance(parsed, dict):
                errors.append(f"Expected a JSON object in {config_path}.")

    try:
        targets, skip_reason = resolve_preflight_targets()
        if skip_reason:
            notes.append(skip_reason)
        elif targets:
            host = urllib.parse.urlparse(targets[0]).hostname
            if host:
                notes.append(f"API endpoint host: {host}")
    except Exception as exc:
        warnings.append(f"Could not resolve Claude endpoint configuration: {exc}")

    if sys.platform == "win32":
        warnings.append(
            "OS sandbox is unavailable on Windows (sandbox_degraded=true in workspace-write/read-only modes)."
        )

    return {
        "config_path": str(config_path),
        "config_exists": config_exists,
        "warnings": warnings,
        "errors": errors,
        "notes": notes,
    }
