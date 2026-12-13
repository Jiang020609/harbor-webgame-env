"""Pure deterministic scoring functions for Rubik's Cube 3D."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..base import EvaluationResult
from .geometry import CubeSnapshot

if TYPE_CHECKING:
    from .state import RubiksStateMachine


def compute_active_partial(sm: RubiksStateMachine, snap: CubeSnapshot) -> tuple[float, dict[str, Any]]:
    """Compute fixed-denominator clamped partial score for an active Gaming snapshot."""
    expected_pieces = sm.target_cube_size**3 - max(0, sm.target_cube_size - 2) ** 3
    if (
        not sm.has_entered_gaming
        or sm.baseline is None
        or sm.valid_move_count < 1
        or snap.cube_size != sm.target_cube_size
        or snap.piece_count != expected_pieces
        or not snap.geometry_valid
    ):
        return 0.0, {}
    base_aligned = sm.baseline.aligned_movable_stickers
    base_faces = sm.baseline.geometry_solved_faces
    if sm.restart_count > 0:
        if sm.initial_baseline_aligned is not None:
            base_aligned = max(base_aligned, sm.initial_baseline_aligned)
        if sm.initial_baseline_faces is not None:
            base_faces = max(base_faces, sm.initial_baseline_faces)
    total_m = max(1, snap.total_movable_stickers)
    raw_delta_s = (snap.aligned_movable_stickers - base_aligned) / float(total_m)
    raw_delta_f = (snap.geometry_solved_faces - base_faces) / 6.0
    extra = {
        "effective_baseline_aligned_movable": base_aligned,
        "effective_baseline_solved_faces": base_faces,
        "delta_sticker_ratio": round(raw_delta_s, 4),
        "delta_face_ratio": round(raw_delta_f, 4),
    }
    combined = 0.50 * raw_delta_s + 0.40 * raw_delta_f
    if combined <= 0.0:
        return 0.0, extra
    return round(min(0.8999, combined), 4), extra


def compute_rubiks_score(sm: RubiksStateMachine, snap: CubeSnapshot) -> tuple[float, str, dict[str, Any]]:
    """Deterministic, baseline-anchored objective scoring function in [0.0, 1.0]."""
    metrics: dict[str, Any] = {
        "phase": sm.phase.value,
        "final_game_state": snap.game_state_name,
        "final_game_time_sec": snap.game_time,
        "target_cube_size": sm.target_cube_size,
        "actual_cube_size": snap.cube_size,
        "piece_count": snap.piece_count,
        "has_entered_gaming": sm.has_entered_gaming,
        "valid_move_count": sm.valid_move_count,
        "total_valid_move_count": sm.total_valid_move_count,
        "restart_count": sm.restart_count,
        "win_locked": sm.win_locked,
        "native_test_win": snap.native_test_win,
        "native_solved_faces": snap.native_solved_face_count,
        "native_faces_detail": snap.native_faces_solved,
        "aligned_movable_stickers": snap.aligned_movable_stickers,
        "total_movable_stickers": snap.total_movable_stickers,
        "geometry_solved_faces": snap.geometry_solved_faces,
        "geometry_valid": snap.geometry_valid,
        "baseline_aligned_movable": sm.baseline.aligned_movable_stickers if sm.baseline else None,
        "baseline_solved_faces": sm.baseline.geometry_solved_faces if sm.baseline else None,
        "baseline_game_time_sec": sm.baseline.game_time if sm.baseline else None,
        "baseline_engine_unlocked": (not sm.baseline.is_locked) if sm.baseline else None,
        "baseline_saw_post_gaming_unlock": sm.baseline.saw_post_gaming_unlock if sm.baseline else None,
        "baseline_loading_locked_frames": sm.baseline.loading_locked_frames if sm.baseline else None,
        "baseline_scramble_turns_expected": sm.baseline.random_inter if sm.baseline else None,
        "baseline_state_hash": sm.baseline.state_hash if sm.baseline else None,
        "initial_baseline_aligned_movable": sm.initial_baseline_aligned,
    }

    expected_pieces = sm.target_cube_size**3 - max(0, sm.target_cube_size - 2) ** 3

    # Gate 4: Full solve check (native Creator.state == Win (2) and CubeRubik.TestWin() == True)
    if (
        sm.has_entered_gaming
        and sm.valid_move_count >= 1
        and snap.game_state == 2
        and snap.native_test_win
        and snap.native_solved_face_count == 6
        and snap.cube_size == sm.target_cube_size
        and snap.piece_count == expected_pieces
    ):
        return 1.0, "solved_native_win", metrics

    # Latched Win: once a valid native Win is achieved, post-solve UI clicks cannot erase 1.0
    if sm.win_locked:
        return 1.0, "solved_native_win_locked", metrics

    # Gate 1: Must have entered Gaming (preserve verified active progress on accidental UI exit)
    if not sm.has_entered_gaming or snap.game_state not in (1, 2):
        if sm.has_entered_gaming and sm.last_active_partial > 0.0 and sm.last_active_snap is not None:
            metrics.update(sm.last_active_metrics)
            metrics["preserved_from_active_game"] = True
            metrics["preserved_aligned_movable"] = sm.last_active_snap.aligned_movable_stickers
            metrics["preserved_solved_faces"] = sm.last_active_snap.geometry_solved_faces
            return sm.last_active_partial, "partial_progress_preserved_after_ui_exit", metrics
        return 0.0, f"not_in_active_game (state={snap.game_state_name})", metrics

    # Gate 2: Cube size must match required benchmark difficulty (default 3x3x3)
    if snap.cube_size != sm.target_cube_size or snap.piece_count != expected_pieces:
        return (
            0.0,
            f"wrong_cube_size (expected {sm.target_cube_size}x{sm.target_cube_size}, got {snap.cube_size})",
            metrics,
        )

    # Gate 3: Zero valid cube-piece mutations -> strict 0.0 baseline
    if sm.valid_move_count < 1:
        return 0.0, "zero_valid_cube_moves", metrics

    # Gate 5: Fixed-capacity-denominator partial progress with restart floor
    partial, extra = compute_active_partial(sm, snap)
    metrics.update(extra)
    if partial <= 0.0:
        return 0.0, "no_net_progress_over_baseline", metrics
    return partial, "partial_progress_above_baseline", metrics


def build_locked_settlement_result(
    sm: RubiksStateMachine,
    snap: CubeSnapshot,
    *,
    action_count: int,
    watcher_pending: bool,
) -> EvaluationResult:
    """Build a healthy timeout-settlement EvaluationResult when Controll.isLock is still active."""
    preserved = sm.last_active_partial if sm.last_active_partial > 0.0 else 0.0
    metrics: dict[str, Any] = {
        "phase": sm.phase.value,
        "action_count": action_count,
        "final_game_state": snap.game_state_name,
        "final_game_time_sec": snap.game_time,
        "target_cube_size": sm.target_cube_size,
        "actual_cube_size": snap.cube_size,
        "piece_count": snap.piece_count,
        "has_entered_gaming": sm.has_entered_gaming,
        "valid_move_count": sm.valid_move_count,
        "total_valid_move_count": sm.total_valid_move_count,
        "restart_count": sm.restart_count,
        "is_locked": snap.is_locked,
        "watcher_pending": watcher_pending,
    }
    if preserved > 0.0 and sm.last_active_snap is not None:
        metrics.update(sm.last_active_metrics)
        metrics["preserved_from_active_game"] = True
        metrics["preserved_aligned_movable"] = sm.last_active_snap.aligned_movable_stickers
        metrics["preserved_solved_faces"] = sm.last_active_snap.geometry_solved_faces
    return EvaluationResult(
        healthy=True,
        reward=preserved,
        reason="restart_in_progress" if not sm.baseline_authoritative else "rotation_in_progress_at_timeout",
        metrics=metrics,
    )
