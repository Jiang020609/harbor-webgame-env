#!/usr/bin/env python3
"""Scaffold a new offline WebGame Harbor task package sharing the same GUI MCP server.

Usage:
    python3 scripts/scaffold_game.py \
        --task-id my-canvas-game \
        --adapter my_canvas_game \
        --source-url https://example.com/game \
        --assets-dir /path/to/downloaded/assets \
        --out-dir ./my-canvas-game
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_manifest(assets_dir: Path, source_url: str, engine: str) -> dict:
    files = []
    total_bytes = 0
    for p in sorted(assets_dir.rglob("*")):
        if not p.is_file() or p.name == "ASSET_MANIFEST.json":
            continue
        rel = p.relative_to(assets_dir).as_posix()
        sz = p.stat().st_size
        total_bytes += sz
        files.append({"path": rel, "size_bytes": sz, "sha256": _sha256_file(p)})
    return {
        "source_url": source_url,
        "engine": engine,
        "captured_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "file_count": len(files),
        "total_bytes": total_bytes,
        "assets": files,
    }


def scaffold_task(
    task_id: str,
    adapter_name: str,
    source_url: str,
    engine: str,
    assets_dir: Path | None,
    out_dir: Path,
    timeout_sec: float,
    max_actions: int,
) -> None:
    if out_dir.exists():
        raise FileExistsError(f"Output directory already exists: {out_dir}")

    env_dir = out_dir / "environment"
    runtime_dir = env_dir / "runtime"
    game_assets_dir = runtime_dir / "game-assets"
    tests_dir = out_dir / "tests"
    sol_dir = out_dir / "solution"
    for d in (game_assets_dir, tests_dir, sol_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Copy canonical MCP server
    shutil.copytree(
        ROOT / "mcp-server",
        runtime_dir / "mcp-server",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info"),
    )

    # Copy game assets or write minimal placeholder index.html
    if assets_dir is not None:
        shutil.copytree(assets_dir, game_assets_dir, dirs_exist_ok=True)
    else:
        (game_assets_dir / "index.html").write_text(
            "<!doctype html><html><body><canvas id=\"game\" width=\"1024\" height=\"768\"></canvas></body></html>\n",
            encoding="utf-8",
        )

    manifest = build_manifest(game_assets_dir, source_url, engine)
    (game_assets_dir / "ASSET_MANIFEST.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )

    # Generate per-task 256-bit (64 lowercase hex) verifier token atomically with 0600 permissions
    # and a unique per-token mtime to prevent Docker BuildKit filesync collisions across tasks.
    token = secrets.token_hex(32)
    tok_bytes = (token + "\n").encode("utf-8")
    now_sec = int(time.time())
    unique_mtime_ns = (now_sec - ((int(token[:8], 16) % 3599) + 1)) * 1_000_000_000 + (
        int(token[8:16], 16) % 1_000_000_000
    )
    for tok_path in (tests_dir / "verifier.token", runtime_dir / "verifier.token"):
        fd = os.open(str(tok_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, tok_bytes)
        finally:
            os.close(fd)
        os.chmod(tok_path, 0o600)
        os.utime(tok_path, ns=(unique_mtime_ns, unique_mtime_ns))

    # Copy hardened verifier, Dockerfile, and shell entrypoint from reference task
    shutil.copyfile(ROOT / "canvas-sokoban" / "tests" / "Dockerfile", tests_dir / "Dockerfile")
    shutil.copyfile(ROOT / "canvas-sokoban" / "tests" / "test.sh", tests_dir / "test.sh")
    (tests_dir / "test.sh").chmod(0o755)
    verify_src = (ROOT / "canvas-sokoban" / "tests" / "verify.py").read_text(encoding="utf-8")
    (tests_dir / "verify.py").write_text(
        verify_src.replace("for canvas-sokoban", f"for {task_id}", 1), encoding="utf-8"
    )

    # Copy untrusted main Dockerfile, .dockerignore, and parameterize compose/runtime Dockerfile
    shutil.copyfile(ROOT / "canvas-sokoban" / "environment" / "Dockerfile", env_dir / "Dockerfile")
    dockerignore_src = ROOT / "canvas-sokoban" / "environment" / ".dockerignore"
    if dockerignore_src.is_file():
        shutil.copyfile(dockerignore_src, env_dir / ".dockerignore")

    compose_src = (ROOT / "canvas-sokoban" / "environment" / "docker-compose.yaml").read_text(encoding="utf-8")
    compose_src = compose_src.replace("GAME_ADAPTER=sokoban_2d", f"GAME_ADAPTER={adapter_name}")
    compose_src = compose_src.replace("MAX_ACTIONS=120", f"MAX_ACTIONS={max_actions}")
    (env_dir / "docker-compose.yaml").write_text(compose_src, encoding="utf-8")

    rt_docker = (ROOT / "canvas-sokoban" / "environment" / "runtime" / "Dockerfile").read_text(encoding="utf-8")
    rt_docker = rt_docker.replace("GAME_ADAPTER=sokoban_2d", f"GAME_ADAPTER={adapter_name}")
    rt_docker = rt_docker.replace("MAX_ACTIONS=120", f"MAX_ACTIONS={max_actions}")
    (runtime_dir / "Dockerfile").write_text(rt_docker, encoding="utf-8")

    (out_dir / "task.toml").write_text(
        f'''version = "1.0"

[metadata]
difficulty = "medium"
category = "web-gameplay"
tags = ["gui-agent", "multimodal", "mcp", "{engine}"]

[verifier]
timeout_sec = 300.0
environment_mode = "separate"

[verifier.environment]
cpus = 1
memory_mb = 1024
storage_mb = 2048

[[verifier.collect]]
service = "game-runtime"
command = "python3 -m gui_game_mcp.snapshot_verifier --out-dir /var/lib/game-runtime/verifier_bundle"
timeout_sec = 280.0

[[artifacts]]
service = "game-runtime"
source = "/var/lib/game-runtime/verifier_bundle"
destination = "game-runtime-bundle"

[agent]
timeout_sec = {timeout_sec:.1f}
user = "agent"

[environment]
build_timeout_sec = 600.0
cpus = 4
memory_mb = 6144
storage_mb = 10240

[[environment.mcp_servers]]
name = "gui-game"
transport = "streamable-http"
url = "http://game-runtime:8000/mcp"
''',
        encoding="utf-8",
    )

    (out_dir / "instruction.md").write_text(
        f"""# {task_id}

Play the offline browser game rendered in the `1024x768` viewport via the `gui-game` MCP server.

## Objective
1. Call `observe()` to inspect the initial screen.
2. Start the game and complete the puzzle objective using mouse and keyboard primitives.

## Scoring
- Staying on the menu or making zero valid state transitions scores `0.0`.
- Objective partial progress scores in `(0.0, 1.0)`; full completion scores `1.0`.
- Action budget: {max_actions} GUI actions (`observe` is free).
""",
        encoding="utf-8",
    )

    # Starter pure-GUI MCP oracle harness (executes live MCP initialize + observe handshake)
    (sol_dir / "solve.sh").write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail

# Starter pure-GUI MCP oracle for {task_id}.
# Replace the observe-only step below with game-specific visual parsing and GUI actions.
exec python3 - <<'PY'
import json, os, sys, urllib.request

url = os.environ.get("MCP_URL", "http://game-runtime:8000/mcp")
opener = urllib.request.build_opener(urllib.request.ProxyHandler({{}}))

def post(req_id, method, params=None):
    body = {{"jsonrpc": "2.0", "id": req_id, "method": method}}
    if params is not None:
        body["params"] = params
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={{"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}},
    )
    with opener.open(req, timeout=30.0) as resp:
        raw = resp.read().decode("utf-8")
    if raw.lstrip().startswith(("event:", "data:")):
        for line in raw.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
    return json.loads(raw)

post(1, "initialize", {{"protocolVersion": "2024-11-05", "capabilities": {{}}, "clientInfo": {{"name": "{task_id}-oracle", "version": "0.1.0"}}}})
res = post(2, "tools/call", {{"name": "observe", "arguments": {{"include_image": False}}}})
content = (res.get("result") or {{}}).get("content") or []
meta = json.loads(content[0]["text"]) if content else {{}}
if not meta.get("ok"):
    print(f"[oracle] observe failed: {{meta}}", file=sys.stderr)
    sys.exit(2)
print(f"[oracle] {task_id} MCP handshake OK (viewport={{meta.get('viewport')}}). Fill in game-specific GUI actions.")
PY
""",
        encoding="utf-8",
    )
    (sol_dir / "solve.sh").chmod(0o755)

    # Write runnable adapter directly into the task's bundled gui_game_mcp/adapters/<adapter_name>.py
    # so gui_game_mcp.main.create_adapter() discovers GAME_ADAPTER=<adapter_name> automatically.
    class_name = "".join(part.capitalize() for part in adapter_name.split("_") if part) + "Adapter"
    adapter_path = runtime_dir / "mcp-server" / "gui_game_mcp" / "adapters" / f"{adapter_name}.py"
    adapter_path.write_text(
        f'''"""Read-only telemetry adapter for {task_id} (auto-discovered via GAME_ADAPTER={adapter_name})."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from playwright.async_api import Page

from .base import EvaluationResult, GameTelemetryAdapter


class {class_name}(GameTelemetryAdapter):
    name = "{adapter_name}"

    def __init__(self) -> None:
        self.history: list[dict[str, Any]] = []

    async def wait_until_ready(self, page: Page, timeout_ms: int = 30000) -> None:
        await page.wait_for_selector("canvas", timeout=timeout_ms)

    async def evaluate(
        self, page: Page, runtime_healthy: bool, crash_reason: str | None, action_count: int
    ) -> EvaluationResult:
        if not runtime_healthy:
            return EvaluationResult(healthy=False, reward=None, reason=str(crash_reason))
        # Replace with read-only engine-state inspection; never rely on VLM screenshot judging.
        return EvaluationResult(
            healthy=True,
            reward=0.0,
            reason="scaffold_baseline",
            metrics={{"action_count": action_count}},
        )

    def export_telemetry(self) -> dict[str, Any]:
        return {{"adapter": self.name, "history": self.history}}
''',
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Scaffold a Harbor WebGame task package.")
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--adapter", required=True)
    parser.add_argument("--source-url", default="local://custom")
    parser.add_argument("--engine", default="canvas-2d")
    parser.add_argument("--assets-dir", type=Path, default=None)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--timeout-sec", type=float, default=1200.0)
    parser.add_argument("--max-actions", type=int, default=120)
    args = parser.parse_args()

    scaffold_task(
        task_id=args.task_id,
        adapter_name=args.adapter,
        source_url=args.source_url,
        engine=args.engine,
        assets_dir=args.assets_dir,
        out_dir=args.out_dir,
        timeout_sec=args.timeout_sec,
        max_actions=args.max_actions,
    )
    print(f"Scaffolded Harbor task '{args.task_id}' at {args.out_dir}")


if __name__ == "__main__":
    main()
