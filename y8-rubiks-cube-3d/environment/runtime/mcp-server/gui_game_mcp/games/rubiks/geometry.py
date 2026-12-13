"""3D Rubik's Cube geometry reconstruction, SO(3) canonical hashing, and snapshot schema."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from typing import Any

FACE_TAG_WORDS = {
    "forward": 381671,
    "back": 381672,
    "left": 380940,
    "right": 380941,
    "up": 380938,
    "down": 380939,
}

GAMESTATE_NAMES = {
    0: "Creating",
    1: "Gaming",
    2: "Win",
    3: "Loading",
    4: "Login",
    5: "Records",
}

# Face normal directions for an NxNxN cube in CubeRubik.Construct:
# j == 0 -> forward (0, 0, -1), j == N-1 -> back (0, 0, +1)
# h == 0 -> left (-1, 0, 0),    h == N-1 -> right (+1, 0, 0)
# i == N-1 -> up (0, +1, 0),    i == 0 -> down (0, -1, 0)
AXIS_DIRS = (
    (1, 0, 0),
    (-1, 0, 0),
    (0, 1, 0),
    (0, -1, 0),
    (0, 0, 1),
    (0, 0, -1),
)


def _build_cube_rotations_24() -> tuple[tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]], ...]:
    """Generate all 24 proper 3D cube rotation matrices (SO(3) octahedral group, det = +1)."""
    rots = []
    for ex in AXIS_DIRS:
        for ey in AXIS_DIRS:
            if ex[0] * ey[0] + ex[1] * ey[1] + ex[2] * ey[2] != 0:
                continue
            ez = (
                ex[1] * ey[2] - ex[2] * ey[1],
                ex[2] * ey[0] - ex[0] * ey[2],
                ex[0] * ey[1] - ex[1] * ey[0],
            )
            rots.append((ex, ey, ez))
    return tuple(rots)


CUBE_ROTATIONS_24 = _build_cube_rotations_24()


def _apply_rot3(
    rot: tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]],
    vec: tuple[int, int, int],
) -> tuple[int, int, int]:
    r0, r1, r2 = rot
    vx, vy, vz = vec
    return (
        r0[0] * vx + r0[1] * vy + r0[2] * vz,
        r1[0] * vx + r1[1] * vy + r1[2] * vz,
        r2[0] * vx + r2[1] * vy + r2[2] * vz,
    )


def _rotate_unity_euler(vx: float, vy: float, vz: float, ex_deg: float, ey_deg: float, ez_deg: float) -> tuple[int, int, int]:
    """Apply Unity Transform.eulerAngles rotation (intrinsic Y-X-Z = extrinsic Z-X-Y: Ry * Rx * Rz)."""
    rx = math.radians(ex_deg)
    ry = math.radians(ey_deg)
    rz = math.radians(ez_deg)

    # 1. Rz
    cz, sz = math.cos(rz), math.sin(rz)
    x1 = vx * cz - vy * sz
    y1 = vx * sz + vy * cz
    z1 = vz

    # 2. Rx
    cx, sx = math.cos(rx), math.sin(rx)
    x2 = x1
    y2 = y1 * cx - z1 * sx
    z2 = y1 * sx + z1 * cx

    # 3. Ry
    cy, sy = math.cos(ry), math.sin(ry)
    x3 = x2 * cy + z2 * sy
    y3 = y2
    z3 = -x2 * sy + z2 * cy

    return (int(round(x3)), int(round(y3)), int(round(z3)))


@dataclass
class CubeSnapshot:
    game_state: int
    game_state_name: str
    game_time: float
    cube_size: int | None
    piece_count: int
    native_test_win: bool
    native_faces_solved: dict[str, bool]
    native_solved_face_count: int
    aligned_movable_stickers: int
    total_movable_stickers: int
    geometry_solved_faces: int
    geometry_valid: bool
    state_hash: str
    raw_save: str = ""
    geometry_faces_solved: dict[str, bool] | None = None
    ocf_possible_faces: dict[str, bool] | None = None
    structural_valid: bool = True
    evidence_error: str | None = None
    is_locked: bool = False
    controll_size: int | None = None
    random_inter: int | None = None
    saw_post_gaming_unlock: bool | None = None
    loading_locked_frames: int | None = None


def parse_cube_save(save_line: str) -> dict[str, Any]:
    """Parse `Save: h i j:px:py:pz:ex:ey:ez;...` and compute exact 6-face sticker alignment."""
    first_line = save_line.splitlines()[0].strip() if save_line else ""
    body = first_line
    if body.startswith("Save:"):
        body = body[len("Save:") :].strip()
    entries = [tok.strip() for tok in body.split(";") if tok.strip()]
    pieces: list[tuple[tuple[int, int, int], tuple[int, int, int], tuple[float, float, float]]] = []
    max_coord = -1
    tokens_ok = True
    snapped_ok = True
    raw_positions: list[tuple[float, float, float]] = []

    for tok in entries:
        parts = tok.split(":")
        if len(parts) != 7:
            tokens_ok = False
            continue
        name_coords = parts[0].strip().split()
        if len(name_coords) != 3:
            tokens_ok = False
            continue
        try:
            h, i, j = int(name_coords[0]), int(name_coords[1]), int(name_coords[2])
            px_f, py_f, pz_f = float(parts[1]), float(parts[2]), float(parts[3])
            ex, ey, ez = float(parts[4]), float(parts[5]), float(parts[6])
        except ValueError:
            tokens_ok = False
            continue
        if not all(math.isfinite(v) for v in (px_f, py_f, pz_f, ex, ey, ez)):
            tokens_ok = False
            continue
        px, py, pz = int(round(px_f)), int(round(py_f)), int(round(pz_f))
        if abs(px_f - px) > 0.15 or abs(py_f - py) > 0.15 or abs(pz_f - pz) > 0.15:
            snapped_ok = False
        for ang in (ex, ey, ez):
            rem = abs(ang % 90.0)
            if min(rem, 90.0 - rem) > 1.0:
                snapped_ok = False
        max_coord = max(max_coord, h, i, j)
        raw_positions.append((px_f, py_f, pz_f))
        pieces.append(((h, i, j), (px, py, pz), (ex, ey, ez)))

    if not pieces or max_coord < 1:
        return {
            "cube_size": None,
            "piece_count": 0,
            "aligned_movable_stickers": 0,
            "total_movable_stickers": 0,
            "geometry_solved_faces": 0,
            "geometry_faces_solved": None,
            "ocf_possible_faces": None,
            "structural_valid": False,
            "geometry_valid": False,
            "state_hash": "",
        }

    n = max_coord + 1
    expected_pieces = n**3 - max(0, n - 2) ** 3
    expected_ids = {
        (h, i, j)
        for h in range(n)
        for i in range(n)
        for j in range(n)
        if not (0 < h < n - 1 and 0 < i < n - 1 and 0 < j < n - 1)
    }

    cubie_descriptors: list[tuple[tuple[int, int, int], list[tuple[str, tuple[int, int, int]]]]] = []
    seen_ids: set[tuple[int, int, int]] = set()
    seen_positions: set[tuple[int, int, int]] = set()
    face_stickers: dict[tuple[int, int, int], list[tuple[str, bool]]] = {d: [] for d in AXIS_DIRS}
    color_normals: dict[str, list[tuple[int, int, int]]] = {tag: [] for tag in FACE_TAG_WORDS}
    color_world_coords8: dict[str, list[tuple[int, int, int]]] = {tag: [] for tag in FACE_TAG_WORDS}
    coords_in_bounds = all(
        (-1.0 <= px_f <= float(n)) and (-1.0 <= py_f <= float(n)) and (-1.0 <= pz_f <= float(n))
        for px_f, py_f, pz_f in raw_positions
    )
    outward_ok = tokens_ok and snapped_ok and coords_in_bounds

    for (h, i, j), (px, py, pz), (ex, ey, ez) in pieces:
        if (h, i, j) in seen_ids or (h, i, j) not in expected_ids:
            outward_ok = False
        seen_ids.add((h, i, j))
        if (px, py, pz) in seen_positions or (px, py, pz) not in expected_ids:
            outward_ok = False
        seen_positions.add((px, py, pz))

        orig_stickers: list[tuple[str, tuple[int, int, int]]] = []
        if j == 0:
            orig_stickers.append(("forward", (0, 0, -1)))
        if j == n - 1:
            orig_stickers.append(("back", (0, 0, 1)))
        if h == 0:
            orig_stickers.append(("left", (-1, 0, 0)))
        if h == n - 1:
            orig_stickers.append(("right", (1, 0, 0)))
        if i == n - 1:
            orig_stickers.append(("up", (0, 1, 0)))
        if i == 0:
            orig_stickers.append(("down", (0, -1, 0)))

        slot_boundary_faces = (
            int(px == 0 or px == n - 1)
            + int(py == 0 or py == n - 1)
            + int(pz == 0 or pz == n - 1)
        )
        if slot_boundary_faces != len(orig_stickers):
            outward_ok = False

        is_center = len(orig_stickers) == 1 and (n % 2 == 1) and (
            (h == n // 2 and i == n // 2)
            or (h == n // 2 and j == n // 2)
            or (i == n // 2 and j == n // 2)
        )

        placed_stickers: list[tuple[str, tuple[int, int, int]]] = []
        for color_tag, (nx0, ny0, nz0) in orig_stickers:
            rn = _rotate_unity_euler(nx0, ny0, nz0, ex, ey, ez)
            if rn not in face_stickers:
                outward_ok = False
                continue
            if (rn == (1, 0, 0) and px != n - 1) or (rn == (-1, 0, 0) and px != 0):
                outward_ok = False
            if (rn == (0, 1, 0) and py != n - 1) or (rn == (0, -1, 0) and py != 0):
                outward_ok = False
            if (rn == (0, 0, 1) and pz != n - 1) or (rn == (0, 0, -1) and pz != 0):
                outward_ok = False
            face_stickers[rn].append((color_tag, is_center))
            color_normals[color_tag].append(rn)
            color_world_coords8[color_tag].append(
                (px * 8 + rn[0] * 4, py * 8 + rn[1] * 4, pz * 8 + rn[2] * 4)
            )
            placed_stickers.append((color_tag, rn))

        centered_pos = (2 * px - (n - 1), 2 * py - (n - 1), 2 * pz - (n - 1))
        cubie_descriptors.append((centered_pos, placed_stickers))

    no_hollow_interior = all(
        not (0.6 < px_f < (n - 1.6) and 0.6 < py_f < (n - 1.6) and 0.6 < pz_f < (n - 1.6))
        for px_f, py_f, pz_f in raw_positions
    )
    structural_valid = (
        tokens_ok
        and coords_in_bounds
        and no_hollow_interior
        and (len(pieces) == expected_pieces)
        and (seen_ids == expected_ids)
        and (not snapped_ok or (outward_ok and seen_positions == expected_ids))
    )
    if not structural_valid or seen_positions != expected_ids:
        outward_ok = False

    best_canon: str | None = None
    for rot in CUBE_ROTATIONS_24:
        rows = []
        for cpos, pstickers in cubie_descriptors:
            rp = _apply_rot3(rot, cpos)
            rs = sorted((_apply_rot3(rot, rn), col) for col, rn in pstickers)
            rows.append((rp, rs))
        rows.sort()
        serial = ";".join(
            f"{rp[0]},{rp[1]},{rp[2]}:" + ",".join(f"{nrm[0]}.{nrm[1]}.{nrm[2]}={col}" for nrm, col in rs)
            for rp, rs in rows
        )
        if best_canon is None or serial < best_canon:
            best_canon = serial
    state_hash = hashlib.sha256((best_canon or "").encode("ascii")).hexdigest()[:16]

    aligned_movable = 0
    total_movable = 0
    solved_faces = 0
    expected_per_face = n * n

    for _d, stickers in face_stickers.items():
        if len(stickers) != expected_per_face:
            outward_ok = False
        if not stickers:
            continue
        center_colors = [c for c, is_c in stickers if is_c]
        if center_colors:
            target_color = center_colors[0]
            non_centers = [c for c, is_c in stickers if not is_c]
            total_movable += len(non_centers)
            aligned_movable += sum(1 for c in non_centers if c == target_color)
        else:
            counts: dict[str, int] = {}
            for c, _ in stickers:
                counts[c] = counts.get(c, 0) + 1
            target_color = max(counts, key=lambda k: counts[k])
            total_movable += len(stickers)
            aligned_movable += counts[target_color]

        if len(stickers) == expected_per_face and all(c == target_color for c, _ in stickers):
            solved_faces += 1

    geometry_faces_solved = {
        tag: (len(normals) == expected_per_face and len(set(normals)) == 1)
        for tag, normals in color_normals.items()
    }
    ocf_possible_faces: dict[str, bool] = {}
    for tag, coords_list in color_world_coords8.items():
        if geometry_faces_solved[tag]:
            ocf_possible_faces[tag] = True
            continue
        possible = False
        if len(coords_list) == expected_per_face:
            for axis_idx in range(3):
                vals = [pt[axis_idx] for pt in coords_list]
                if min(vals) < 0 and len({v for v in vals if v >= 0}) <= 1:
                    possible = True
                    break
        ocf_possible_faces[tag] = possible

    return {
        "cube_size": n,
        "piece_count": len(pieces),
        "expected_pieces": expected_pieces,
        "aligned_movable_stickers": aligned_movable,
        "total_movable_stickers": total_movable,
        "geometry_solved_faces": solved_faces,
        "geometry_faces_solved": geometry_faces_solved,
        "ocf_possible_faces": ocf_possible_faces,
        "structural_valid": structural_valid,
        "geometry_valid": structural_valid and outward_ok and (seen_positions == expected_ids),
        "state_hash": state_hash,
    }
