#!/usr/bin/env bash
set -euo pipefail

# Pure-GUI Visual-Perception + Live BFS Reference Oracle for Canvas Sokoban 2D.
# Zero hardcoded move answers and zero private-state access: reads ONLY the
# rendered screenshot at /frames/latest.png, infers the grid via pixel analysis,
# computes the shortest solution live via BFS, and dispatches keyboard actions
# exclusively through the public MCP endpoint (http://game-runtime:8000/mcp).

exec python3 - <<'PY'
from __future__ import annotations

import json
import os
import struct
import sys
import urllib.request
import zlib
from collections import deque
from pathlib import Path
from typing import Any

MCP_URL = os.environ.get("MCP_URL", "http://game-runtime:8000/mcp")
FRAME_PATH = Path(os.environ.get("FRAME_PATH", "/frames/latest.png"))
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class MCPClient:
    def __init__(self, url: str) -> None:
        self.url = url
        self._id = 0

    def _post(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            payload["params"] = params
        req = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )
        with OPENER.open(req, timeout=60.0) as resp:
            raw = resp.read().decode("utf-8")
        if raw.lstrip().startswith("event:") or raw.lstrip().startswith("data:"):
            for line in raw.splitlines():
                if line.startswith("data:"):
                    return json.loads(line[5:].strip())
        return json.loads(raw)

    def initialize(self) -> None:
        self._post(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "sokoban-visual-bfs-oracle", "version": "1.0.0"},
            },
        )

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        resp = self._post("tools/call", {"name": name, "arguments": arguments})
        content = (resp.get("result") or {}).get("content") or []
        for item in content:
            if item.get("type") == "text":
                return json.loads(item["text"])
        return {}


def decode_png_rgb(path: Path) -> tuple[int, int, bytes]:
    """Minimal stdlib-only PNG decoder supporting 8-bit RGB/RGBA with all 5 PNG filters."""
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Not a PNG file")
    pos = 8
    width = height = bit_depth = color_type = 0
    idat = bytearray()
    while pos < len(data):
        length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        chunk = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, _ = struct.unpack(">IIBBBBB", chunk)
            if bit_depth != 8 or color_type not in (2, 6):
                raise ValueError(f"Unsupported PNG format bit_depth={bit_depth} color_type={color_type}")
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break

    bpp = 3 if color_type == 2 else 4
    stride = width * bpp
    raw = zlib.decompress(bytes(idat))
    recon = bytearray(height * stride)
    src = 0
    for y in range(height):
        flt = raw[src]
        src += 1
        row_start = y * stride
        prev_start = (y - 1) * stride
        for i in range(stride):
            x = raw[src + i]
            a = recon[row_start + i - bpp] if i >= bpp else 0
            b = recon[prev_start + i] if y > 0 else 0
            c = recon[prev_start + i - bpp] if (y > 0 and i >= bpp) else 0
            if flt == 0:
                val = x
            elif flt == 1:
                val = (x + a) & 0xFF
            elif flt == 2:
                val = (x + b) & 0xFF
            elif flt == 3:
                val = (x + ((a + b) >> 1)) & 0xFF
            elif flt == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                val = (x + pr) & 0xFF
            else:
                raise ValueError(f"Unsupported PNG filter {flt}")
            recon[row_start + i] = val
        src += stride

    if bpp == 3:
        return width, height, bytes(recon)
    rgb = bytearray(width * height * 3)
    for idx in range(width * height):
        rgb[idx * 3 : idx * 3 + 3] = recon[idx * 4 : idx * 4 + 3]
    return width, height, bytes(rgb)


def is_victory_screen(path: Path) -> bool:
    """Verify the rendered PNG shows the Sokoban 'ALL LEVELS CLEARED!' victory overlay."""
    try:
        w, h, rgb = decode_png_rgb(path)
    except Exception:
        return False
    if w != 1024 or h != 768:
        return False

    def px(x: int, y: int) -> tuple[int, int, int]:
        i = (y * w + x) * 3
        return rgb[i], rgb[i + 1], rgb[i + 2]

    def is_border_green(x: int, y: int) -> bool:
        r, g, b = px(x, y)
        return abs(r - 34) + abs(g - 197) + abs(b - 94) < 42

    # Victory modal rect is (212, 240, 600, 260) with 5px #22c55e border
    top_pts = [is_border_green(x, 240) for x in range(220, 804, 4)]
    bot_pts = [is_border_green(x, 500) for x in range(220, 804, 4)]
    left_pts = [is_border_green(212, y) for y in range(248, 492, 4)]
    right_pts = [is_border_green(812, y) for y in range(248, 492, 4)]
    for edge in (top_pts, bot_pts, left_pts, right_pts):
        if sum(edge) < int(0.90 * len(edge)):
            return False

    # Upper modal interior (230..790, 252..288) should be darkened rgba(15, 23, 42, 0.84)
    dark_hits = 0
    dark_total = 0
    for y in range(252, 288, 4):
        for x in range(230, 790, 8):
            r, g, b = px(x, y)
            dark_total += 1
            if r < 68 and g < 78 and b < 98:
                dark_hits += 1
    if dark_hits < int(0.80 * max(1, dark_total)):
        return False

    # Title banner text "ALL LEVELS CLEARED!" in #4ade80 (74, 222, 128) at y~300..360
    text_green = 0
    for y in range(300, 360, 2):
        for x in range(240, 784, 2):
            r, g, b = px(x, y)
            if g > 175 and r < 120 and 85 <= b <= 165:
                text_green += 1
    return text_green >= 80


def parse_sokoban_from_png(path: Path) -> tuple[set[tuple[int, int]], set[tuple[int, int]], frozenset[tuple[int, int]], tuple[int, int]] | None:
    """Infer walls, goals, boxes, and player coordinates purely from the rendered PNG pixels."""
    w, h, rgb = decode_png_rgb(path)

    def px(x: int, y: int) -> tuple[int, int, int]:
        i = (y * w + x) * 3
        return rgb[i], rgb[i + 1], rgb[i + 2]

    # Locate board bounding box between top bar (y=76) and bottom legend (y=705)
    min_x, max_x, min_y, max_y = w, -1, h, -1
    for y in range(78, 704, 2):
        for x in range(16, w - 16, 2):
            r, g, b = px(x, y)
            if abs(r - 20) + abs(g - 25) + abs(b - 35) > 18:
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y

    if max_x <= min_x or max_y <= min_y:
        return None

    bw = max_x - min_x + 1
    bh = max_y - min_y + 1

    # Infer candidate (grid_w, grid_h, tile, ox, oy) from rendered board dimensions,
    # preferring smallest bbox error and fewest cells (largest tiles) to avoid 2x multiples.
    candidates: list[tuple[int, int, int, int, int, int, int]] = []
    for gw in range(5, 17):
        for gh in range(4, 15):
            tile = min(900 // gw, 580 // gh)
            ox = (1024 - tile * gw) // 2
            oy = 88 + (600 - tile * gh) // 2
            err = abs((ox + 1) - min_x) + abs((oy + 1) - min_y) + abs((tile * gw - 2) - bw) + abs((tile * gh - 2) - bh)
            if err <= 28:
                candidates.append((err, gw * gh, gw, gh, tile, ox, oy))
    if not candidates:
        return None
    candidates.sort()

    for _err, _cells, gw, gh, tile, ox, oy in candidates[:4]:
        walls: set[tuple[int, int]] = set()
        goals: set[tuple[int, int]] = set()
        boxes: set[tuple[int, int]] = set()
        player: tuple[int, int] | None = None

        for gy in range(gh):
            for gx in range(gw):
                x0 = ox + gx * tile
                y0 = oy + gy * tile
                c_wall = c_player = c_box_off = c_box_on = c_goal = 0
                samples = 0
                step = max(2, tile // 14)
                for yy in range(y0 + tile // 8, y0 + tile - tile // 8, step):
                    for xx in range(x0 + tile // 8, x0 + tile - tile // 8, step):
                        r, g, b = px(xx, yy)
                        samples += 1
                        # Player blue circle (#38bdf8 = 56,189,248)
                        if b > 205 and g > 155 and r < 110:
                            c_player += 1
                        # Orange crate (#d97706 = 217,119,6)
                        elif r > 180 and 85 <= g <= 165 and b < 55:
                            c_box_off += 1
                        # Green goal ring (#22c55e = 34,197,94) or green-tinted floor pad
                        elif (g > 180 and r < 70 and b < 120) or (g > r + 28 and g > b + 5 and g < 130):
                            c_goal += 1
                        # Green crate on goal (#16a34a = 22,163,74)
                        elif 135 <= g <= 180 and r < 55 and 55 <= b <= 95:
                            c_box_on += 1
                        # Wall slate (#475569 = 71,85,105 or #64748b = 100,116,139)
                        elif (abs(r - 71) + abs(g - 85) + abs(b - 105) < 28) or (
                            abs(r - 100) + abs(g - 116) + abs(b - 139) < 28
                        ):
                            c_wall += 1

                frac_wall = c_wall / max(1, samples)
                frac_player = c_player / max(1, samples)
                frac_box_off = c_box_off / max(1, samples)
                frac_box_on = c_box_on / max(1, samples)
                frac_goal = c_goal / max(1, samples)

                if frac_player > 0.08:
                    player = (gx, gy)
                    if frac_goal > 0.015:
                        goals.add((gx, gy))
                elif frac_box_off > 0.15:
                    boxes.add((gx, gy))
                elif frac_box_on > 0.18:
                    boxes.add((gx, gy))
                    goals.add((gx, gy))
                elif frac_goal > 0.015:
                    goals.add((gx, gy))
                elif frac_wall > 0.35:
                    walls.add((gx, gy))

        if player is not None and boxes and len(boxes) == len(goals):
            return walls, goals, frozenset(boxes), player

    return None


def solve_bfs(
    walls: set[tuple[int, int]],
    goals: set[tuple[int, int]],
    start_boxes: frozenset[tuple[int, int]],
    start_player: tuple[int, int],
) -> list[str]:
    """Compute shortest-move optimal Sokoban key sequence via BFS with corner deadlock pruning."""
    dirs = [
        (0, -1, "ArrowUp"),
        (0, 1, "ArrowDown"),
        (-1, 0, "ArrowLeft"),
        (1, 0, "ArrowRight"),
    ]

    def is_corner_deadlock(bx: int, by: int) -> bool:
        if (bx, by) in goals:
            return False
        up = (bx, by - 1) in walls
        dn = (bx, by + 1) in walls
        lf = (bx - 1, by) in walls
        rt = (bx + 1, by) in walls
        return (up or dn) and (lf or rt)

    start = (start_player, start_boxes)
    if start_boxes == goals:
        return []
    q: deque[tuple[tuple[int, int], frozenset[tuple[int, int]]]] = deque([start])
    parent: dict[tuple[tuple[int, int], frozenset[tuple[int, int]]], tuple[Any, str] | None] = {start: None}

    while q:
        (px, py), boxes = q.popleft()
        for dx, dy, key in dirs:
            nx, ny = px + dx, py + dy
            if (nx, ny) in walls:
                continue
            if (nx, ny) in boxes:
                bx, by = nx + dx, ny + dy
                if (bx, by) in walls or (bx, by) in boxes or is_corner_deadlock(bx, by):
                    continue
                nboxes = frozenset((boxes - {(nx, ny)}) | {(bx, by)})
            else:
                nboxes = boxes
            nxt = ((nx, ny), nboxes)
            if nxt in parent:
                continue
            parent[nxt] = (((px, py), boxes), key)
            if nboxes == goals:
                moves: list[str] = []
                cur: Any = nxt
                while parent[cur] is not None:
                    prev_state, mv = parent[cur]  # type: ignore[misc]
                    moves.append(mv)
                    cur = prev_state
                moves.reverse()
                return moves
            q.append(nxt)
    raise RuntimeError("BFS could not find a solution for visually parsed Sokoban board")


def main() -> None:
    mcp = MCPClient(MCP_URL)
    mcp.initialize()
    obs_meta = mcp.call_tool("observe", {"include_image": False})
    if not obs_meta.get("ok"):
        print(f"[oracle] ERROR: Initial observe failed: {obs_meta}", file=sys.stderr)
        sys.exit(2)
    # Start game from title screen
    start_meta = mcp.call_tool("key_press", {"key": "Enter", "wait_after_ms": 250})
    if not start_meta.get("ok"):
        print(f"[oracle] ERROR: Start key_press failed: {start_meta}", file=sys.stderr)
        sys.exit(2)

    levels_solved = 0
    total_moves_sent = 0
    completed = False

    for lvl in range(1, 10):
        if levels_solved >= 1 and is_victory_screen(FRAME_PATH):
            print(
                f"[oracle] Victory screen visually verified after {levels_solved} levels "
                f"({total_moves_sent} moves)."
            )
            completed = True
            break

        parsed = parse_sokoban_from_png(FRAME_PATH)
        if parsed is None:
            print(
                f"[oracle] ERROR: Failed to parse Sokoban board from {FRAME_PATH} "
                f"(levels_solved={levels_solved}); victory screen not detected.",
                file=sys.stderr,
            )
            sys.exit(2)

        walls, goals, boxes, player = parsed
        if boxes == goals:
            if levels_solved >= 1 and is_victory_screen(FRAME_PATH):
                completed = True
                break
            print(
                f"[oracle] ERROR: Parsed board on level {lvl} has boxes==goals without victory screen.",
                file=sys.stderr,
            )
            sys.exit(2)

        moves = solve_bfs(walls, goals, boxes, player)
        if not moves:
            print(f"[oracle] ERROR: BFS returned empty move list on level {lvl}.", file=sys.stderr)
            sys.exit(2)
        print(f"[oracle] Level {lvl}: parsed {len(boxes)} boxes from {FRAME_PATH}, BFS found {len(moves)} optimal moves")
        for i in range(0, len(moves), 18):
            chunk = moves[i : i + 18]
            meta = mcp.call_tool(
                "execute_actions",
                {"actions": [{"type": "key_press", "key": k, "hold_ms": 40, "wait_after_ms": 90} for k in chunk]},
            )
            if not meta.get("ok"):
                print(f"[oracle] ERROR: MCP execute_actions failed: {meta}", file=sys.stderr)
                sys.exit(2)
            total_moves_sent += len(chunk)
        levels_solved += 1

    if not completed and levels_solved >= 1 and is_victory_screen(FRAME_PATH):
        completed = True

    if not completed:
        print(
            f"[oracle] ERROR: Exiting without visually verified victory screen "
            f"(levels_solved={levels_solved}, moves={total_moves_sent}).",
            file=sys.stderr,
        )
        sys.exit(2)

    print("[oracle] Pure-GUI Visual-BFS Sokoban Oracle completed.")


if __name__ == "__main__":
    main()
PY
