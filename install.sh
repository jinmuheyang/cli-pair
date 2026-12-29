#!/usr/bin/env bash
set -euo pipefail

find_python() {
  local cand
  for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1; then
      if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
        printf '%s\n' "$cand"
        return 0
      fi
    fi
  done
  return 1
}

PYTHON_BIN="$(find_python || true)"
if [ -z "$PYTHON_BIN" ]; then
  echo "install.sh error: Python 3.9+ is required (python3 not found or < 3.9)." >&2
  exit 1
fi

SCRIPT_SOURCE="${BASH_SOURCE[0]:-}"
if [ -n "$SCRIPT_SOURCE" ] && [ -f "$SCRIPT_SOURCE" ]; then
  SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_SOURCE")" && pwd)"
  if [ -f "$SCRIPT_DIR/install.py" ]; then
    exec "$PYTHON_BIN" "$SCRIPT_DIR/install.py" "$@"
  fi
fi

REPO="${CLI_PAIR_INSTALL_REPO:-jinmuheyang/cli-pair}"
REF="${CLI_PAIR_INSTALL_REF:-main}"
INSTALL_URL="https://raw.githubusercontent.com/${REPO}/${REF}/install.py"

TMP_SCRIPT="$(mktemp "${TMPDIR:-/tmp}/cli-pair-install.XXXXXX")"
trap 'rm -f "$TMP_SCRIPT"' EXIT INT TERM

if command -v curl >/dev/null 2>&1; then
  curl -fsSL "$INSTALL_URL" -o "$TMP_SCRIPT"
elif command -v wget >/dev/null 2>&1; then
  wget -qO "$TMP_SCRIPT" "$INSTALL_URL"
else
  echo "install.sh error: curl or wget is required to download install.py." >&2
  exit 1
fi

"$PYTHON_BIN" "$TMP_SCRIPT" "$@"
