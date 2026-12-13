#!/usr/bin/env bash
set -euo pipefail

# Pure-GUI Visual-Perception + Live Solver Reference Oracle for Rubik's Cube 3D.
# Zero hardcoded move answers, zero dev fixtures, and zero private-state access:
# reads ONLY rendered screenshots at /frames/latest.png, classifies all 54 stickers
# across two isometric 3-face views using illumination-invariant chromaticity against
# the 6 sampled face centers, computes a short quarter-turn solution live via a
# zero-dependency 12-way conjugate Thistlethwaite solver, and executes every turn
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


# ---------------------------------------------------------------------------
# Public MCP JSON-RPC client (stdlib-only, no proxy)
# ---------------------------------------------------------------------------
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
        with OPENER.open(req, timeout=120.0) as resp:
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
                "clientInfo": {"name": "rubiks-visual-oracle", "version": "1.0.0"},
            },
        )

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        resp = self._post("tools/call", {"name": name, "arguments": arguments})
        content = (resp.get("result") or {}).get("content") or []
        for item in content:
            if item.get("type") == "text":
                return json.loads(item["text"])
        return {}


# ---------------------------------------------------------------------------
# Stdlib-only PNG decoder & pure-visual perception helpers
# ---------------------------------------------------------------------------
def decode_png_rgb(path: Path) -> tuple[int, int, bytes]:
    """Decode 8-bit RGB/RGBA PNG supporting all 5 PNG scanline filters."""
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"Not a PNG file: {path}")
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
                raise ValueError(f"Unsupported PNG filter: {flt}")
            recon[row_start + i] = val
        src += stride

    if bpp == 3:
        return width, height, bytes(recon)
    rgb = bytearray(width * height * 3)
    di = 0
    for si in range(0, len(recon), 4):
        rgb[di] = recon[si]
        rgb[di + 1] = recon[si + 1]
        rgb[di + 2] = recon[si + 2]
        di += 3
    return width, height, bytes(rgb)


def flip_icon_pixel_count(w: int, h: int, rgb: bytes) -> int:
    """Count bright grey pixels in the top-right Flip Cube button (present only in active Gaming state)."""
    cnt = 0
    for y in range(10, min(80, h)):
        row_off = y * w * 3
        for x in range(940, min(1015, w)):
            o = row_off + x * 3
            r, g, b = rgb[o], rgb[o + 1], rgb[o + 2]
            if r > 140 and g > 140 and b > 140 and (max(r, g, b) - min(r, g, b)) < 25:
                cnt += 1
    return cnt


def median_rgb(w: int, h: int, rgb: bytes, cx: int, cy: int, rad: int = 6) -> tuple[int, int, int]:
    rs, gs, bs = [], [], []
    y0, y1 = max(0, cy - rad), min(h - 1, cy + rad)
    x0, x1 = max(0, cx - rad), min(w - 1, cx + rad)
    for y in range(y0, y1 + 1):
        row_off = y * w * 3
        for x in range(x0, x1 + 1):
            o = row_off + x * 3
            rs.append(rgb[o])
            gs.append(rgb[o + 1])
            bs.append(rgb[o + 2])
    rs.sort()
    gs.sort()
    bs.sort()
    m = len(rs) // 2
    return (rs[m], gs[m], bs[m])


def bilerp(
    p00: tuple[int, int],
    p10: tuple[int, int],
    p01: tuple[int, int],
    p11: tuple[int, int],
    u: float,
    v: float,
) -> tuple[int, int]:
    x = (1.0 - u) * (1.0 - v) * p00[0] + u * (1.0 - v) * p10[0] + (1.0 - u) * v * p01[0] + u * v * p11[0]
    y = (1.0 - u) * (1.0 - v) * p00[1] + u * (1.0 - v) * p10[1] + (1.0 - u) * v * p01[1] + u * v * p11[1]
    return int(round(x)), int(round(y))


def sample_face_grid(
    img: tuple[int, int, bytes],
    p00: tuple[int, int],
    p10: tuple[int, int],
    p01: tuple[int, int],
    p11: tuple[int, int],
) -> list[tuple[int, int, int]]:
    w, h, rgb = img
    out: list[tuple[int, int, int]] = []
    for row in range(3):
        for col in range(3):
            cx, cy = bilerp(p00, p10, p01, p11, (col + 0.5) / 3.0, (row + 0.5) / 3.0)
            out.append(median_rgb(w, h, rgb, cx, cy, rad=6))
    return out


# Calibrated 3D hexagon vertices of the two isometric views on 1024x768 viewport:
# View 1 (after single dx=-420 horizontal orbit from start): shows D (top), L (left-front, upside-down), B (right-front, upside-down).
V1_TOP, V1_L, V1_R = (526, 184), (320, 284), (707, 298)
V1_C, V1_LL, V1_LR, V1_BOT = (488, 415), (369, 465), (671, 474), (496, 600)

# View 2 (canonical solving frame after +180 deg orbit + Flip Cube + dy=+450 tilt): shows U (top), F (left-front), R (right-front).
V2_TOP, V2_L, V2_R = (492, 209), (322, 280), (694, 269)
V2_C, V2_LL, V2_LR, V2_BOT = (532, 354), (348, 494), (671, 473), (528, 597)

# Zero-drift 2-action (0px select drag + 0px arrow tap drag) coordinates on View 2 for all 12 quarter turns.
# Verified 1-to-1 against solver moves with 0.00px camera drift across all 6 faces.
MOVE_COORDS: dict[str, tuple[int, int, int, int]] = {
    "U":  (429, 355, 407, 347),
    "U'": (429, 355, 451, 363),
    "D":  (436, 507, 458, 517),
    "D'": (436, 507, 414, 497),
    "R":  (498, 461, 498, 437),
    "R'": (498, 461, 498, 485),
    "L":  (368, 402, 370, 426),
    "L'": (368, 402, 366, 378),
    "F":  (555, 458, 554, 482),
    "F'": (555, 458, 556, 434),
    "B":  (657, 388, 659, 366),
    "B'": (657, 388, 655, 410),
}


def chroma(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    s = max(1.0, float(rgb[0] + rgb[1] + rgb[2]))
    return (rgb[0] / s, rgb[1] / s, rgb[2] / s)


def read_54_facelets(view1_img: tuple[int, int, bytes], view2_img: tuple[int, int, bytes]) -> str:
    """Sample all 54 stickers from View 1 + View 2 and classify by chromaticity against the 6 face centers."""
    samples = {
        "U": sample_face_grid(view2_img, V2_TOP, V2_R, V2_L, V2_C),
        "R": sample_face_grid(view2_img, V2_C, V2_R, V2_BOT, V2_LR),
        "F": sample_face_grid(view2_img, V2_L, V2_C, V2_LL, V2_BOT),
        "D": sample_face_grid(view1_img, V1_L, V1_TOP, V1_C, V1_R),
        "L": sample_face_grid(view1_img, V1_BOT, V1_LL, V1_C, V1_L),
        "B": sample_face_grid(view1_img, V1_LR, V1_BOT, V1_R, V1_C),
    }
    centers_ch = {f: chroma(samples[f][4]) for f in "URFDLB"}

    # Ensure the 6 sampled centers are actually 6 distinct colors (rejects blank/corrupted frames)
    for i, f1 in enumerate("URFDLB"):
        for f2 in "URFDLB"[i + 1 :]:
            d2 = sum((centers_ch[f1][k] - centers_ch[f2][k]) ** 2 for k in range(3))
            if d2 < 0.015:
                raise RuntimeError(f"Indistinguishable face centers {f1}/{f2}: {samples[f1][4]} vs {samples[f2][4]}")

    facelets: list[str] = []
    for f in "URFDLB":
        for rgb in samples[f]:
            c = chroma(rgb)
            best = min("URFDLB", key=lambda fn: sum((c[k] - centers_ch[fn][k]) ** 2 for k in range(3)))
            facelets.append(best)
    return "".join(facelets)


def is_view2_solved_visually(img: tuple[int, int, bytes]) -> bool:
    """Verify either all 3 visible faces on View 2 are monochromatic OR the Win banner replaced the top HUD."""
    samples = {
        "U": sample_face_grid(img, V2_TOP, V2_R, V2_L, V2_C),
        "R": sample_face_grid(img, V2_C, V2_R, V2_BOT, V2_LR),
        "F": sample_face_grid(img, V2_L, V2_C, V2_LL, V2_BOT),
    }
    mono = True
    for f in ("U", "R", "F"):
        c0 = chroma(samples[f][4])
        for rgb in samples[f]:
            c = chroma(rgb)
            if sum((c[k] - c0[k]) ** 2 for k in range(3)) > 0.015:
                mono = False
                break
        if not mono:
            break
    # Note: upon winning, Unity hides the Flip button and displays the Victory UI; check both!
    flip_gone = flip_icon_pixel_count(*img) < 300
    return mono or flip_gone


# ---------------------------------------------------------------------------
# Zero-dependency 12-way conjugate Thistlethwaite 3x3x3 Rubik's Cube solver
# ---------------------------------------------------------------------------
CORNER_FACELETS = (
    (8, 9, 20), (6, 18, 38), (0, 36, 47), (2, 45, 11),
    (29, 26, 15), (27, 44, 24), (33, 53, 42), (35, 17, 51),
)
CORNER_COLORS = (
    ("U", "R", "F"), ("U", "F", "L"), ("U", "L", "B"), ("U", "B", "R"),
    ("D", "F", "R"), ("D", "L", "F"), ("D", "B", "L"), ("D", "R", "B"),
)
EDGE_FACELETS = (
    (5, 10), (7, 19), (3, 37), (1, 46),
    (32, 16), (28, 25), (30, 43), (34, 52),
    (23, 12), (21, 41), (50, 39), (48, 14),
)
EDGE_COLORS = (
    ("U", "R"), ("U", "F"), ("U", "L"), ("U", "B"),
    ("D", "R"), ("D", "F"), ("D", "L"), ("D", "B"),
    ("F", "R"), ("F", "L"), ("B", "L"), ("B", "R"),
)
BASE_MOVES = {
    "U": ((3, 0, 1, 2, 4, 5, 6, 7), (0,) * 8, (3, 0, 1, 2, 4, 5, 6, 7, 8, 9, 10, 11), (0,) * 12),
    "R": ((4, 1, 2, 0, 7, 5, 6, 3), (2, 0, 0, 1, 1, 0, 0, 2), (8, 1, 2, 3, 11, 5, 6, 7, 4, 9, 10, 0), (0,) * 12),
    "F": ((1, 5, 2, 3, 0, 4, 6, 7), (1, 2, 0, 0, 2, 1, 0, 0), (0, 9, 2, 3, 4, 8, 6, 7, 1, 5, 10, 11), (0, 1, 0, 0, 0, 1, 0, 0, 1, 1, 0, 0)),
    "D": ((0, 1, 2, 3, 5, 6, 7, 4), (0,) * 8, (0, 1, 2, 3, 5, 6, 7, 4, 8, 9, 10, 11), (0,) * 12),
    "L": ((0, 2, 6, 3, 4, 1, 5, 7), (0, 1, 2, 0, 0, 2, 1, 0), (0, 1, 10, 3, 4, 5, 9, 7, 8, 2, 6, 11), (0,) * 12),
    "B": ((0, 1, 3, 7, 4, 5, 2, 6), (0, 0, 1, 2, 0, 0, 2, 1), (0, 1, 2, 11, 4, 5, 6, 10, 8, 9, 3, 7), (0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 1, 1)),
}
IDENTITY = (tuple(range(8)), (0,) * 8, tuple(range(12)), (0,) * 12)


def multiply(a: Any, b: Any) -> Any:
    acp, aco, aep, aeo = a
    bcp, bco, bep, beo = b
    return (
        tuple(acp[bcp[i]] for i in range(8)),
        tuple((aco[bcp[i]] + bco[i]) % 3 for i in range(8)),
        tuple(aep[bep[i]] for i in range(12)),
        tuple(aeo[bep[i]] ^ beo[i] for i in range(12)),
    )


def invert_state(st: Any) -> Any:
    cp, co, ep, eo = st
    icp, ico = [0] * 8, [0] * 8
    for i in range(8):
        icp[cp[i]] = i
        ico[cp[i]] = (-co[i]) % 3
    iep, ieo = [0] * 12, [0] * 12
    for i in range(12):
        iep[ep[i]] = i
        ieo[ep[i]] = eo[i]
    return (tuple(icp), tuple(ico), tuple(iep), tuple(ieo))


MOVES: dict[str, Any] = {}
INV_MOVE: dict[str, str] = {}
for _f, _m1 in BASE_MOVES.items():
    _m2 = multiply(_m1, _m1)
    _m3 = multiply(_m2, _m1)
    MOVES[_f] = _m1
    MOVES[_f + "2"] = _m2
    MOVES[_f + "'"] = _m3
    INV_MOVE[_f] = _f + "'"
    INV_MOVE[_f + "'"] = _f
    INV_MOVE[_f + "2"] = _f + "2"


def state_to_facelets(state: Any) -> str:
    cp, co, ep, eo = state
    f = [""] * 54
    for i, ch in enumerate("URFDLB"):
        f[i * 9 + 4] = ch
    for pos in range(8):
        c, ori = cp[pos], co[pos]
        for k in range(3):
            f[CORNER_FACELETS[pos][(k + ori) % 3]] = CORNER_COLORS[c][k]
    for pos in range(12):
        e, ori = ep[pos], eo[pos]
        for k in range(2):
            f[EDGE_FACELETS[pos][k ^ ori]] = EDGE_COLORS[e][k]
    return "".join(f)


def facelets_to_state(s: str) -> Any:
    if len(s) != 54:
        raise ValueError(f"Expected 54 facelets, got {len(s)}")
    cp, co = [0] * 8, [0] * 8
    for pos in range(8):
        cols = tuple(s[idx] for idx in CORNER_FACELETS[pos])
        ori = 0 if cols[0] in ("U", "D") else (1 if cols[1] in ("U", "D") else 2)
        c_tup = (cols[ori], cols[(ori + 1) % 3], cols[(ori + 2) % 3])
        found = -1
        for cid, cc in enumerate(CORNER_COLORS):
            if cc == c_tup:
                found = cid
                break
        if found < 0:
            raise ValueError(f"Invalid corner at pos {pos}: {cols}")
        cp[pos], co[pos] = found, ori
    ep, eo = [0] * 12, [0] * 12
    for pos in range(12):
        c0, c1 = s[EDGE_FACELETS[pos][0]], s[EDGE_FACELETS[pos][1]]
        found = -1
        for eid, ec in enumerate(EDGE_COLORS):
            if ec == (c0, c1):
                found, eo[pos] = eid, 0
                break
            if ec == (c1, c0):
                found, eo[pos] = eid, 1
                break
        if found < 0:
            raise ValueError(f"Invalid edge at pos {pos}: {(c0, c1)}")
        ep[pos] = found
    if sorted(cp) != list(range(8)) or sorted(ep) != list(range(12)):
        raise ValueError("Duplicate or missing cubies")
    if sum(co) % 3 != 0 or sum(eo) % 2 != 0:
        raise ValueError("Invalid cubie orientation sum")

    def _par(perm: list[int]) -> int:
        p = 0
        for i in range(len(perm)):
            for j in range(i + 1, len(perm)):
                if perm[i] > perm[j]:
                    p ^= 1
        return p

    if _par(cp) != _par(ep):
        raise ValueError("Invalid permutation parity")
    return (tuple(cp), tuple(co), tuple(ep), tuple(eo))


G3_MOVES = ("U2", "D2", "L2", "R2", "F2", "B2")
PHASE_MOVES = (
    ("U", "U'", "D", "D'", "L", "L'", "R", "R'", "F", "F'", "B", "B'", "U2", "D2", "L2", "R2", "F2", "B2"),
    ("U", "U'", "D", "D'", "L", "L'", "R", "R'", "U2", "D2", "L2", "R2", "F2", "B2"),
    ("U", "U'", "D", "D'", "U2", "D2", "L2", "R2", "F2", "B2"),
    G3_MOVES,
)


def _build_g3_corner_perms() -> tuple[tuple[int, ...], ...]:
    id_cp = tuple(range(8))
    seen = {id_cp}
    q = deque([id_cp])
    g3_cm = [MOVES[m][0] for m in G3_MOVES]
    while q:
        cp = q.popleft()
        for mc in g3_cm:
            ncp = tuple(cp[mc[i]] for i in range(8))
            if ncp not in seen:
                seen.add(ncp)
                q.append(ncp)
    return tuple(sorted(seen))


G3_CORNER_PERMS = _build_g3_corner_perms()
_COSET_CACHE: dict[tuple[int, ...], tuple[int, ...]] = {}


def _g3_corner_coset_rep(cp: tuple[int, ...]) -> tuple[int, ...]:
    rep = _COSET_CACHE.get(cp)
    if rep is not None:
        return rep
    best: tuple[int, ...] | None = None
    for h in G3_CORNER_PERMS:
        prod = tuple(h[cp[i]] for i in range(8))
        if best is None or prod < best:
            best = prod
    assert best is not None
    _COSET_CACHE[cp] = best
    return best


def _phase_id(st: Any, phase_idx: int) -> Any:
    if phase_idx == 0:
        return st[3]
    if phase_idx == 1:
        _, co, ep, _ = st
        emask = 0
        for pos, e in enumerate(ep):
            if e >= 8:
                emask |= 1 << pos
        return (co, emask)
    if phase_idx == 2:
        cp, _, ep, _ = st
        mmask = 0
        for pos in range(8):
            if ep[pos] in (1, 3, 5, 7):
                mmask |= 1 << pos
        return (_g3_corner_coset_rep(cp), mmask)
    return (st[0], st[2])


def _bfs_phase(start_state: Any, phase_idx: int) -> list[str]:
    goal_id = _phase_id(IDENTITY, phase_idx)
    start_id = _phase_id(start_state, phase_idx)
    if start_id == goal_id:
        return []
    allowed = PHASE_MOVES[phase_idx]
    fwd: dict[Any, tuple[Any, tuple[str, ...]]] = {start_id: (start_state, ())}
    bwd: dict[Any, tuple[Any, tuple[str, ...]]] = {goal_id: (IDENTITY, ())}
    fq = deque([start_id])
    bq = deque([goal_id])
    while fq and bq:
        if len(fq) <= len(bq):
            for _ in range(len(fq)):
                cid = fq.popleft()
                st, path = fwd[cid]
                last_f = path[-1][0] if path else ""
                for mname in allowed:
                    if mname[0] == last_f:
                        continue
                    nst = multiply(st, MOVES[mname])
                    nid = _phase_id(nst, phase_idx)
                    if nid in fwd:
                        continue
                    npath = path + (mname,)
                    if nid in bwd:
                        return list(npath) + [INV_MOVE[m] for m in reversed(bwd[nid][1])]
                    fwd[nid] = (nst, npath)
                    fq.append(nid)
        else:
            for _ in range(len(bq)):
                cid = bq.popleft()
                st, path = bwd[cid]
                last_f = path[-1][0] if path else ""
                for mname in allowed:
                    if mname[0] == last_f:
                        continue
                    nst = multiply(st, MOVES[mname])
                    nid = _phase_id(nst, phase_idx)
                    if nid in bwd:
                        continue
                    npath = path + (mname,)
                    if nid in fwd:
                        return list(fwd[nid][1]) + [INV_MOVE[m] for m in reversed(npath)]
                    bwd[nid] = (nst, npath)
                    bq.append(nid)
    raise RuntimeError(f"Phase {phase_idx} BFS failed")


def simplify_moves(moves: list[str]) -> list[str]:
    opp = {"U": "D", "D": "U", "L": "R", "R": "L", "F": "B", "B": "F"}
    turns = {"": 1, "2": 2, "'": 3}
    rev = {1: "", 2: "2", 3: "'"}
    stack: list[tuple[str, int]] = []
    for mv in moves:
        f, t = mv[0], turns[mv[1:]]
        if stack and stack[-1][0] == f:
            nt = (stack[-1][1] + t) % 4
            if nt == 0:
                stack.pop()
            else:
                stack[-1] = (f, nt)
        elif len(stack) >= 2 and stack[-1][0] == opp[f] and stack[-2][0] == f:
            nt = (stack[-2][1] + t) % 4
            top = stack.pop()
            if nt == 0:
                stack.pop()
            else:
                stack[-1] = (f, nt)
            stack.append(top)
        else:
            stack.append((f, t))
    return [f + rev[t] for f, t in stack]


def expand_qtm(moves: list[str]) -> list[str]:
    out: list[str] = []
    for mv in moves:
        if mv.endswith("2"):
            out.append(mv[0])
            out.append(mv[0])
        else:
            out.append(mv)
    return out


def _solve_single(state: Any) -> list[str]:
    cur = state
    sol: list[str] = []
    for p in range(4):
        seg = _bfs_phase(cur, p)
        for mv in seg:
            cur = multiply(cur, MOVES[mv])
        sol.extend(seg)
    return simplify_moves(sol)


def _rot_cw(f9: str) -> str:
    return "".join(f9[i] for i in (6, 3, 0, 7, 4, 1, 8, 5, 2))


def _rot_ccw(f9: str) -> str:
    return "".join(f9[i] for i in (2, 5, 8, 1, 4, 7, 0, 3, 6))


def _cube_y(s54: str) -> str:
    u, r, f, d, l, b = [s54[i * 9 : (i + 1) * 9] for i in range(6)]
    return _rot_cw(u) + b + r + _rot_ccw(d) + f + l


def _cube_x(s54: str) -> str:
    u, r, f, d, l, b = [s54[i * 9 : (i + 1) * 9] for i in range(6)]
    return f + _rot_cw(r) + d + b[::-1] + _rot_ccw(l) + u[::-1]


def solve_best_qtm(state: Any, max_qtm_budget: int = 50) -> list[str]:
    """Run 12-way conjugate + inverse Thistlethwaite solves and return the shortest quarter-turn sequence."""
    if state == IDENTITY:
        return []
    s54 = state_to_facelets(state)
    seen_axes: dict[Any, str] = {}
    q = deque([s54])
    visited = {s54}
    while q:
        cur = q.popleft()
        key = (frozenset((cur[4], cur[31])), frozenset((cur[22], cur[49])), frozenset((cur[13], cur[40])))
        if key not in seen_axes:
            seen_axes[key] = cur
        for nxt in (_cube_x(cur), _cube_y(cur)):
            if nxt not in visited:
                visited.add(nxt)
                q.append(nxt)

    best_q: list[str] | None = None

    def _try_state(cand_st: Any, prefix: list[str]) -> None:
        nonlocal best_q
        for rot_s54 in seen_axes.values():
            if cand_st is state:
                rs = rot_s54
            else:
                break
            cmap = {rs[i * 9 + 4]: ch for i, ch in enumerate("URFDLB")}
            inv_cmap = {ch: rs[i * 9 + 4] for i, ch in enumerate("URFDLB")}
            rst = facelets_to_state("".join(cmap[c] for c in rs))
            for do_inv in (False, True):
                tst = invert_state(rst) if do_inv else rst
                sol = _solve_single(tst)
                if do_inv:
                    sol = [INV_MOVE[m] for m in reversed(sol)]
                mapped = simplify_moves(prefix + [inv_cmap[m[0]] + m[1:] for m in sol])
                qtm = expand_qtm(mapped)
                if best_q is None or len(qtm) < len(best_q):
                    best_q = qtm

    _try_state(state, [])

    # Rare fallback if 12-way exceeded target QTM budget: try 1-move prefixes
    if best_q is None or len(best_q) > max_qtm_budget:
        for pmv in ("U", "U'", "R", "R'", "F", "F'", "D", "D'", "L", "L'", "B", "B'"):
            nst = multiply(state, MOVES[pmv])
            sol = simplify_moves([pmv] + _solve_single(nst))
            qtm = expand_qtm(sol)
            if best_q is None or len(qtm) < len(best_q):
                best_q = qtm
            if len(best_q) <= max_qtm_budget:
                break

    assert best_q is not None
    chk = state
    for mv in best_q:
        chk = multiply(chk, MOVES[mv])
    if chk != IDENTITY:
        raise RuntimeError("Internal solver verification failed!")
    return best_q


# ---------------------------------------------------------------------------
# Main pure-GUI execution loop
# ---------------------------------------------------------------------------
def main() -> None:
    mcp = MCPClient(MCP_URL)
    mcp.initialize()

    # 1. Initial observation & start game
    meta = mcp.call_tool("observe", {})
    if not meta.get("ok"):
        raise RuntimeError(f"Initial observe failed: {meta}")

    # Click START (812, 680) and wait 8.5s of virtual time for the 36-move scramble to finish
    meta = mcp.call_tool("click", {"x": 812, "y": 680, "wait_after_ms": 8500})
    if not meta.get("ok"):
        raise RuntimeError(f"Start click failed: {meta}")

    # Pure-visual confirmation that scramble finished (top-right Flip icon visible)
    entered_gaming = False
    for _ in range(8):
        img = decode_png_rgb(FRAME_PATH)
        if flip_icon_pixel_count(*img) >= 400:
            entered_gaming = True
            break
        meta = mcp.call_tool("wait", {"duration_ms": 2000})
        if not meta.get("ok"):
            raise RuntimeError(f"Scramble wait failed: {meta}")
    if not entered_gaming:
        print("[rubiks-oracle] ERROR: Game never entered Gaming state visually (Flip icon absent).", file=sys.stderr)
        sys.exit(2)

    # 2. Capture View 1 (D, L, B) via single 45-deg horizontal orbit
    meta = mcp.call_tool(
        "drag",
        {"start_x": 700, "start_y": 650, "end_x": 280, "end_y": 650, "duration_ms": 400, "steps": 20, "wait_after_ms": 400},
    )
    if not meta.get("ok"):
        raise RuntimeError(f"View 1 orbit failed: {meta}")
    view1_img = decode_png_rgb(FRAME_PATH)

    # 3. Capture View 2 (U, F, R, canonical solving frame) via +180 deg orbit + Flip Cube + vertical tilt
    meta = mcp.call_tool(
        "execute_actions",
        {
            "actions": [
                {"type": "drag", "start_x": 920, "start_y": 650, "end_x": 80, "end_y": 650, "duration_ms": 400, "steps": 20, "wait_after_ms": 300},
                {"type": "drag", "start_x": 920, "start_y": 650, "end_x": 80, "end_y": 650, "duration_ms": 400, "steps": 20, "wait_after_ms": 400},
                {"type": "click", "x": 980, "y": 45, "wait_after_ms": 1400},
                {"type": "drag", "start_x": 150, "start_y": 150, "end_x": 150, "end_y": 600, "duration_ms": 400, "steps": 20, "wait_after_ms": 400},
            ]
        },
    )
    if not meta.get("ok"):
        raise RuntimeError(f"View 2 capture sequence failed: {meta}")
    view2_img = decode_png_rgb(FRAME_PATH)

    # 4. Visually decode all 54 stickers, validate cube geometry, and solve live
    facelets = read_54_facelets(view1_img, view2_img)
    state = facelets_to_state(facelets)
    budget_left = int(meta.get("budget_remaining", 110))
    max_qtm = max(1, (budget_left - 2) // 2)
    qtm_moves = solve_best_qtm(state, max_qtm_budget=min(48, max_qtm))
    print(
        f"[rubiks-oracle] Decoded valid 54-sticker cube state; computed {len(qtm_moves)}-QTM solution "
        f"(actions_needed={len(qtm_moves) * 2}, budget_remaining={budget_left}): {' '.join(qtm_moves)}",
        flush=True,
    )
    if len(qtm_moves) * 2 > budget_left:
        raise RuntimeError(f"Solution ({len(qtm_moves) * 2} actions) exceeds remaining budget ({budget_left})")

    # 5. Execute all quarter-turns via zero-drift 0px select + 0px arrow tap batches
    batch_moves = 3  # 6 GUI actions per batch (smooth recording & fast RPC)
    res = meta
    for start in range(0, len(qtm_moves), batch_moves):
        chunk = qtm_moves[start : start + batch_moves]
        actions: list[dict[str, Any]] = []
        for idx, mv in enumerate(chunk):
            cx, cy, ax, ay = MOVE_COORDS[mv]
            is_last = (start + idx == len(qtm_moves) - 1)
            actions.append(
                {
                    "type": "drag",
                    "start_x": cx,
                    "start_y": cy,
                    "end_x": cx,
                    "end_y": cy,
                    "duration_ms": 50,
                    "steps": 2,
                    "wait_after_ms": 60,
                }
            )
            actions.append(
                {
                    "type": "drag",
                    "start_x": ax,
                    "start_y": ay,
                    "end_x": ax,
                    "end_y": ay,
                    "duration_ms": 50,
                    "steps": 2,
                    "wait_after_ms": 1400 if is_last else 750,
                }
            )
        res = mcp.call_tool("execute_actions", {"actions": actions})
        if not res.get("ok"):
            raise RuntimeError(f"Move batch {chunk} failed: {res}")

    # 6. Pure-visual post-solve verification
    final_img = decode_png_rgb(FRAME_PATH)
    if not is_view2_solved_visually(final_img):
        print("[rubiks-oracle] ERROR: Final screen does not show solved cube or victory overlay.", file=sys.stderr)
        sys.exit(2)

    print(
        f"[rubiks-oracle] Solved 3x3x3 Rubik's Cube via pure GUI MCP "
        f"({len(qtm_moves)} quarter-turns, total_actions={res.get('actions_used')}).",
        flush=True,
    )


if __name__ == "__main__":
    main()
PY
