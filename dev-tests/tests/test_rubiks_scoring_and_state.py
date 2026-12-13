"""Domain tests: Rubik's Cube 3D scoring invariants, explicit RubiksPhase state machine,
engine-unlock baseline anchoring, restart neutrality, UI-exit preservation, and Oracle solver."""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import random
import tempfile
from pathlib import Path
from typing import Any

from ._helpers import ROOT, make_cube_snap, make_solid_png, make_solved_cube_save, score_rubiks
from gui_game_mcp.games.rubiks import CubeSnapshot, RubiksCube3DAdapter, RubiksPhase, parse_cube_save


def test_rubiks_translation_invariance() -> None:
    """Equal net sticker/face progress yields identical reward regardless of initial scramble baseline."""
    r_6 = score_rubiks(6, 20)
    r_13 = score_rubiks(13, 27)
    r_20 = score_rubiks(20, 34)
    r_30 = score_rubiks(30, 44)
    expected = round(0.50 * (14.0 / 48.0), 4)
    assert r_6 == r_13 == r_20 == r_30 == expected, (r_6, r_13, r_20, r_30, expected)

    f_0 = score_rubiks(10, 10, base_faces=0, cur_faces=2)
    f_1 = score_rubiks(10, 10, base_faces=1, cur_faces=3)
    f_2 = score_rubiks(10, 10, base_faces=2, cur_faces=4)
    expected_f = round(0.40 * (2.0 / 6.0), 4)
    assert f_0 == f_1 == f_2 == expected_f, (f_0, f_1, f_2, expected_f)

    # Combined delta clamp nets sticker loss against face gain before clamping at 0.0
    r_net = score_rubiks(13, 11, base_faces=0, cur_faces=1)
    assert r_net == round(0.40 * (1.0 / 6.0) + 0.50 * (-2.0 / 48.0), 4), r_net


def test_rubiks_restart_neutrality_and_floor() -> None:
    """Scheme A: restart re-anchors baseline, resets attempt moves, preserves cumulative moves,
    floors restarted baselines at initial baseline, and detects Login(4)/Records(5)/time resets."""
    adp = RubiksCube3DAdapter(target_cube_size=3)
    adp._record_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), step=0)
    adp._record_snapshot(make_cube_snap(state=1, aligned=6, state_hash="s1_base"), step=1)
    adp._record_snapshot(make_cube_snap(state=1, aligned=12, state_hash="s1_m1"), step=2)
    assert adp.valid_move_count == 1 and adp.total_valid_move_count == 1

    # Return to menu and start a luckier scramble (13/48 aligned)
    adp._record_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), step=3)
    s2_base = make_cube_snap(state=1, aligned=13, state_hash="s2_base")
    adp._record_snapshot(s2_base, step=4)
    assert adp.restart_count == 1 and adp.valid_move_count == 0 and adp.total_valid_move_count == 1

    r_zero, reason_zero, m_zero = adp.compute_score(s2_base)
    assert r_zero == 0.0 and reason_zero == "zero_valid_cube_moves"
    assert m_zero["valid_move_count"] == 0 and m_zero["total_valid_move_count"] == 1

    s2_moved = make_cube_snap(state=1, aligned=27, state_hash="s2_m1")
    adp._record_snapshot(s2_moved, step=5)
    r_after_restart, _, m_after = adp.compute_score(s2_moved)
    assert r_after_restart == score_rubiks(6, 20) == score_rubiks(13, 27)
    assert m_after["valid_move_count"] == 1 and m_after["total_valid_move_count"] == 2

    # Restart into a LOWER scramble (2/48) must floor effective baseline at initial 6/48
    adp_rst = RubiksCube3DAdapter(target_cube_size=3)
    adp_rst._record_snapshot(make_cube_snap(state=1, aligned=6, state_hash="s1"), step=1)
    adp_rst._record_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), step=2)
    # Transient mid-turn-36 frame after restart must NOT mask restart detection
    bad_mid36 = CubeSnapshot(**{**make_cube_snap(state=1, aligned=4, state_hash="mid").__dict__, "geometry_valid": False})
    adp_rst._record_snapshot(bad_mid36, step=3)
    adp_rst._record_snapshot(make_cube_snap(state=1, aligned=2, state_hash="s2_low"), step=4)
    assert adp_rst.restart_count == 1 and adp_rst.valid_move_count == 0
    s2_move = make_cube_snap(state=1, aligned=10, state_hash="s2_m1")
    adp_rst._record_snapshot(s2_move, step=5)
    r_rst, _, m_rst = adp_rst.compute_score(s2_move)
    assert m_rst["effective_baseline_aligned_movable"] == 6
    assert r_rst == round(0.50 * (4.0 / 48.0), 4), (r_rst, m_rst)

    # Menu return via Login(4) or Records(5) triggers restart re-anchor (no phantom progress)
    for ui_state in (4, 5):
        adp_ui_rst = RubiksCube3DAdapter(target_cube_size=3)
        assert adp_ui_rst.record_baseline_transition(make_cube_snap(state=1, aligned=10, solved_faces=0, state_hash="s1"), step=1)
        ui_snap = make_cube_snap(state=ui_state, aligned=0, state_hash="")
        adp_ui_rst._record_snapshot(ui_snap, step=2)
        new_scramble = make_cube_snap(state=1, aligned=16, solved_faces=1, state_hash="s2_luckier")
        ev_ui_rst = adp_ui_rst.evaluate_snapshot(new_scramble, action_count=3)
        assert ev_ui_rst.healthy is True and ev_ui_rst.reward == 0.0, (ui_state, ev_ui_rst)
        assert adp_ui_rst.restart_count == 1 and adp_ui_rst.valid_move_count == 0

    # Creator.time reset inside Gaming(1) also triggers restart re-anchor
    adp_gt_rst = RubiksCube3DAdapter(target_cube_size=3)
    assert adp_gt_rst.record_baseline_transition(make_cube_snap(state=1, aligned=10, solved_faces=0, state_hash="g1"), step=1)
    earlier_time_scramble = CubeSnapshot(**{**make_cube_snap(state=1, aligned=16, solved_faces=1, state_hash="g2").__dict__, "game_time": 0.25})
    ev_gt = adp_gt_rst.evaluate_snapshot(earlier_time_scramble, action_count=2)
    assert ev_gt.healthy is True and ev_gt.reward == 0.0 and adp_gt_rst.restart_count == 1, ev_gt


def test_rubiks_gates_and_monotonicity() -> None:
    """Hard validity gates (menu/Login/Records, wrong cube size, regression, monotonic ceiling < 0.90, Win 1.0)."""
    adp = RubiksCube3DAdapter(target_cube_size=3)
    s_menu = make_cube_snap(state=0, aligned=0, state_hash="")
    adp._record_snapshot(s_menu, step=0)
    assert adp.compute_score(s_menu)[0] == 0.0

    for ui_st in (4, 5):
        adp_ui = RubiksCube3DAdapter(target_cube_size=3)
        ev_ui = adp_ui.evaluate_snapshot(make_cube_snap(state=ui_st, aligned=0, state_hash=""), action_count=2)
        assert ev_ui.healthy is True and ev_ui.reward == 0.0, ev_ui

    adp2 = RubiksCube3DAdapter(target_cube_size=3)
    adp2._record_snapshot(make_cube_snap(state=1, cube_size=2, aligned=8, state_hash="a"), step=1)
    s2_win = make_cube_snap(state=2, cube_size=2, aligned=24, solved_faces=6, win=True, state_hash="b")
    adp2._record_snapshot(s2_win, step=2)
    assert adp2.compute_score(s2_win)[0] == 0.0

    assert score_rubiks(13, 11) == 0.0
    assert score_rubiks(6, 6) == 0.0

    prev = 0.0
    for cur in range(6, 48):
        r = score_rubiks(6, cur)
        assert r >= prev and r < 0.90
        prev = r

    adp_win = RubiksCube3DAdapter(target_cube_size=3)
    adp_win._record_snapshot(make_cube_snap(state=1, aligned=6, state_hash="s0"), step=1)
    s_win = make_cube_snap(state=2, aligned=48, solved_faces=6, win=True, state_hash="win")
    adp_win._record_snapshot(s_win, step=2)
    r_win, reason_win, _ = adp_win.compute_score(s_win)
    assert r_win == 1.0 and reason_win == "solved_native_win"


def test_rubiks_explicit_state_machine_phases() -> None:
    """Verify explicit RubiksPhase lifecycle: BOOT -> MENU -> SCRAMBLING -> PLAYING -> WON,
    restart cycle PLAYING -> MENU -> SCRAMBLING -> PLAYING, transient lock non-poisoning,
    and absorbing ANY -> ERROR on evidence corruption or probe failure."""
    # 1. Normal progression to WON (latched)
    adp = RubiksCube3DAdapter(target_cube_size=3)
    assert adp.phase is RubiksPhase.BOOT
    adp._record_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), step=0)
    assert adp.phase is RubiksPhase.MENU
    adp._record_snapshot(make_cube_snap(state=3, aligned=0, state_hash=""), step=1)
    assert adp.phase is RubiksPhase.SCRAMBLING
    assert adp.record_baseline_transition(make_cube_snap(state=1, aligned=10, state_hash="b0"), step=2) is True
    assert adp.phase is RubiksPhase.PLAYING

    # Transient mid-rotation locked frame must keep PLAYING (NOT enter ERROR)
    mid_rot = CubeSnapshot(**{**make_cube_snap(state=1, aligned=12, state_hash="rot").__dict__, "is_locked": True, "geometry_valid": False})
    adp._record_snapshot(mid_rot, step=3)
    assert adp.phase is RubiksPhase.PLAYING

    # Restart cycle: PLAYING -> MENU -> SCRAMBLING -> PLAYING
    adp._record_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), step=4)
    assert adp.phase is RubiksPhase.MENU
    adp._record_snapshot(make_cube_snap(state=3, aligned=0, state_hash=""), step=5)
    assert adp.phase is RubiksPhase.SCRAMBLING
    assert adp.record_baseline_transition(make_cube_snap(state=1, aligned=10, state_hash="b1"), step=6) is True
    assert adp.phase is RubiksPhase.PLAYING and adp.restart_count == 1

    # Reach WON and verify subsequent menu click preserves WON
    ev_win = adp.evaluate_snapshot(make_cube_snap(state=2, aligned=48, solved_faces=6, win=True, state_hash="win"), action_count=7)
    assert ev_win.healthy is True and ev_win.reward == 1.0 and adp.phase is RubiksPhase.WON
    ev_after = adp.evaluate_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), action_count=8)
    assert ev_after.healthy is True and ev_after.reward == 1.0 and adp.phase is RubiksPhase.WON

    # 2. Absorbing ERROR state: once entered, valid menu/playing/win frames CANNOT escape ERROR
    adp_err = RubiksCube3DAdapter(target_cube_size=3)
    adp_err.record_baseline_transition(make_cube_snap(state=1, aligned=10, state_hash="b0"), step=1)
    assert adp_err.phase is RubiksPhase.PLAYING
    ev_null = adp_err.evaluate_snapshot(None, action_count=2)
    assert ev_null.healthy is False and adp_err.phase is RubiksPhase.ERROR
    adp_err._record_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), step=3)
    assert adp_err.phase is RubiksPhase.ERROR
    ev_recover = adp_err.evaluate_snapshot(make_cube_snap(state=2, aligned=48, solved_faces=6, win=True, state_hash="w"), action_count=4)
    assert ev_recover.healthy is False and ev_recover.reward is None and adp_err.phase is RubiksPhase.ERROR


def test_flip_invariance_and_delayed_baseline() -> None:
    """Whole-cube Flip preserves SO(3) state_hash and valid_move_count=0; delayed baseline event
    yields identical reward and restart_count=0."""
    base_pieces = [
        ((h, i, j), (h, i, j), (0, 0, 0))
        for h in range(3)
        for i in range(3)
        for j in range(3)
        if not (h == 1 and i == 1 and j == 1)
    ]

    def _fmt_save(pieces: list[Any]) -> str:
        return "Save: " + ";".join(
            f"{h} {i} {j}:{px}:{py}:{pz}:{ex}:{ey}:{ez}"
            for (h, i, j), (px, py, pz), (ex, ey, ez) in pieces
        )

    u_turned = [
        ((h, i, j), (pz, py, 2 - px), (ex, (ey + 90) % 360, ez)) if py == 2 else ((h, i, j), (px, py, pz), (ex, ey, ez))
        for (h, i, j), (px, py, pz), (ex, ey, ez) in base_pieces
    ]
    u_flipped_180 = [
        ((h, i, j), (2 - px, py, 2 - pz), (ex, (ey + 180) % 360, ez))
        for (h, i, j), (px, py, pz), (ex, ey, ez) in u_turned
    ]
    u_flipped_90 = [
        ((h, i, j), (pz, py, 2 - px), (ex, (ey + 90) % 360, ez))
        for (h, i, j), (px, py, pz), (ex, ey, ez) in u_turned
    ]

    p_solved = parse_cube_save(_fmt_save(base_pieces))
    p_u = parse_cube_save(_fmt_save(u_turned))
    p_flip180 = parse_cube_save(_fmt_save(u_flipped_180))
    p_flip90 = parse_cube_save(_fmt_save(u_flipped_90))

    assert p_solved["geometry_valid"] and p_u["geometry_valid"]
    assert p_flip180["geometry_valid"] and p_flip90["geometry_valid"]
    assert p_u["state_hash"] != p_solved["state_hash"]
    assert p_u["aligned_movable_stickers"] == 36 and p_u["geometry_solved_faces"] == 2
    assert p_flip180["state_hash"] == p_u["state_hash"] == p_flip90["state_hash"]

    adp_flip = RubiksCube3DAdapter(target_cube_size=3)
    adp_flip.record_baseline_transition(make_cube_snap(state=1, aligned=36, solved_faces=2, state_hash=p_u["state_hash"]), step=1)
    r_flip = adp_flip.evaluate_snapshot(make_cube_snap(state=1, aligned=36, solved_faces=2, state_hash=p_flip180["state_hash"]), action_count=2)
    assert r_flip.healthy is True and r_flip.reward == 0.0 and r_flip.metrics["valid_move_count"] == 0

    s_base = CubeSnapshot(**{**make_cube_snap(state=1, aligned=6, solved_faces=0, state_hash="h_base").__dict__, "game_time": 0.25})
    s_final = CubeSnapshot(**{**make_cube_snap(state=1, aligned=8, solved_faces=0, state_hash="h_8").__dict__, "game_time": 2.50})

    adp_early = RubiksCube3DAdapter(target_cube_size=3)
    adp_early.record_baseline_transition(s_base, step=2)
    r_early = adp_early.evaluate_snapshot(s_final, action_count=3)

    adp_late = RubiksCube3DAdapter(target_cube_size=3)
    adp_late._record_snapshot(s_final, step=2)
    adp_late.record_baseline_transition(s_base, step=3)
    r_late = adp_late.evaluate_snapshot(s_final, action_count=3)

    assert r_early.healthy and r_late.healthy
    assert r_early.reward == r_late.reward == round(0.50 * (2.0 / 48.0), 4), (r_early, r_late)
    assert r_late.metrics["restart_count"] == 0 and r_late.metrics["valid_move_count"] == 1

    s_pre36 = CubeSnapshot(**{**make_cube_snap(state=1, aligned=4, solved_faces=0, state_hash="h_pre36").__dict__, "game_time": 0.01})
    adp_pre = RubiksCube3DAdapter(target_cube_size=3)
    adp_pre._record_snapshot(s_pre36, step=2)
    adp_pre.record_baseline_transition(s_base, step=3)
    r_pre = adp_pre.evaluate_snapshot(s_base, action_count=3)
    assert r_pre.healthy and r_pre.reward == 0.0 and r_pre.metrics["valid_move_count"] == 0, r_pre


def test_frame0_baseline_and_exact_engine_unlock() -> None:
    """Baseline anchors strictly on Controll.isLock post-turn-36 unlock; reverse undo exploit yields 0.0."""
    adp = RubiksCube3DAdapter(target_cube_size=3)
    adp._record_snapshot(make_cube_snap(state=3, aligned=0, state_hash=""), step=1)
    adp.record_baseline_transition(make_cube_snap(state=1, aligned=6, state_hash="h_base"), step=2)
    res = adp.evaluate_snapshot(make_cube_snap(state=1, aligned=8, state_hash="h_8"), action_count=2)
    assert res.healthy is True and res.reward == round(0.50 * (2.0 / 48.0), 4) and res.metrics["valid_move_count"] == 1

    # Reverse exploit blocked: worsening then undoing back to baseline yields 0.0
    adp2 = RubiksCube3DAdapter(target_cube_size=3)
    adp2.record_baseline_transition(make_cube_snap(state=1, aligned=13, state_hash="h_13"), step=2)
    assert adp2.evaluate_snapshot(make_cube_snap(state=1, aligned=4, state_hash="h_4"), action_count=2).reward == 0.0
    assert adp2.evaluate_snapshot(make_cube_snap(state=1, aligned=13, state_hash="h_13"), action_count=3).reward == 0.0

    # Locked mid-turn-36 snapshot does not anchor baseline or increment moves
    adp3 = RubiksCube3DAdapter(target_cube_size=3)
    locked_mid36 = CubeSnapshot(
        **{
            **make_cube_snap(state=1, aligned=4, state_hash="mid36_locked").__dict__,
            "game_time": 0.145,
            "is_locked": True,
            "controll_size": 3,
            "random_inter": 36,
            "saw_post_gaming_unlock": False,
            "loading_locked_frames": 240,
        }
    )
    adp3._record_snapshot(locked_mid36, step=1)
    assert adp3.has_entered_gaming is False and adp3.baseline is None and adp3.valid_move_count == 0
    assert adp3.record_baseline_transition(locked_mid36, step=1) is False
    ev_locked = adp3.evaluate_snapshot(locked_mid36, action_count=1)
    assert ev_locked.healthy is False and ev_locked.reward is None

    for label, overrides in (
        ("no_post_gaming_unlock", {"game_time": 0.161, "is_locked": False, "controll_size": 3, "random_inter": 36, "saw_post_gaming_unlock": False, "loading_locked_frames": 240}),
        ("game_time_too_early", {"game_time": 0.010, "is_locked": False, "controll_size": 3, "random_inter": 36, "saw_post_gaming_unlock": True, "loading_locked_frames": 240}),
        ("zero_loading_locked_frames", {"game_time": 0.161, "is_locked": False, "controll_size": 3, "random_inter": 36, "saw_post_gaming_unlock": True, "loading_locked_frames": 0}),
        ("wrong_random_inter", {"game_time": 0.161, "is_locked": False, "controll_size": 3, "random_inter": 12, "saw_post_gaming_unlock": True, "loading_locked_frames": 240}),
        ("controll_size_mismatch", {"game_time": 0.161, "is_locked": False, "controll_size": 2, "random_inter": 36, "saw_post_gaming_unlock": True, "loading_locked_frames": 240}),
    ):
        bad_base = CubeSnapshot(**{**make_cube_snap(state=1, aligned=4, state_hash=f"bad_{label}").__dict__, **overrides})
        assert adp3.record_baseline_transition(bad_base, step=2) is False, label
        assert adp3._baseline_authoritative is False and adp3.baseline is None

    good_base = CubeSnapshot(
        **{
            **make_cube_snap(state=1, aligned=6, state_hash="post_turn36").__dict__,
            "game_time": 0.161,
            "is_locked": False,
            "controll_size": 3,
            "random_inter": 36,
            "saw_post_gaming_unlock": True,
            "loading_locked_frames": 240,
        }
    )
    assert adp3.record_baseline_transition(good_base, step=3) is True
    idle_later = CubeSnapshot(**{**make_cube_snap(state=1, aligned=6, state_hash="post_turn36").__dict__, "game_time": 12.0, "is_locked": False, "controll_size": 3, "random_inter": 36})
    ev_idle = adp3.evaluate_snapshot(idle_later, action_count=5)
    assert ev_idle.healthy is True and ev_idle.reward == 0.0 and ev_idle.reason == "zero_valid_cube_moves"
    assert ev_idle.metrics["baseline_engine_unlocked"] is True and ev_idle.metrics["baseline_scramble_turns_expected"] == 36


def test_rubiks_ui_exit_preservation_and_restart_settlement() -> None:
    """Accidental UI exit preserves last active Gaming progress (without peak harvesting),
    and mid-restart timeout settles gracefully via virtual clock without false infra failure."""
    adp = RubiksCube3DAdapter(target_cube_size=3)
    adp.record_baseline_transition(make_cube_snap(state=1, aligned=6, state_hash="b0"), step=1)
    adp._record_snapshot(make_cube_snap(state=1, aligned=26, state_hash="m100"), step=101)
    expected_20 = round(0.50 * (20.0 / 48.0), 4)
    for ui_st in (0, 3, 4, 5):
        ev = adp.evaluate_snapshot(make_cube_snap(state=ui_st, aligned=0, state_hash=""), action_count=118)
        assert ev.healthy is True and ev.reward == expected_20, (ui_st, ev)
        assert ev.reason == "partial_progress_preserved_after_ui_exit" and ev.metrics.get("preserved_from_active_game") is True

    # Regression inside Gaming (6 -> 26 -> 6) followed by menu exit scores 0.0
    adp_reg = RubiksCube3DAdapter(target_cube_size=3)
    adp_reg.record_baseline_transition(make_cube_snap(state=1, aligned=6, state_hash="b0"), step=1)
    adp_reg._record_snapshot(make_cube_snap(state=1, aligned=26, state_hash="peak"), step=2)
    adp_reg._record_snapshot(make_cube_snap(state=1, aligned=6, state_hash="regressed"), step=3)
    ev_reg = adp_reg.evaluate_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), action_count=4)
    assert ev_reg.healthy is True and ev_reg.reward == 0.0

    # Mid-restart unsettled evaluate() settles by virtual clock -> healthy=True, reason="restart_in_progress"
    valid_save = make_solved_cube_save()

    class _StuckRestartPage:
        def __init__(self) -> None:
            self._v = 0.0

        async def evaluate(self, script: str, arg: Any = None) -> Any:
            if "__RUBIKS_WATCHER_INSTALLED__" in script:
                return None
            if "__RUBIKS_BASELINE_EVENTS__" in script:
                return []
            if "__RUBIKS_WATCHER_PENDING__" in script:
                return True
            if ".resume()" in script or ".pause()" in script:
                return None
            if "__VCLOCK__" in script and ".now()" in script:
                self._v += 4500.0
                return self._v
            return {
                "state": 1,
                "gameTime": 0.05,
                "nativeWin": True,
                "facesSolved": {k: True for k in ("forward", "back", "left", "right", "up", "down")},
                "saveLine": valid_save,
                "isLock": True,
                "controllSize": 3,
                "randomInter": 36,
            }

    adp_rst = RubiksCube3DAdapter(target_cube_size=3)
    adp_rst.record_baseline_transition(make_cube_snap(state=1, aligned=6, state_hash="b0"), step=1)
    adp_rst._record_snapshot(make_cube_snap(state=1, aligned=26, state_hash="m100"), step=101)
    adp_rst._record_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), step=102)
    adp_rst._baseline_authoritative = False
    ev_rst = asyncio.run(adp_rst.evaluate(_StuckRestartPage(), runtime_healthy=True, crash_reason=None, action_count=103))  # type: ignore[arg-type]
    assert ev_rst.healthy is True and ev_rst.reward == expected_20 and ev_rst.reason == "restart_in_progress", ev_rst


def test_rubiks_oracle_solver_and_blank_frame_rejection() -> None:
    """Verify y8-rubiks-cube-3d/solution/solve.sh is pure-GUI, solves random scrambles <= 48 QTM,
    and fails closed with exit(2) on blank frames."""
    solve_path = ROOT / "y8-rubiks-cube-3d" / "solution" / "solve.sh"
    assert solve_path.is_file() and os.access(solve_path, os.X_OK)
    solve_src = solve_path.read_text(encoding="utf-8")
    for forbidden in ("/dev/fixture", "8001", "verifier.token", "ENABLE_DEV_FIXTURES"):
        assert forbidden not in solve_src, f"Forbidden privileged reference {forbidden!r} in {solve_path}"

    py_src = solve_src.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    ns: dict[str, Any] = {}
    exec(compile(py_src.replace('if __name__ == "__main__":\n    main()', ""), str(solve_path), "exec"), ns)

    rng = random.Random(20260401)
    all_moves = list(ns["PHASE_MOVES"][0])
    multiply = ns["multiply"]
    moves_tbl = ns["MOVES"]
    identity = ns["IDENTITY"]
    solve_best_qtm = ns["solve_best_qtm"]
    facelets_to_state = ns["facelets_to_state"]
    state_to_facelets = ns["state_to_facelets"]

    for _ in range(10):
        st = identity
        for _ in range(40):
            st = multiply(st, moves_tbl[rng.choice(all_moves)])
        st = facelets_to_state(state_to_facelets(st))
        qtm = solve_best_qtm(st, max_qtm_budget=48)
        assert len(qtm) <= 48
        chk = st
        for mv in qtm:
            chk = multiply(chk, moves_tbl[mv])
        assert chk == identity

    with tempfile.TemporaryDirectory() as tmp:
        blank_png = Path(tmp) / "blank.png"
        blank_png.write_bytes(make_solid_png(1024, 768, (0x18, 0x20, 0x30)))

        class _InProcMockMCP:
            def __init__(self, _url: str) -> None:
                pass

            def initialize(self) -> None:
                pass

            def call_tool(self, _name: str, _args: dict[str, Any]) -> dict[str, Any]:
                return {"ok": True, "budget_remaining": 100}

        ns["MCPClient"] = _InProcMockMCP
        ns["FRAME_PATH"] = blank_png
        err_buf = io.StringIO()
        exited_code: int | None = None
        try:
            with contextlib.redirect_stderr(err_buf):
                ns["main"]()
        except SystemExit as exc:
            exited_code = int(exc.code) if isinstance(exc.code, int) else 1
        assert exited_code == 2 and "Flip icon absent" in err_buf.getvalue()


def run_all() -> int:
    tests = [
        test_rubiks_translation_invariance,
        test_rubiks_restart_neutrality_and_floor,
        test_rubiks_gates_and_monotonicity,
        test_rubiks_explicit_state_machine_phases,
        test_flip_invariance_and_delayed_baseline,
        test_frame0_baseline_and_exact_engine_unlock,
        test_rubiks_ui_exit_preservation_and_restart_settlement,
        test_rubiks_oracle_solver_and_blank_frame_rejection,
    ]
    for fn in tests:
        fn()
    return len(tests)


if __name__ == "__main__":
    n = run_all()
    print(f"test_rubiks_scoring_and_state: {n}/{n} passed")
