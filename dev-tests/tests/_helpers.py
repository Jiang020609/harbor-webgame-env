"""Shared synthetic builders and stdlib-safe stubs for verifier and MCP unit tests."""

from __future__ import annotations

import contextlib
import struct
import sys
import types
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT / "mcp-server") not in sys.path:
    sys.path.insert(0, str(ROOT / "mcp-server"))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from gui_game_mcp.games.rubiks import CubeSnapshot, RubiksCube3DAdapter
from gui_game_mcp.games.sokoban import transform_canonical_grid


def make_cube_snap(
    *,
    state: int = 1,
    cube_size: int = 3,
    aligned: int = 6,
    solved_faces: int = 0,
    win: bool = False,
    state_hash: str = "h0",
) -> CubeSnapshot:
    names = {0: "Creating", 1: "Gaming", 2: "Win", 3: "Loading", 4: "Login", 5: "Records"}
    pieces = cube_size**3 - max(0, cube_size - 2) ** 3
    total_m = 6 * (cube_size * cube_size - 1) if cube_size % 2 == 1 else 6 * cube_size * cube_size
    face_keys = ("forward", "back", "left", "right", "up", "down")
    faces_dict = {k: (i < solved_faces) for i, k in enumerate(face_keys)}
    return CubeSnapshot(
        game_state=state,
        game_state_name=names[state],
        game_time=12.5,
        cube_size=cube_size,
        piece_count=pieces if state in (1, 2) else 0,
        native_test_win=win,
        native_faces_solved=faces_dict,
        native_solved_face_count=solved_faces,
        aligned_movable_stickers=aligned,
        total_movable_stickers=total_m,
        geometry_solved_faces=solved_faces,
        geometry_valid=True,
        state_hash=state_hash,
        raw_save="",
        random_inter=(cube_size * 12) if state in (1, 2) else None,
        saw_post_gaming_unlock=True if state == 1 else None,
        loading_locked_frames=120 if state == 1 else None,
    )


def score_rubiks(base_aligned: int, cur_aligned: int, base_faces: int = 0, cur_faces: int = 0) -> float:
    adp = RubiksCube3DAdapter(target_cube_size=3)
    adp._record_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), step=0)
    adp._record_snapshot(make_cube_snap(state=1, aligned=base_aligned, solved_faces=base_faces, state_hash="init"), step=1)
    cur = make_cube_snap(state=1, aligned=cur_aligned, solved_faces=cur_faces, state_hash="moved")
    adp._record_snapshot(cur, step=2)
    reward, _, _ = adp.compute_score(cur)
    return reward


def make_solved_cube_save() -> str:
    return "Save: " + ";".join(
        f"{h} {i} {j}:{h}:{i}:{j}:0:0:0"
        for h in range(3)
        for i in range(3)
        for j in range(3)
        if not (h == 1 and i == 1 and j == 1)
    )


def make_valid_sokoban_board(
    level_index: int,
    boxes_on_goals: int,
    *,
    rot90: int = 0,
    mirror_x: bool = False,
) -> dict[str, Any]:
    """Build an authentic solvable canonical Canvas Sokoban board matching (level_index, boxes_on_goals, D4)."""
    templates: dict[tuple[int, int], tuple[str, ...]] = {
        (0, 1): (
            "########",
            "#  *   #",
            "#  $   #",
            "# @  . #",
            "#      #",
            "########",
        ),
        (2, 1): (
            "##########",
            "#   #    #",
            "# $   @* #",
            "### ## . #",
            "#   $  . #",
            "#        #",
            "##########",
        ),
        (2, 2): (
            "##########",
            "#   #    #",
            "#     @* #",
            "### ## * #",
            "#   $  . #",
            "#        #",
            "##########",
        ),
        (2, 3): (
            "##########",
            "#   #    #",
            "#      * #",
            "###@## * #",
            "#      * #",
            "#        #",
            "##########",
        ),
    }
    grid = transform_canonical_grid(templates[(level_index, boxes_on_goals)], rot90, mirror_x)
    return grid_to_board(grid)


def grid_to_board(grid: list[str] | tuple[str, ...]) -> dict[str, Any]:
    walls, goals, boxes = [], [], []
    player = [1, 1]
    for y, row in enumerate(grid):
        for x, ch in enumerate(row):
            if ch == "#":
                walls.append([x, y])
            elif ch == ".":
                goals.append([x, y])
            elif ch == "$":
                boxes.append([x, y])
            elif ch == "*":
                goals.append([x, y])
                boxes.append([x, y])
            elif ch == "@":
                player = [x, y]
    return {"grid_w": len(grid[0]), "grid_h": len(grid), "walls": walls, "goals": goals, "boxes": boxes, "player": player}


def make_solid_png(w: int, h: int, rgb: tuple[int, int, int]) -> bytes:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    idat = zlib.compress((b"\x00" + bytes(rgb) * w) * h, level=1)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


@contextlib.contextmanager
def playwright_and_recorder_stubs() -> Iterator[None]:
    """Provide lightweight stdlib-only stubs for playwright and PIL-backed recorder on bare host Python."""
    created: list[str] = []
    if "playwright.async_api" not in sys.modules:
        pw_pkg = types.ModuleType("playwright")
        pw_async = types.ModuleType("playwright.async_api")
        for cls_name in ("Browser", "BrowserContext", "Page", "Route", "async_playwright"):
            setattr(pw_async, cls_name, object)
        sys.modules["playwright"] = pw_pkg
        sys.modules["playwright.async_api"] = pw_async
        created.extend(["playwright", "playwright.async_api"])

    if "gui_game_mcp.recording" not in sys.modules:
        try:
            import PIL  # noqa: F401
        except ImportError:
            rec_mod = types.ModuleType("gui_game_mcp.recording")

            class _StubOverlay:
                def __init__(self, **kwargs: Any) -> None:
                    for k, v in kwargs.items():
                        setattr(self, k, v)

            class _StubRecorder:
                def __init__(self, recording_dir: Path, fps: int = 15, max_frames: int = 2400) -> None:
                    self.recording_dir = recording_dir
                    self.fps = fps
                    self.max_frames = max_frames
                    self.raw_dir = recording_dir / "raw"
                    self.frame_index = 0
                    self.frames_dropped = 0

                def add_frame(self, _png_bytes: bytes, _overlay: Any, repeat: int = 1, force_final: bool = False) -> None:
                    self.frame_index += repeat

                def encode_annotated_mp4(self) -> None:
                    return None

                def export_raw_video(self, _src: Path) -> None:
                    return None

            rec_mod.__path__ = []  # type: ignore[attr-defined]
            rec_mod.ActionOverlay = _StubOverlay  # type: ignore[attr-defined]
            rec_mod.GameplayRecorder = _StubRecorder  # type: ignore[attr-defined]
            rec_mod.add_coordinate_grid = lambda b: b  # type: ignore[attr-defined]
            for sub in (
                "gui_game_mcp.recording",
                "gui_game_mcp.recording.overlay",
                "gui_game_mcp.recording.recorder",
                "gui_game_mcp.recorder",
            ):
                sys.modules[sub] = rec_mod
                created.append(sub)
    try:
        yield
    finally:
        for mod in created:
            sys.modules.pop(mod, None)
