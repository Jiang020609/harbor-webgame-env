#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY_BIN="/usr/local/bin/python3"
if [ ! -x "${PY_BIN}" ]; then
  PY_BIN="$(command -v python3)"
fi
# Isolated stdlib-only mode (-I -S): ignores PYTHONPATH, cwd imports, and sitecustomize.py
exec "${PY_BIN}" -I -S "${SCRIPT_DIR}/verify.py"
