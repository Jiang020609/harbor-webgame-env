"""Domain tests: 2D Canvas Sokoban verifier invariants, level table, exact BFS deadlock
detection, action_count + board_seed + D4 canonical geometry, and Oracle blank-frame rejection."""

from __future__ import annotations

import asyncio
import contextlib
import http.server
import io
import json
import os
import socket
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

from ._helpers import ROOT, grid_to_board, make_solid_png, make_valid_sokoban_board
from gui_game_mcp.games.sokoban import Sokoban2DAdapter, is_sokoban_solvable


class _DummySokobanPage:
    def __init__(self, state: dict[str, Any]) -> None:
        self._state = state

    async def evaluate(self, _script: str) -> dict[str, Any]:
        return self._state


def test_sokoban_fixed_denominator() -> None:
    """+1 net box on level 3 yields identical reward whether baseline_boxes=0 or 1."""
    async def _eval(base_boxes: int, cur_boxes: int) -> float:
        adp = Sokoban2DAdapter()
        page = _DummySokobanPage(
            {
                "started": True,
                "level_index": 2,
                "total_levels": 3,
                "levels_cleared": 2,
                "all_cleared": False,
                "boxes_on_goals": cur_boxes,
                "total_boxes": 3,
                "level_initial_boxes_on_goals": base_boxes,
                "total_moves": 25,
                "level_moves": 4,
                "board_seed": 20260401,
                "level_transform": {"rot90": 0, "mirror_x": False},
                "board_state": make_valid_sokoban_board(2, cur_boxes),
            }
        )
        res = await adp.evaluate(page, runtime_healthy=True, crash_reason=None, action_count=26)  # type: ignore[arg-type]
        assert res.healthy and res.reward is not None
        return res.reward

    assert asyncio.run(_eval(0, 1)) == asyncio.run(_eval(1, 2)) == 0.7444


def test_sokoban_corrupted_counters_and_missing_board_state() -> None:
    """Missing keys, bool-as-int, impossible states, missing board_state, and contradictory
    total_moves/level_moves all fail closed (healthy=False, reward=None)."""
    soko = Sokoban2DAdapter()
    valid_state: dict[str, Any] = {
        "started": True,
        "level_index": 0,
        "total_levels": 3,
        "levels_cleared": 0,
        "all_cleared": False,
        "boxes_on_goals": 1,
        "total_boxes": 2,
        "level_initial_boxes_on_goals": 0,
        "total_moves": 3,
        "level_moves": 3,
        "board_seed": 20260401,
        "level_transform": {"rot90": 0, "mirror_x": False},
        "board_state": make_valid_sokoban_board(0, 1),
    }
    assert soko.evaluate_state(valid_state, action_count=4).healthy is True

    for missing_key in valid_state:
        if missing_key == "board_seed":
            continue
        truncated = {k: v for k, v in valid_state.items() if k != missing_key}
        r = soko.evaluate_state(truncated, action_count=4)
        assert r.healthy is False and r.reward is None, (missing_key, r)

    for case in (
        {**valid_state, "total_moves": True},
        {**valid_state, "boxes_on_goals": 5},
        {**valid_state, "levels_cleared": -1},
        {**valid_state, "total_boxes": 0},
        {**valid_state, "all_cleared": True, "levels_cleared": 1},
        {**valid_state, "levels_cleared": 3, "level_index": 0, "all_cleared": False},
        {**valid_state, "levels_cleared": 3, "level_index": 2, "all_cleared": True, "boxes_on_goals": 0, "total_boxes": 3},
        {**valid_state, "levels_cleared": 3, "level_index": 1, "all_cleared": True, "boxes_on_goals": 2, "total_boxes": 2},
        {**valid_state, "boxes_on_goals": 2, "total_boxes": 2, "all_cleared": False},
        {**valid_state, "levels_cleared": 1, "level_index": 0, "all_cleared": False},
        {**valid_state, "started": False, "levels_cleared": 1},
    ):
        r = soko.evaluate_state(case, action_count=4)
        assert r.healthy is False and r.reward is None, (case, r)

    # Missing or null board_state on deadlocked Level 2 fails closed
    l2_base = {
        "started": True, "level_index": 1, "total_levels": 3, "levels_cleared": 1,
        "all_cleared": False, "boxes_on_goals": 1, "total_boxes": 2,
        "level_initial_boxes_on_goals": 0, "total_moves": 75, "level_moves": 71,
    }
    for payload in (l2_base, {**l2_base, "board_state": None}):
        r = soko.evaluate_state(payload, action_count=120)
        assert r.healthy is False and r.reward is None

    # Contradictory total_moves=49 with level_moves=49 or 29 fails closed
    solved_l3 = make_valid_sokoban_board(2, 3)
    for bad_lm in (49, 29):
        ev_c = soko.evaluate_state(
            {
                "started": True, "level_index": 2, "total_levels": 3, "levels_cleared": 3,
                "all_cleared": True, "boxes_on_goals": 3, "total_boxes": 3,
                "level_initial_boxes_on_goals": 0, "total_moves": 49, "level_moves": bad_lm,
                "board_seed": 20260401, "level_transform": {"rot90": 0, "mirror_x": False},
                "board_state": solved_l3,
            },
            action_count=50,
        )
        assert ev_c.healthy is False and ev_c.reward is None, (bad_lm, ev_c)

    # Genuine optimal solve: total_moves=49, level_moves=28 -> 1.0
    ev_win = soko.evaluate_state(
        {
            "started": True, "level_index": 2, "total_levels": 3, "levels_cleared": 3,
            "all_cleared": True, "boxes_on_goals": 3, "total_boxes": 3,
            "level_initial_boxes_on_goals": 0, "total_moves": 49, "level_moves": 28,
            "board_seed": 20260401, "level_transform": {"rot90": 0, "mirror_x": False},
            "board_state": solved_l3,
        },
        action_count=50,
    )
    assert ev_win.healthy is True and ev_win.reward == 1.0


def test_sokoban_level_table_and_deadlock_bfs() -> None:
    """Level-table contradiction checks and exact BFS deadlock zero-partial-credit gate."""
    soko = Sokoban2DAdapter()

    for bad_state in (
        {"started": True, "level_index": 2, "total_levels": 3, "levels_cleared": 3, "all_cleared": True, "boxes_on_goals": 3, "total_boxes": 3, "level_initial_boxes_on_goals": 0, "total_moves": 3, "level_moves": 3},
        {"started": True, "level_index": 0, "total_levels": 1, "levels_cleared": 1, "all_cleared": True, "boxes_on_goals": 2, "total_boxes": 2, "level_initial_boxes_on_goals": 0, "total_moves": 50, "level_moves": 50},
        {"started": True, "level_index": 2, "total_levels": 3, "levels_cleared": 2, "all_cleared": False, "boxes_on_goals": 99, "total_boxes": 100, "level_initial_boxes_on_goals": 0, "total_moves": 120, "level_moves": 99},
        {"started": True, "level_index": 2, "total_levels": 3, "levels_cleared": 2, "all_cleared": False, "boxes_on_goals": 1, "total_boxes": 3, "level_initial_boxes_on_goals": 0, "total_moves": 2, "level_moves": 1},
    ):
        assert soko.evaluate_state(bad_state, action_count=5).healthy is False

    deadlock_grid = [
        "#########",
        "#   #   #",
        "#     * #",
        "#   #   #",
        "#$    .@#",
        "#   #   #",
        "#########",
    ]
    ev_dead = soko.evaluate_state(
        {
            "started": True, "level_index": 1, "total_levels": 3, "levels_cleared": 1,
            "all_cleared": False, "boxes_on_goals": 1, "total_boxes": 2,
            "level_initial_boxes_on_goals": 0, "total_moves": 75, "level_moves": 71,
            "board_seed": 20260401, "level_transform": {"rot90": 0, "mirror_x": False},
            "board_state": grid_to_board(deadlock_grid),
        },
        action_count=120,
    )
    assert ev_dead.healthy is True and ev_dead.metrics["active_level_deadlocked"] is True and ev_dead.reward == 0.3333

    solvable_grid = [
        "#########",
        "#   #   #",
        "#     * #",
        "#  @#   #",
        "# $   . #",
        "#   #   #",
        "#########",
    ]
    ev_live = soko.evaluate_state(
        {
            "started": True, "level_index": 1, "total_levels": 3, "levels_cleared": 1,
            "all_cleared": False, "boxes_on_goals": 1, "total_boxes": 2,
            "level_initial_boxes_on_goals": 0, "total_moves": 14, "level_moves": 10,
            "board_seed": 20260401, "level_transform": {"rot90": 0, "mirror_x": False},
            "board_state": grid_to_board(solvable_grid),
        },
        action_count=15,
    )
    assert ev_live.healthy is True and ev_live.metrics["active_level_deadlocked"] is False and ev_live.reward == 0.45

    level3_start = [
        "##########",
        "#   #    #",
        "# $  $ . #",
        "###@## . #",
        "#   $  . #",
        "#        #",
        "##########",
    ]
    b3 = grid_to_board(level3_start)
    assert is_sokoban_solvable(
        set(map(tuple, b3["walls"])),
        set(map(tuple, b3["goals"])),
        frozenset(map(tuple, b3["boxes"])),
        tuple(b3["player"]),
    ) is True

    ev_l3 = soko.evaluate_state(
        {
            "started": True, "level_index": 2, "total_levels": 3, "levels_cleared": 2,
            "all_cleared": False, "boxes_on_goals": 1, "total_boxes": 3,
            "level_initial_boxes_on_goals": 0, "total_moves": 25, "level_moves": 4,
            "board_seed": 20260401, "level_transform": {"rot90": 0, "mirror_x": False},
            "board_state": make_valid_sokoban_board(2, 1),
        },
        action_count=26,
    )
    assert ev_l3.healthy is True and ev_l3.metrics["active_level_deadlocked"] is False and ev_l3.reward == 0.7444


def test_sokoban_action_count_seed_and_d4_geometry() -> None:
    """Enforce action_count >= total_moves + 1, expected_seed match, and canonical D4 walls/goals."""
    soko = Sokoban2DAdapter(expected_seed=20260401)
    solved_l3: dict[str, Any] = {
        "started": True, "level_index": 2, "total_levels": 3, "levels_cleared": 3,
        "all_cleared": True, "boxes_on_goals": 3, "total_boxes": 3,
        "level_initial_boxes_on_goals": 0, "total_moves": 49, "level_moves": 28,
        "board_seed": 20260401, "level_transform": {"rot90": 0, "mirror_x": False},
        "board_state": make_valid_sokoban_board(2, 3),
    }
    for bad_ac in (0, 1, 49, -1, True):
        ev = soko.evaluate_state(solved_l3, action_count=bad_ac)  # type: ignore[arg-type]
        assert ev.healthy is False and ev.reward is None
    assert soko.evaluate_state(solved_l3, action_count=50).reward == 1.0

    soko_alt = Sokoban2DAdapter(expected_seed=20260402)
    assert soko_alt.evaluate_state(solved_l3, action_count=50).healthy is False
    assert soko_alt.evaluate_state({**solved_l3, "board_seed": 20260402}, action_count=50).healthy is False
    good_alt = {
        **solved_l3,
        "board_seed": 20260402,
        "level_transform": {"rot90": 1, "mirror_x": True},
        "board_state": make_valid_sokoban_board(2, 3, rot90=1, mirror_x=True),
    }
    assert soko_alt.evaluate_state(good_alt, action_count=50).reward == 1.0
    forged_open = {
        **good_alt,
        "board_state": {
            "grid_w": 7, "grid_h": 10,
            "walls": [[0, 0]], "goals": [[1, 1], [2, 1], [3, 1]],
            "boxes": [[1, 1], [2, 1], [3, 1]], "player": [1, 2],
        },
    }
    assert soko_alt.evaluate_state(forged_open, action_count=50).healthy is False


def test_sokoban_oracle_fails_on_blank_frame() -> None:
    """canvas-sokoban/solution/solve.sh must exit(2) on an unreadable blank 1024x768 frame."""
    solve_sh_text = (ROOT / "canvas-sokoban" / "solution" / "solve.sh").read_text(encoding="utf-8")
    py_body = solve_sh_text.split("exec python3 - <<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]

    with tempfile.TemporaryDirectory() as tmp:
        blank_png = Path(tmp) / "blank.png"
        blank_png.write_bytes(make_solid_png(1024, 768, (20, 25, 35)))

        ns: dict[str, Any] = {"__name__": "__not_main__"}
        exec(compile(py_body, "canvas-sokoban/solution/solve.sh", "exec"), ns)
        assert ns["parse_sokoban_from_png"](blank_png) is None
        assert ns["is_victory_screen"](blank_png) is False

        tool_calls_inproc: list[str] = []

        class _InProcMockMCP:
            def __init__(self, _url: str) -> None:
                pass

            def initialize(self) -> None:
                pass

            def call_tool(self, name: str, _args: dict[str, Any]) -> dict[str, Any]:
                tool_calls_inproc.append(name)
                return {"ok": True}

        ns["MCPClient"] = _InProcMockMCP
        ns["FRAME_PATH"] = blank_png
        err_buf = io.StringIO()
        exited_code: int | None = None
        try:
            with contextlib.redirect_stderr(err_buf):
                ns["main"]()
        except SystemExit as exc:
            exited_code = int(exc.code) if isinstance(exc.code, int) else 1
        assert exited_code == 2 and "Failed to parse Sokoban board" in err_buf.getvalue()
        assert tool_calls_inproc == ["observe", "key_press"]

        calls_seen: list[str] = []

        class _MockMCPHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: object) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                req = json.loads(self.rfile.read(length).decode("utf-8"))
                method = req.get("method", "")
                calls_seen.append(method)
                if method == "initialize":
                    body = {"jsonrpc": "2.0", "id": req.get("id"), "result": {"protocolVersion": "2024-11-05"}}
                else:
                    body = {"jsonrpc": "2.0", "id": req.get("id"), "result": {"content": [{"type": "text", "text": json.dumps({"ok": True})}]}}
                raw = json.dumps(body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = None
        try:
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockMCPHandler)
            port = srv.server_address[1]
            probe = socket.create_connection(("127.0.0.1", port), timeout=1.0)
            probe.close()
        except OSError:
            if srv is not None:
                srv.server_close()
            return

        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            env = {**os.environ, "MCP_URL": f"http://127.0.0.1:{port}/mcp", "FRAME_PATH": str(blank_png)}
            res = subprocess.run(
                ["bash", str(ROOT / "canvas-sokoban" / "solution" / "solve.sh")],
                env=env, capture_output=True, text=True, timeout=30,
            )
            assert res.returncode == 2 and "Failed to parse Sokoban board" in res.stderr and "tools/call" in calls_seen
        finally:
            srv.shutdown()
            srv.server_close()


def run_all() -> int:
    tests = [
        test_sokoban_fixed_denominator,
        test_sokoban_corrupted_counters_and_missing_board_state,
        test_sokoban_level_table_and_deadlock_bfs,
        test_sokoban_action_count_seed_and_d4_geometry,
        test_sokoban_oracle_fails_on_blank_frame,
    ]
    for fn in tests:
        fn()
    return len(tests)


if __name__ == "__main__":
    n = run_all()
    print(f"test_sokoban_verifier: {n}/{n} passed")
