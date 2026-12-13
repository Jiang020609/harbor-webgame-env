"""Canonical warehouse geometry, D4 dihedral transforms, and exact BFS solvability check for Sokoban."""

from __future__ import annotations

from collections import deque
from typing import Any

# Canonical level table for Canvas Sokoban 2D (preserved under all D4 dihedral transforms).
DEFAULT_CANONICAL_SEED = 20260401
EXPECTED_TOTAL_LEVELS = 3
EXPECTED_BOXES_PER_LEVEL = (2, 2, 3)
# Exact optimal BFS minimum moves per level (4, 17, 28) and cumulative clear thresholds.
MIN_MOVES_PER_LEVEL = (4, 17, 28)
MIN_CUMULATIVE_MOVES_FOR_CLEARED = (0, 4, 21, 49)

CANONICAL_LEVEL_GRIDS: tuple[tuple[str, ...], ...] = (
    (
        "########",
        "#  .   #",
        "#  $   #",
        "# @$ . #",
        "#      #",
        "########",
    ),
    (
        "#########",
        "#   #   #",
        "# $   . #",
        "#  @#   #",
        "# $   . #",
        "#   #   #",
        "#########",
    ),
    (
        "##########",
        "#   #    #",
        "# $  $ . #",
        "###@## . #",
        "#   $  . #",
        "#        #",
        "##########",
    ),
)

ParsedBoard = tuple[set[tuple[int, int]], set[tuple[int, int]], frozenset[tuple[int, int]], tuple[int, int]]


def transform_canonical_grid(grid: tuple[str, ...], rot90: int, mirror_x: bool) -> list[str]:
    """Apply the exact D4 dihedral transform used by canvas-sokoban/index.html."""
    cur = [list(row) for row in grid]
    if mirror_x:
        cur = [list(reversed(row)) for row in cur]
    for _ in range(rot90 & 3):
        h = len(cur)
        w = len(cur[0])
        cur = [[cur[y][x] for y in range(h - 1, -1, -1)] for x in range(w)]
    return ["".join(row) for row in cur]


def expected_walls_and_goals(
    level_index: int, rot90: int, mirror_x: bool
) -> tuple[int, int, set[tuple[int, int]], set[tuple[int, int]]]:
    tgrid = transform_canonical_grid(CANONICAL_LEVEL_GRIDS[level_index], rot90, mirror_x)
    walls: set[tuple[int, int]] = set()
    goals: set[tuple[int, int]] = set()
    for y, row in enumerate(tgrid):
        for x, ch in enumerate(row):
            if ch == "#":
                walls.add((x, y))
            elif ch in (".", "*", "+"):
                goals.add((x, y))
    return len(tgrid[0]), len(tgrid), walls, goals


def parse_board_state(
    raw: Any,
    *,
    expected_boxes: int,
    expected_on_goals: int,
) -> tuple[ParsedBoard | None, str | None]:
    if not isinstance(raw, dict):
        return None, "board_state must be a dict"
    gw = raw.get("grid_w")
    gh = raw.get("grid_h")
    if isinstance(gw, bool) or not isinstance(gw, int) or isinstance(gh, bool) or not isinstance(gh, int):
        return None, "board_state grid_w/grid_h must be int"
    if not (3 <= gw <= 32 and 3 <= gh <= 32):
        return None, f"board_state dimensions out of range ({gw}x{gh})"

    def _parse_pts(val: Any, label: str) -> tuple[list[tuple[int, int]] | None, str | None]:
        if not isinstance(val, list):
            return None, f"board_state.{label} must be list"
        out: list[tuple[int, int]] = []
        for item in val:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                return None, f"board_state.{label} item must be [x, y]"
            x, y = item[0], item[1]
            if isinstance(x, bool) or not isinstance(x, int) or isinstance(y, bool) or not isinstance(y, int):
                return None, f"board_state.{label} coords must be int"
            if not (0 <= x < gw and 0 <= y < gh):
                return None, f"board_state.{label} coord out of bounds"
            out.append((x, y))
        return out, None

    walls_l, err = _parse_pts(raw.get("walls"), "walls")
    if err or walls_l is None:
        return None, err
    goals_l, err = _parse_pts(raw.get("goals"), "goals")
    if err or goals_l is None:
        return None, err
    boxes_l, err = _parse_pts(raw.get("boxes"), "boxes")
    if err or boxes_l is None:
        return None, err

    pl = raw.get("player")
    if not isinstance(pl, (list, tuple)) or len(pl) != 2:
        return None, "board_state.player must be [x, y]"
    px, py = pl[0], pl[1]
    if isinstance(px, bool) or not isinstance(px, int) or isinstance(py, bool) or not isinstance(py, int):
        return None, "board_state.player coords must be int"
    if not (0 <= px < gw and 0 <= py < gh):
        return None, "board_state.player out of bounds"
    player = (px, py)

    walls = set(walls_l)
    goals = set(goals_l)
    boxes = frozenset(boxes_l)
    if len(boxes) != len(boxes_l) or len(goals) != len(goals_l):
        return None, "board_state contains duplicate boxes or goals"
    if len(boxes) != expected_boxes or len(goals) != expected_boxes:
        return None, f"board_state box/goal count ({len(boxes)}/{len(goals)}) != total_boxes ({expected_boxes})"
    if player in walls or player in boxes or (boxes & walls) or (goals & walls):
        return None, "board_state contains overlapping wall/player/box"
    actual_on_goals = sum(1 for b in boxes if b in goals)
    if actual_on_goals != expected_on_goals:
        return None, f"board_state boxes_on_goals ({actual_on_goals}) != reported ({expected_on_goals})"
    return (walls, goals, boxes, player), None


def is_sokoban_solvable(
    walls: set[tuple[int, int]],
    goals: set[tuple[int, int]],
    start_boxes: frozenset[tuple[int, int]],
    start_player: tuple[int, int],
    *,
    max_states: int = 250_000,
) -> bool:
    """Exact BFS solvability check with corner-deadlock pruning.

    Covers the full reachable state space of all 3 levels (Level 1: 4,176,
    Level 2: 8,270, Level 3: 82,628 states) in ~35 ms. Returns False ONLY when
    the reachable search graph is exhausted with no goal state (proving deadlock).
    """
    if start_boxes == goals:
        return True

    def is_corner_deadlock(bx: int, by: int) -> bool:
        if (bx, by) in goals:
            return False
        up = (bx, by - 1) in walls
        dn = (bx, by + 1) in walls
        lf = (bx - 1, by) in walls
        rt = (bx + 1, by) in walls
        return (up or dn) and (lf or rt)

    for bx, by in start_boxes:
        if is_corner_deadlock(bx, by):
            return False

    start = (start_player, start_boxes)
    visited: set[tuple[tuple[int, int], frozenset[tuple[int, int]]]] = {start}
    q: deque[tuple[tuple[int, int], frozenset[tuple[int, int]]]] = deque([start])
    dirs = ((0, -1), (0, 1), (-1, 0), (1, 0))

    while q and len(visited) < max_states:
        (px, py), boxes = q.popleft()
        for dx, dy in dirs:
            nx, ny = px + dx, py + dy
            if (nx, ny) in walls:
                continue
            if (nx, ny) in boxes:
                bx, by = nx + dx, ny + dy
                if (bx, by) in walls or (bx, by) in boxes or is_corner_deadlock(bx, by):
                    continue
                nboxes = frozenset((boxes - {(nx, ny)}) | {(bx, by)})
                if nboxes == goals:
                    return True
            else:
                nboxes = boxes
            nxt = ((nx, ny), nboxes)
            if nxt not in visited:
                visited.add(nxt)
                q.append(nxt)
    return bool(q)
