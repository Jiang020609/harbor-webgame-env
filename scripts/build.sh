#!/usr/bin/env bash
set -euo pipefail

# One-command clean-checkout builder for all WebGamePlay Harbor tasks.
# Generates gitignored 0600 verifier tokens, syncs canonical mcp-server/, validates
# Compose configs, and builds main, game-runtime, and separate verifier images.
#
# Usage:
#   ./scripts/build.sh                        # prep + build all discovered tasks
#   ./scripts/build.sh y8-rubiks-cube-3d      # prep + build one specific task
#   ./scripts/build.sh --prep-only            # generate tokens + sync mcp-server only

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PREP_ONLY=0
TASKS=()
for arg in "$@"; do
  case "$arg" in
    --prep-only)
      PREP_ONLY=1
      ;;
    *)
      TASKS+=("$arg")
      ;;
  esac
done

echo "[build] 1/4 Generating/verifying 0600 per-task verifier tokens..."
python3 scripts/gen_verifier_tokens.py
python3 scripts/gen_verifier_tokens.py --check

echo "[build] 2/4 Syncing canonical mcp-server/ into task bundles..."
./scripts/sync_mcp.sh

if [ "${#TASKS[@]}" -eq 0 ]; then
  for d in "$ROOT"/*; do
    if [ -f "$d/task.toml" ] && [ -f "$d/environment/docker-compose.yaml" ]; then
      TASKS+=("$(basename "$d")")
    fi
  done
fi

if [ "$PREP_ONLY" -eq 1 ]; then
  echo "[build] Prep complete for: ${TASKS[*]}"
  exit 0
fi

for task in "${TASKS[@]}"; do
  if [ ! -f "$ROOT/$task/environment/docker-compose.yaml" ]; then
    echo "[build] ERROR: unknown task directory '$task'" >&2
    exit 1
  fi
  echo "[build] 3/4 Validating and building Compose services for $task..."
  docker compose -p "wgp-${task}" -f "$ROOT/$task/environment/docker-compose.yaml" config -q
  docker compose -p "wgp-${task}" -f "$ROOT/$task/environment/docker-compose.yaml" build

  if [ -f "$ROOT/$task/tests/Dockerfile" ]; then
    echo "[build] 4/4 Building separate verifier image for $task..."
    docker build -f "$ROOT/$task/tests/Dockerfile" -t "wgp-${task}-verifier:local" "$ROOT/$task/tests"
  fi
done

echo "[build] ALL BUILDS SUCCEEDED (${TASKS[*]})."
