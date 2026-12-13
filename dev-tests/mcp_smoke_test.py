#!/usr/bin/env python3
"""Standalone Streamable-HTTP MCP smoke test for General GUI Game MCP Server.

Uses only Python stdlib so it can run on any host or inside `main` container.
Verifies:
  1. MCP initialize + tools/list returns exact expected generic GUI tool schema.
  2. observe() returns valid PNG ImageContent and viewport metadata.
  3. observe(show_grid=True) returns valid annotated grid PNG.
  4. Invalid parameters and out-of-bounds coordinates return graceful errors without
     crashing the browser or consuming action budget.
  5. Stateless HTTP reconnects preserve step counter & browser session.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
import urllib.error
import urllib.request
from typing import Any

EXPECTED_TOOLS = sorted(
    [
        "observe",
        "click",
        "move",
        "drag",
        "scroll",
        "key_press",
        "key_down",
        "key_up",
        "wait",
        "execute_actions",
    ]
)


class SimpleMCPClient:
    def __init__(self, endpoint: str) -> None:
        self.endpoint = endpoint
        self._id = 0

    def rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            payload["params"] = params
        req = urllib.request.Request(
            self.endpoint,
            method="POST",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )
        with urllib.request.urlopen(req, timeout=45.0) as resp:
            raw = resp.read().decode("utf-8")
            ctype = resp.headers.get("Content-Type", "")
            if "text/event-stream" in ctype:
                # Parse last SSE `data:` line
                data_lines = [ln[5:].strip() for ln in raw.splitlines() if ln.startswith("data:")]
                return json.loads(data_lines[-1])
            return json.loads(raw)

    def initialize(self) -> dict[str, Any]:
        return self.rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "mcp-smoke-test", "version": "0.1.0"},
            },
        )

    def list_tools(self) -> list[dict[str, Any]]:
        res = self.rpc("tools/list", {})
        return res["result"]["tools"]

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> tuple[dict[str, Any], bytes | None]:
        res = self.rpc("tools/call", {"name": name, "arguments": arguments or {}})
        content = res["result"]["content"]
        meta: dict[str, Any] = {}
        img_bytes: bytes | None = None
        for item in content:
            if item.get("type") == "text":
                meta = json.loads(item["text"])
            elif item.get("type") == "image":
                img_bytes = base64.b64decode(item["data"])
        return meta, img_bytes


def schema_fingerprint(tools: list[dict[str, Any]]) -> str:
    canonical = sorted(
        [{"name": t["name"], "inputSchema": t.get("inputSchema", {})} for t in tools],
        key=lambda x: x["name"],
    )
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def run_smoke_test(endpoint: str) -> str:
    client = SimpleMCPClient(endpoint)
    init = client.initialize()
    assert "result" in init, f"Initialize failed: {init}"

    tools = client.list_tools()
    tool_names = sorted(t["name"] for t in tools)
    assert tool_names == EXPECTED_TOOLS, f"Tool mismatch: got {tool_names}, expected {EXPECTED_TOOLS}"
    assert all("outputSchema" not in t for t in tools), "MCP tools must set structured_output=False (no outputSchema)"
    fp = schema_fingerprint(tools)
    print(f"[smoke] Tool list verified ({len(tools)} tools, no outputSchema), schema_sha256={fp[:16]}")

    # 1. Observe initial frame & verify NO duplicate structuredContent / base64 text block
    raw_obs = client.rpc("tools/call", {"name": "observe", "arguments": {"include_image": True, "show_grid": False}})
    assert "structuredContent" not in raw_obs.get("result", {}), (
        "observe returned structuredContent (would duplicate base64 image tokens in LLM context!)"
    )
    obs_content = raw_obs["result"]["content"]
    assert len(obs_content) == 2, f"Expected [text, image], got {len(obs_content)} blocks"
    assert sum(1 for c in obs_content if c.get("type") == "text") == 1
    assert sum(1 for c in obs_content if c.get("type") == "image") == 1
    meta = json.loads(obs_content[0]["text"])
    img = base64.b64decode(obs_content[1]["data"])
    assert meta.get("ok") is True, f"observe failed: {meta}"
    assert img and (img[:8] == b"\x89PNG\r\n\x1a\n" or img[:3] == b"\xff\xd8\xff"), "observe did not return a valid PNG/JPEG"
    budget_before = meta["budget_remaining"]
    print(f"[smoke] Initial observe OK: image={len(img)} bytes, 0 duplicate base64 blocks, viewport={meta['viewport']}, budget={budget_before}")

    # 2. Observe with coordinate grid overlay
    meta_g, img_g = client.call_tool("observe", {"include_image": True, "show_grid": True})
    assert meta_g.get("ok") is True and img_g and (img_g[:8] == b"\x89PNG\r\n\x1a\n" or img_g[:3] == b"\xff\xd8\xff")
    assert meta_g["budget_remaining"] == budget_before, "observe must not consume action budget"

    # 3. Resilience against invalid / out-of-bounds parameters (must NOT crash or charge budget)
    bad_cases = [
        ("click", {"x": 9999, "y": 100}),
        ("click", {"x": -10, "y": 100}),
        ("click", {"x": 100, "y": 100, "button": "invalid_btn"}),
        ("drag", {"start_x": 100, "start_y": 100, "end_x": 2000, "end_y": 100}),
        ("wait", {"duration_ms": -50}),
        ("execute_actions", {"actions": []}),
    ]
    for tname, args in bad_cases:
        m, _ = client.call_tool(tname, args)
        assert m.get("ok") is False, f"Expected error for {tname}({args}), got {m}"
    print(f"[smoke] Invalid-parameter resilience verified ({len(bad_cases)} negative cases)")

    # 4. Reconnect with a fresh client instance & confirm session state survived
    client2 = SimpleMCPClient(endpoint)
    client2.initialize()
    meta2, img2 = client2.call_tool("observe", {"include_image": True})
    assert meta2.get("ok") is True and meta2["budget_remaining"] == budget_before
    assert img2 and (img2[:8] == b"\x89PNG\r\n\x1a\n" or img2[:3] == b"\xff\xd8\xff")
    print("[smoke] Reconnect & session continuity verified.")
    return fp


def main() -> None:
    parser = argparse.ArgumentParser(description="Smoke test the General GUI Game MCP Server.")
    parser.add_argument("--url", default="http://127.0.0.1:8000/mcp", help="Streamable-HTTP MCP URL")
    args = parser.parse_args()
    try:
        run_smoke_test(args.url)
    except Exception as exc:
        print(f"[smoke] FAILED: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
