#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="${ROOT}/mcp-server"

TASKS=()
if [ "$#" -gt 0 ]; then
  for arg in "$@"; do
    if [ -d "$arg" ]; then
      TASKS+=("$(cd "$arg" && pwd)")
    elif [ -d "${ROOT}/${arg}" ]; then
      TASKS+=("${ROOT}/${arg}")
    else
      echo "ERROR: unknown task directory '${arg}'" >&2
      exit 1
    fi
  done
else
  for d in "${ROOT}"/*; do
    if [ -f "${d}/task.toml" ] && [ -f "${d}/environment/runtime/Dockerfile" ]; then
      TASKS+=("${d}")
    fi
  done
fi

for TASK_DIR in "${TASKS[@]}"; do
  DST="${TASK_DIR}/environment/runtime/mcp-server"
  # Preserve any task-local custom adapters not present in canonical mcp-server/
  TMP_ADAPTERS=""
  if [ -d "${DST}/gui_game_mcp/adapters" ]; then
    TMP_ADAPTERS="$(mktemp -d)"
    for f in "${DST}/gui_game_mcp/adapters"/*.py; do
      [ -f "$f" ] || continue
      base="$(basename "$f")"
      if [ ! -f "${SRC}/gui_game_mcp/adapters/${base}" ]; then
        cp "$f" "${TMP_ADAPTERS}/${base}"
      fi
    done
  fi
  rm -rf "${DST}"
  mkdir -p "${DST}"
  cp "${SRC}/pyproject.toml" "${DST}/pyproject.toml"
  [ -f "${SRC}/tools.json" ] && cp "${SRC}/tools.json" "${DST}/tools.json"
  cp -R "${SRC}/gui_game_mcp" "${DST}/gui_game_mcp"
  if [ -n "${TMP_ADAPTERS}" ]; then
    for f in "${TMP_ADAPTERS}"/*.py; do
      [ -f "$f" ] || continue
      cp "$f" "${DST}/gui_game_mcp/adapters/$(basename "$f")"
    done
    rm -rf "${TMP_ADAPTERS}"
  fi
  find "${DST}" -name "__pycache__" -type d -exec rm -rf {} +
  find "${DST}" -name "*.pyc" -delete
  echo "Synced mcp-server -> ${DST}"
done
