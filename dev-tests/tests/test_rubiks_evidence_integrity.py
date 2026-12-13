"""Domain tests: Rubik's Cube 3D fail-closed evidence integrity, win locking, geometry bounds,
native-vs-geometry consistency, probe loss latching, and baseline evidence checks."""

from __future__ import annotations

import asyncio
from typing import Any

from ._helpers import ROOT, make_cube_snap, make_solved_cube_save
from gui_game_mcp.games.rubiks import CubeSnapshot, RubiksCube3DAdapter, RubiksPhase, parse_cube_save


def test_rubiks_win_lock_and_probe_markers() -> None:
    """Exact Unity Controll.isLock + RandomInter markers present; Win lock preserves 1.0 across
    post-solve menu/twist clicks while still failing closed on engine crash."""
    src = (ROOT / "mcp-server" / "gui_game_mcp" / "games" / "rubiks" / "probe.py").read_text(encoding="utf-8")
    assert "REQUIRED_STABLE_FRAMES" not in src
    for marker in (
        "DYN_OBJECT_FIND_OBJECTS_OF_TYPE",
        "CONTROLL_RANDOM_INTER_OFFSET",
        "CONTROLL_IS_LOCK_OFFSET",
        "sawPostGamingLock",
        "loadingLockedFrames",
    ):
        assert marker in src, f"Missing exact engine unlock marker {marker!r}"

    adp_win = RubiksCube3DAdapter(target_cube_size=3)
    adp_win.record_baseline_transition(make_cube_snap(state=1, aligned=6, state_hash="base"), step=1)
    s_win = make_cube_snap(state=2, aligned=48, solved_faces=6, win=True, state_hash="win")
    r_w = adp_win.evaluate_snapshot(s_win, action_count=2)
    assert r_w.healthy is True and r_w.reward == 1.0 and adp_win.win_locked is True

    r_menu = adp_win.evaluate_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), action_count=3)
    assert r_menu.healthy is True and r_menu.reward == 1.0 and r_menu.reason == "solved_native_win_locked"

    s_post_twist = make_cube_snap(state=2, aligned=36, solved_faces=2, win=False, state_hash="twisted")
    r_twist = adp_win.evaluate_snapshot(s_post_twist, action_count=4)
    assert r_twist.healthy is True and r_twist.reward == 1.0 and r_twist.reason == "solved_native_win_locked"

    r_crash = adp_win.evaluate_snapshot(None, action_count=5)
    assert r_crash.healthy is False and r_crash.reward is None and adp_win.phase is RubiksPhase.ERROR


def test_rubiks_raw_type_validation_and_missing_save_fail_closed() -> None:
    """Missing SaveGame, None cube_size, invalid Creator.state, failed per-face probes,
    and malformed raw probe types all fail closed (healthy=False, reward=None)."""
    adp = RubiksCube3DAdapter(target_cube_size=3)
    res_init = adp.evaluate_snapshot(make_cube_snap(state=1, aligned=6, state_hash="init"), action_count=2)
    assert res_init.healthy is True and res_init.reward == 0.0

    for bad_snap in (
        CubeSnapshot(1, "Gaming", 20.0, 0, 0, False, {}, 0, 0, 0, 0, False, "", ""),
        CubeSnapshot(1, "Gaming", 5.0, None, 0, False, {}, 0, 0, 0, 0, False, "", ""),
        CubeSnapshot(**{**make_cube_snap(state=1, aligned=10, state_hash="bad").__dict__, "geometry_valid": False}),
        CubeSnapshot(**{**make_cube_snap(state=1).__dict__, "game_state": 99, "game_state_name": "Unknown(99)"}),
    ):
        r = RubiksCube3DAdapter(target_cube_size=3).evaluate_snapshot(bad_snap, action_count=3)
        assert r.healthy is False and r.reward is None, (bad_snap, r)

    # Genuine valid 2x2x2 cube still evaluates healthy=True, reward=0.0 (wrong_cube_size)
    res_2x2 = RubiksCube3DAdapter(target_cube_size=3).evaluate_snapshot(
        make_cube_snap(state=1, cube_size=2, aligned=8, state_hash="valid2x2"), action_count=2
    )
    assert res_2x2.healthy is True and res_2x2.reward == 0.0 and "wrong_cube_size" in res_2x2.reason

    # Solved cube with 1/6 or 6/6 failed per-face probes or missing face keys -> fail closed
    face_keys = ("forward", "back", "left", "right", "up", "down")
    for failed_faces in (1, 6):
        adp_w = RubiksCube3DAdapter(target_cube_size=3)
        adp_w.record_baseline_transition(make_cube_snap(state=1, aligned=6, state_hash="base"), step=1)
        solved_full = make_cube_snap(state=2, aligned=48, solved_faces=6, win=True, state_hash="solved")
        corrupted = CubeSnapshot(
            **{
                **solved_full.__dict__,
                "native_faces_solved": {k: (i >= failed_faces) for i, k in enumerate(face_keys)},
                "native_solved_face_count": 6 - failed_faces,
            }
        )
        r = adp_w.evaluate_snapshot(corrupted, action_count=5)
        assert r.healthy is False and r.reward is None

    adp_miss = RubiksCube3DAdapter(target_cube_size=3)
    adp_miss.record_baseline_transition(make_cube_snap(state=1, aligned=6, state_hash="base"), step=1)
    solved_miss = CubeSnapshot(
        **{
            **make_cube_snap(state=2, aligned=48, solved_faces=6, win=True, state_hash="solved").__dict__,
            "native_faces_solved": {"forward": True},
            "native_solved_face_count": 1,
        }
    )
    assert adp_miss.evaluate_snapshot(solved_miss, action_count=5).healthy is False

    # Pre-cast type validation in snapshot_from_raw
    valid_solved_save = make_solved_cube_save()
    all_true = {k: True for k in face_keys}
    for bad_raw in (
        {"state": True, "gameTime": 1.0, "nativeWin": True, "facesSolved": all_true, "saveLine": valid_solved_save},
        {"state": 1.9, "gameTime": 1.0, "nativeWin": True, "facesSolved": all_true, "saveLine": valid_solved_save},
        {"state": "2", "gameTime": 1.0, "nativeWin": True, "facesSolved": all_true, "saveLine": valid_solved_save},
        {"state": 1, "nativeWin": True, "facesSolved": all_true, "saveLine": valid_solved_save},
        {"state": 1, "gameTime": 1.0, "nativeWin": True, "facesSolved": {**all_true, "forward": "no"}, "saveLine": valid_solved_save},
        {"state": 1, "gameTime": 0.2, "nativeWin": True, "facesSolved": all_true, "saveLine": valid_solved_save, "isLock": 1},
        {"state": 1, "gameTime": 0.2, "nativeWin": True, "facesSolved": all_true, "saveLine": valid_solved_save, "controllSize": True},
        {"state": 1, "gameTime": 0.2, "nativeWin": True, "facesSolved": all_true, "saveLine": valid_solved_save, "randomInter": "36"},
        {"state": 1, "gameTime": 0.2, "nativeWin": True, "facesSolved": all_true, "saveLine": valid_solved_save, "sawPostGamingLock": 1},
        {"state": 1, "gameTime": 0.2, "nativeWin": True, "facesSolved": all_true, "saveLine": valid_solved_save, "loadingLockedFrames": False},
    ):
        snap_bad = RubiksCube3DAdapter._snapshot_from_raw(bad_raw)
        ev_bad = RubiksCube3DAdapter().evaluate_snapshot(snap_bad, action_count=2)
        assert ev_bad.healthy is False and ev_bad.reward is None, (bad_raw, ev_bad)

    # Debug.Log suffix without trailing semicolon still parses cleanly
    p_suffix = parse_cube_save(valid_solved_save + "\n\n(Filename: ./Runtime/Export/Debug.bindings.h Line: 51)")
    assert p_suffix["geometry_valid"] is True and p_suffix["piece_count"] == 26


def test_rubiks_native_geometry_conflicts_and_d2_ocf_allowance() -> None:
    """Native-vs-geometry conflict fails closed (even after menu exit), while genuine Unity D2
    Ocf negative-coordinate quirk is allowed and scored strictly by true geometry faces."""
    # Per-face boolean mismatch (same count=2, wrong face names) -> fail closed
    u_turned_save = "Save: " + ";".join(
        f"{h} {i} {j}:{j if i == 2 else h}:{i}:{2 - h if i == 2 else j}:0:{90 if i == 2 else 0}:0"
        for h in range(3)
        for i in range(3)
        for j in range(3)
        if not (h == 1 and i == 1 and j == 1)
    )
    wrong_faces = {"forward": True, "back": True, "left": False, "right": False, "up": False, "down": False}
    snap_wf = RubiksCube3DAdapter._snapshot_from_raw(
        {"state": 1, "gameTime": 5.0, "nativeWin": False, "facesSolved": wrong_faces, "saveLine": u_turned_save}
    )
    assert snap_wf.geometry_valid is True and snap_wf.geometry_solved_faces == 2
    assert RubiksCube3DAdapter().evaluate_snapshot(snap_wf, action_count=2).healthy is False

    # Conflicting snapshot (+10 stickers, native=2 faces, geom=0 faces) + menu exit -> fail closed
    adp_conf = RubiksCube3DAdapter(target_cube_size=3)
    adp_conf.record_baseline_transition(make_cube_snap(state=1, aligned=6, solved_faces=0, state_hash="b0"), step=1)
    conflicting = CubeSnapshot(
        **{
            **make_cube_snap(state=1, aligned=16, solved_faces=0, state_hash="conf1").__dict__,
            "native_solved_face_count": 2,
            "native_faces_solved": wrong_faces,
            "geometry_solved_faces": 0,
        }
    )
    adp_conf._record_snapshot(conflicting, step=2)
    menu_snap = make_cube_snap(state=0, aligned=0, state_hash="")
    assert adp_conf.compute_score(menu_snap)[0] == 0.0
    ev_conf_menu = adp_conf.evaluate_snapshot(menu_snap, action_count=3)
    assert ev_conf_menu.healthy is False and ev_conf_menu.reward is None

    # Genuine Unity D2 (180-deg bottom turn) Ocf quirk: 4 native vs 2 geometry faces -> allowed
    d2_save = "Save: " + ";".join(
        f"{h} {i} {j}:{(2 - h) if i == 0 else h}:{i}:{(2 - j) if i == 0 else j}:0:{180 if i == 0 else 0}:0"
        for h in range(3)
        for i in range(3)
        for j in range(3)
        if not (h == 1 and i == 1 and j == 1)
    )
    d2_native_faces = {"forward": True, "back": False, "left": True, "right": False, "up": True, "down": True}
    snap_d2 = RubiksCube3DAdapter._snapshot_from_raw(
        {"state": 1, "gameTime": 40.0, "nativeWin": False, "facesSolved": d2_native_faces, "saveLine": d2_save}
    )
    assert snap_d2.geometry_valid is True and snap_d2.geometry_solved_faces == 2 and snap_d2.native_solved_face_count == 4
    adp_d2 = RubiksCube3DAdapter(target_cube_size=3)
    adp_d2.record_baseline_transition(make_cube_snap(state=1, aligned=6, solved_faces=0, state_hash="b0"), step=1)
    mid_rot = CubeSnapshot(
        **{
            **make_cube_snap(state=1, aligned=12, solved_faces=0, state_hash="midrot").__dict__,
            "is_locked": True,
            "geometry_valid": False,
            "total_movable_stickers": 32,
        }
    )
    adp_d2._record_snapshot(mid_rot, step=2)
    ev_d2 = adp_d2.evaluate_snapshot(snap_d2, action_count=3)
    assert ev_d2.healthy is True and ev_d2.reward == round(0.50 * (30.0 / 48.0) + 0.40 * (2.0 / 6.0), 4)
    win_after_d2 = CubeSnapshot(**{**make_cube_snap(state=2, aligned=48, solved_faces=6, win=True, state_hash="win").__dict__, "game_time": 45.0})
    ev_d2_win = adp_d2.evaluate_snapshot(win_after_d2, action_count=4)
    assert ev_d2_win.healthy is True and ev_d2_win.reward == 1.0, ev_d2_win


def test_rubiks_structural_geometry_corruption_and_missing_baseline() -> None:
    """Premature game_time, direct Win without baseline, tilted Euler angles, duplicate cubie IDs,
    center OOB (99), hollow interior (1,1,1), and watcher-missing baseline all fail closed."""
    all_true = {k: True for k in ("forward", "back", "left", "right", "up", "down")}
    all_false = {k: False for k in all_true}
    valid_save = make_solved_cube_save()

    # Premature game_time, direct Win without baseline, corrupted counts
    prem_snap = CubeSnapshot(**{**make_cube_snap(state=1, aligned=6, state_hash="prem").__dict__, "game_time": 0.01, "random_inter": 36, "controll_size": 3})
    assert RubiksCube3DAdapter().evaluate_snapshot(prem_snap, action_count=2).healthy is False
    assert RubiksCube3DAdapter().evaluate_snapshot(make_cube_snap(state=2, aligned=48, solved_faces=6, win=True, state_hash="w"), action_count=2).healthy is False

    adp_pc = RubiksCube3DAdapter(target_cube_size=3)
    adp_pc.record_baseline_transition(make_cube_snap(state=1, aligned=6, state_hash="b0"), step=1)
    assert adp_pc.evaluate_snapshot(CubeSnapshot(**{**make_cube_snap(state=1, aligned=10, state_hash="m1").__dict__, "piece_count": 20}), action_count=2).healthy is False
    assert RubiksCube3DAdapter().evaluate_snapshot(CubeSnapshot(**{**make_cube_snap(state=1, aligned=10, state_hash="m2").__dict__, "total_movable_stickers": 24}), action_count=2).healthy is False
    assert RubiksCube3DAdapter().evaluate_snapshot(make_cube_snap(state=2, aligned=40, solved_faces=6, win=True, state_hash="m3"), action_count=2).healthy is False

    # Unsnapped 15-degree Euler tilt rejected
    tilted_save = "Save: " + ";".join(
        f"{h} {i} {j}:{h}:{i}:{j}:0:{15.0 if (h == 0 and i == 0 and j == 0) else 0}:0"
        for h in range(3)
        for i in range(3)
        for j in range(3)
        if not (h == 1 and i == 1 and j == 1)
    )
    assert parse_cube_save(tilted_save)["geometry_valid"] is False

    # Async evaluate() with corrupted controllSize or broken watcher fails closed
    class _CorruptEvalPage:
        def __init__(self, payload: dict[str, Any], watcher_pending: bool = True) -> None:
            self._payload = payload
            self._pending = watcher_pending
            self._v = 0.0

        async def evaluate(self, script: str, arg: Any = None) -> Any:
            if "__RUBIKS_WATCHER_INSTALLED__" in script:
                return None
            if "__RUBIKS_BASELINE_EVENTS__" in script:
                return []
            if "__RUBIKS_WATCHER_PENDING__" in script:
                return self._pending
            if ".resume()" in script or ".pause()" in script:
                return None
            if "__VCLOCK__" in script and ".now()" in script:
                self._v += 4500.0
                return self._v
            return self._payload

    assert asyncio.run(
        RubiksCube3DAdapter().evaluate(
            _CorruptEvalPage({"state": 1, "gameTime": 0.2, "nativeWin": True, "facesSolved": all_true, "saveLine": valid_save, "isLock": True, "controllSize": 2, "randomInter": 36}),  # type: ignore[arg-type]
            runtime_healthy=True, crash_reason=None, action_count=5,
        )
    ).healthy is False

    assert asyncio.run(
        RubiksCube3DAdapter().evaluate(
            _CorruptEvalPage({"state": 1, "gameTime": 1.0, "nativeWin": True, "facesSolved": all_true, "saveLine": valid_save, "isLock": False, "controllSize": 3, "randomInter": 36}, watcher_pending=True),  # type: ignore[arg-type]
            runtime_healthy=True, crash_reason=None, action_count=5,
        )
    ).healthy is False

    # Missing baseline transition event (_watcher_installed=True, _baseline_authoritative=False) + Win fails closed
    adp_nobase = RubiksCube3DAdapter(target_cube_size=3)
    adp_nobase._watcher_installed = True
    adp_nobase._record_snapshot(make_cube_snap(state=1, aligned=10, state_hash="prov_g"), step=1)
    s_win = make_cube_snap(state=2, aligned=48, solved_faces=6, win=True, state_hash="win_h")
    adp_nobase._record_snapshot(s_win, step=2)
    assert adp_nobase.win_locked is False
    assert adp_nobase.evaluate_snapshot(s_win, action_count=2).healthy is False
    assert asyncio.run(
        adp_nobase.evaluate(
            _CorruptEvalPage({"state": 2, "gameTime": 15.0, "nativeWin": True, "facesSolved": all_true, "saveLine": valid_save, "isLock": False, "controllSize": 3, "randomInter": 36}, watcher_pending=False),  # type: ignore[arg-type]
            runtime_healthy=True, crash_reason=None, action_count=3,
        )
    ).healthy is False

    # Duplicate cubie ID after real progress + menu exit fails closed
    adp_dup = RubiksCube3DAdapter(target_cube_size=3)
    adp_dup.record_baseline_transition(make_cube_snap(state=1, aligned=10, solved_faces=0, state_hash="b0"), step=1)
    adp_dup._record_snapshot(make_cube_snap(state=1, aligned=36, solved_faces=1, state_hash="prog"), step=2)
    dup_tokens = [
        f"{h} {i} {j}:{h}:{i}:{j}:0:0:0"
        for h in range(3) for i in range(3) for j in range(3) if not (h == 1 and i == 1 and j == 1)
    ]
    dup_tokens[0] = "2 2 2:0:0:0:0:0:0"
    dup_snap = RubiksCube3DAdapter._snapshot_from_raw(
        {"state": 1, "gameTime": 20.0, "nativeWin": False, "facesSolved": all_false, "saveLine": "Save: " + ";".join(dup_tokens), "isLock": False, "controllSize": 3}
    )
    assert dup_snap.structural_valid is False and dup_snap.geometry_valid is False
    adp_dup._record_snapshot(dup_snap, step=3)
    assert adp_dup.evaluate_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), action_count=4).healthy is False

    # Out-of-bounds center coordinate (px=99) fails closed
    oob_save = "Save: " + ";".join(
        f"{h} {i} {j}:{99 if (h == 1 and i == 1 and j == 0) else h}:{i}:{j}:0:0:0"
        for h in range(3) for i in range(3) for j in range(3) if not (h == 1 and i == 1 and j == 1)
    )
    assert parse_cube_save(oob_save)["structural_valid"] is False
    adp_oob = RubiksCube3DAdapter(target_cube_size=3)
    adp_oob.record_baseline_transition(make_cube_snap(state=1, aligned=10, solved_faces=0, state_hash="b0"), step=1)
    oob_snap = RubiksCube3DAdapter._snapshot_from_raw(
        {"state": 2, "gameTime": 25.0, "nativeWin": True, "facesSolved": all_true, "saveLine": oob_save, "isLock": False, "controllSize": 3}
    )
    assert adp_oob.evaluate_snapshot(oob_snap, action_count=2).healthy is False

    # Center piece in hollow interior (1,1,1) after progress + menu exit fails closed (lock=False and lock=True)
    interior_save = "Save: " + ";".join(
        f"{h} {i} {j}:{h}:{i}:{1 if (h == 1 and i == 1 and j == 0) else j}:0:0:0"
        for h in range(3) for i in range(3) for j in range(3) if not (h == 1 and i == 1 and j == 1)
    )
    assert parse_cube_save(interior_save)["structural_valid"] is False
    for lock_flag in (False, True):
        adp_int = RubiksCube3DAdapter(target_cube_size=3)
        adp_int.record_baseline_transition(make_cube_snap(state=1, aligned=10, solved_faces=0, state_hash="b0"), step=1)
        adp_int._record_snapshot(make_cube_snap(state=1, aligned=31, solved_faces=0, state_hash="prog_21"), step=2)
        bad_int = RubiksCube3DAdapter._snapshot_from_raw(
            {"state": 1, "gameTime": 20.0, "nativeWin": False, "facesSolved": all_false, "saveLine": interior_save, "isLock": lock_flag, "controllSize": 3}
        )
        adp_int._record_snapshot(bad_int, step=3)
        assert adp_int.evaluate_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), action_count=4).healthy is False


def test_rubiks_probe_loss_latching_and_strict_random_inter() -> None:
    """Probe failure latches ERROR permanently across menu exit; random_inter <= 0 / None
    or missing unlock metadata fail closed even before Win."""
    class _FailProbePage:
        def __init__(self, payload: Any) -> None:
            self._payload = payload

        async def evaluate(self, script: str, arg: Any = None) -> Any:
            if "__RUBIKS_WATCHER_INSTALLED__" in script:
                return None
            if "__RUBIKS_BASELINE_EVENTS__" in script:
                return []
            return self._payload

    adp_boot = RubiksCube3DAdapter(target_cube_size=3)
    asyncio.run(adp_boot.on_after_action(_FailProbePage({"error": "Unity Module not initialized"}), {"step": 1}))  # type: ignore[arg-type]
    assert adp_boot.phase is RubiksPhase.ERROR
    assert adp_boot.evaluate_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), action_count=2).healthy is False

    adp_prog = RubiksCube3DAdapter(target_cube_size=3)
    assert adp_prog.record_baseline_transition(make_cube_snap(state=1, aligned=10, solved_faces=0, state_hash="b0"), step=1)
    adp_prog._record_snapshot(make_cube_snap(state=1, aligned=22, solved_faces=0, state_hash="p12"), step=2)
    assert abs(adp_prog._last_active_partial - 0.125) < 1e-6
    asyncio.run(adp_prog.on_after_action(_FailProbePage(None), {"step": 3}))  # type: ignore[arg-type]
    assert adp_prog.evaluate_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), action_count=4).healthy is False

    adp_null = RubiksCube3DAdapter(target_cube_size=3)
    assert adp_null.evaluate_snapshot(None, action_count=1).healthy is False
    assert adp_null.evaluate_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), action_count=2).healthy is False

    base_good = make_cube_snap(state=1, aligned=10, solved_faces=0, state_hash="b0")
    win_snap = make_cube_snap(state=2, aligned=48, solved_faces=6, win=True, state_hash="win")
    for ov in (
        {"random_inter": 0},
        {"random_inter": -36},
        {"random_inter": None},
        {"saw_post_gaming_unlock": False},
        {"saw_post_gaming_unlock": None},
        {"loading_locked_frames": 0},
        {"loading_locked_frames": None},
    ):
        adp_b = RubiksCube3DAdapter(target_cube_size=3)
        bad_base = CubeSnapshot(**{**base_good.__dict__, **ov})
        assert adp_b.validate_baseline_evidence(bad_base) is not None
        assert adp_b.record_baseline_transition(bad_base, step=1) is False
        adp_b._record_snapshot(win_snap, step=2)
        ev_w = adp_b.evaluate_snapshot(win_snap, action_count=2)
        assert ev_w.healthy is False and ev_w.reward is None, (ov, ev_w)


def test_rubiks_premature_restart_win_and_action_count_invariants() -> None:
    """Premature Gaming snapshot while in MENU fails closed (never 0.3312), restart -> direct Win(2)
    without new-attempt baseline fails closed (never 1.0), and action_count mismatch fails closed."""
    # Premature Gaming(1) snapshot (game_time < 0.075s) while in MENU fails closed instead of reusing old baseline
    adp1 = RubiksCube3DAdapter(target_cube_size=3)
    assert adp1.record_baseline_transition(make_cube_snap(state=1, aligned=10, solved_faces=0, state_hash="b0"), step=1)
    adp1._record_snapshot(make_cube_snap(state=1, aligned=19, solved_faces=0, state_hash="m1"), step=2)
    adp1._record_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), step=3)
    assert adp1.phase is RubiksPhase.MENU
    prem_high = CubeSnapshot(
        **{
            **make_cube_snap(state=1, aligned=42, solved_faces=0, state_hash="prem42").__dict__,
            "game_time": 0.02,
            "controll_size": 3,
            "random_inter": 36,
        }
    )
    ev_prem = adp1.evaluate_snapshot(prem_high, action_count=4)
    assert ev_prem.healthy is False and ev_prem.reward is None, ev_prem

    # Return to menu/UI then jump directly to Win(2) without a new-attempt baseline fails closed
    for ui_state in (0, 3, 4, 5):
        adp2 = RubiksCube3DAdapter(target_cube_size=3)
        assert adp2.record_baseline_transition(make_cube_snap(state=1, aligned=10, solved_faces=0, state_hash="b0"), step=1)
        adp2._record_snapshot(make_cube_snap(state=1, aligned=16, solved_faces=0, state_hash="m1"), step=2)
        adp2._record_snapshot(make_cube_snap(state=ui_state, aligned=0, state_hash=""), step=3)
        ev_jump_win = adp2.evaluate_snapshot(make_cube_snap(state=2, aligned=48, solved_faces=6, win=True, state_hash="win"), action_count=5)
        assert ev_jump_win.healthy is False and ev_jump_win.reward is None, (ui_state, ev_jump_win)
        assert adp2.win_locked is False and adp2.phase is RubiksPhase.ERROR

    # Direct Win(2) with game_time reset (earlier than attempt baseline) also fails closed
    adp2b = RubiksCube3DAdapter(target_cube_size=3)
    assert adp2b.record_baseline_transition(make_cube_snap(state=1, aligned=10, solved_faces=0, state_hash="b0"), step=1)
    adp2b._record_snapshot(make_cube_snap(state=1, aligned=16, solved_faces=0, state_hash="m1"), step=2)
    reset_win = CubeSnapshot(**{**make_cube_snap(state=2, aligned=48, solved_faces=6, win=True, state_hash="win").__dict__, "game_time": 0.25})
    ev_rw = adp2b.evaluate_snapshot(reset_win, action_count=4)
    assert ev_rw.healthy is False and ev_rw.reward is None and adp2b.phase is RubiksPhase.ERROR

    # Action-count consistency: active/Win states with too few MCP actions fail closed
    for bad_ac in (0, 1, -1, True):
        adp3 = RubiksCube3DAdapter(target_cube_size=3)
        assert adp3.record_baseline_transition(make_cube_snap(state=1, aligned=10, solved_faces=0, state_hash="b0"), step=1)
        ev_ac = adp3.evaluate_snapshot(
            make_cube_snap(state=2, aligned=48, solved_faces=6, win=True, state_hash="win"),
            action_count=bad_ac,  # type: ignore[arg-type]
        )
        assert ev_ac.healthy is False and ev_ac.reward is None, (bad_ac, ev_ac)

    # Active Gaming with 0 actions fails closed; Menu with 0 actions (NOP) stays healthy 0.0
    adp3_g = RubiksCube3DAdapter(target_cube_size=3)
    assert adp3_g.record_baseline_transition(make_cube_snap(state=1, aligned=10, solved_faces=0, state_hash="b0"), step=1)
    assert adp3_g.evaluate_snapshot(make_cube_snap(state=1, aligned=10, solved_faces=0, state_hash="b0"), action_count=0).healthy is False
    adp3_nop = RubiksCube3DAdapter(target_cube_size=3)
    ev_nop = adp3_nop.evaluate_snapshot(make_cube_snap(state=0, aligned=0, state_hash=""), action_count=0)
    assert ev_nop.healthy is True and ev_nop.reward == 0.0


def run_all() -> int:
    tests = [
        test_rubiks_win_lock_and_probe_markers,
        test_rubiks_raw_type_validation_and_missing_save_fail_closed,
        test_rubiks_native_geometry_conflicts_and_d2_ocf_allowance,
        test_rubiks_structural_geometry_corruption_and_missing_baseline,
        test_rubiks_probe_loss_latching_and_strict_random_inter,
        test_rubiks_premature_restart_win_and_action_count_invariants,
    ]
    for fn in tests:
        fn()
    return len(tests)


if __name__ == "__main__":
    n = run_all()
    print(f"test_rubiks_evidence_integrity: {n}/{n} passed")
