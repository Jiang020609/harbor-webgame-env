"""Explicit game-phase state machine for Rubik's Cube 3D trials.

Phases:
    BOOT -> MENU -> SCRAMBLING -> PLAYING -> WON
                      ^              |
                      +-- RESTART ---+
    Any phase -> ERROR (absorbing fail-closed state on non-transient evidence corruption)
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from .geometry import CubeSnapshot
from .scoring import compute_active_partial
from .validation import (
    is_transient_mid_rotation,
    min_final_scramble_turn_sec,
    validate_baseline_evidence,
    validate_post_win_snapshot,
    validate_snapshot_evidence,
)


class RubiksPhase(str, Enum):
    BOOT = "BOOT"
    MENU = "MENU"
    SCRAMBLING = "SCRAMBLING"
    PLAYING = "PLAYING"
    WON = "WON"
    ERROR = "ERROR"


class RubiksStateMachine:
    """Single source of truth for Rubik's trial phase, baselines, moves, and fail-closed errors."""

    def __init__(self, target_cube_size: int = 3) -> None:
        self.target_cube_size = target_cube_size
        self.phase: RubiksPhase = RubiksPhase.BOOT

        self.has_entered_gaming = False
        self.baseline_authoritative = False
        self.baseline_rejection_reason: str | None = None
        self.corrupted_evidence_reason: str | None = None
        self.watcher_installed = False
        self.seen_menu_or_loading_since_baseline = False

        self.baseline: CubeSnapshot | None = None
        self.initial_baseline_aligned: int | None = None
        self.initial_baseline_faces: int | None = None

        self.win_locked = False
        self.win_snapshot: CubeSnapshot | None = None

        self.last_active_snap: CubeSnapshot | None = None
        self.last_active_partial: float = 0.0
        self.last_active_metrics: dict[str, Any] = {}

        self.latest: CubeSnapshot | None = None
        self.previous_hash: str | None = None
        self.valid_move_count = 0
        self.total_valid_move_count = 0
        self.restart_count = 0
        self.history: list[dict[str, Any]] = []

    def enter_error(self, reason: str) -> None:
        """Transition into the absorbing ERROR phase and latch the first corruption reason."""
        if self.corrupted_evidence_reason is None:
            self.corrupted_evidence_reason = reason
        self.phase = RubiksPhase.ERROR

    def latch_probe_failure(self, step: int, stage: str, detail: str) -> dict[str, Any]:
        """Record an unrecoverable IL2CPP probe failure and transition to absorbing ERROR."""
        reason = f"corrupted_evidence: {stage}_probe_failed ({detail})"
        self.enter_error(reason)
        entry = {"step": step, "event": f"{stage}_probe_failed", "reason": detail, "phase": self.phase.value}
        self.history.append(entry)
        return entry

    def _set_phase_if_mutable(self, new_phase: RubiksPhase) -> None:
        if self.phase not in (RubiksPhase.ERROR, RubiksPhase.WON):
            self.phase = new_phase

    def _maybe_lock_win(self, snap: CubeSnapshot) -> None:
        """Latch WON permanently once a valid native Win is achieved with valid baseline & moves."""
        if self.win_locked or self.phase == RubiksPhase.ERROR:
            return
        if self.corrupted_evidence_reason is not None or self.baseline_rejection_reason is not None:
            return
        if self.watcher_installed and not self.baseline_authoritative:
            return
        if self.baseline is None or validate_baseline_evidence(self.baseline, target_cube_size=self.target_cube_size) is not None:
            return
        expected_pieces = self.target_cube_size**3 - max(0, self.target_cube_size - 2) ** 3
        if (
            self.phase == RubiksPhase.PLAYING
            and not self.seen_menu_or_loading_since_baseline
            and self.has_entered_gaming
            and self.valid_move_count >= 1
            and snap.game_state == 2
            and snap.native_test_win
            and snap.geometry_valid
            and snap.structural_valid
            and snap.cube_size == self.target_cube_size
            and snap.piece_count == expected_pieces
            and snap.geometry_solved_faces == 6
            and snap.native_solved_face_count == 6
            and validate_snapshot_evidence(snap) is None
        ):
            self.win_locked = True
            self.win_snapshot = snap
            self.phase = RubiksPhase.WON

    def _update_last_active_progress(self, snap: CubeSnapshot) -> None:
        """Track the latest settled Gaming board's partial score so an accidental UI exit
        before timeout preserves verified progress while staying non-exploitable."""
        if validate_snapshot_evidence(snap) is not None:
            return
        if self.baseline is None or validate_baseline_evidence(self.baseline, target_cube_size=self.target_cube_size) is not None:
            return
        partial, extra = compute_active_partial(self, snap)
        self.last_active_snap = snap
        self.last_active_partial = partial
        self.last_active_metrics = extra

    def record_baseline_transition(self, base_snap: CubeSnapshot, step: int) -> bool:
        """Anchor initial or post-restart baseline to the exact post-scramble unlock snapshot."""
        base_err = validate_baseline_evidence(base_snap, target_cube_size=self.target_cube_size)
        if base_err is not None:
            self.baseline_rejection_reason = base_err
            self.history.append(
                {
                    "step": step,
                    "event": "baseline_transition_rejected",
                    "reason": base_err,
                    "phase": self.phase.value,
                    "state": base_snap.game_state_name,
                    "game_time": base_snap.game_time,
                    "is_locked": base_snap.is_locked,
                    "saw_post_gaming_unlock": base_snap.saw_post_gaming_unlock,
                    "loading_locked_frames": base_snap.loading_locked_frames,
                    "random_inter": base_snap.random_inter,
                    "state_hash": base_snap.state_hash,
                }
            )
            return False

        self.baseline_rejection_reason = None
        if not self.has_entered_gaming:
            self.has_entered_gaming = True
            self.baseline_authoritative = True
            self.seen_menu_or_loading_since_baseline = False
            self.baseline = base_snap
            if self.initial_baseline_aligned is None:
                self.initial_baseline_aligned = base_snap.aligned_movable_stickers
                self.initial_baseline_faces = base_snap.geometry_solved_faces
            self.previous_hash = base_snap.state_hash
            self.valid_move_count = 0
            self.latest = base_snap
            self._set_phase_if_mutable(RubiksPhase.PLAYING)
        elif not self.baseline_authoritative:
            self.baseline_authoritative = True
            self.seen_menu_or_loading_since_baseline = False
            self.baseline = base_snap
            if self.restart_count == 0:
                self.initial_baseline_aligned = base_snap.aligned_movable_stickers
                self.initial_baseline_faces = base_snap.geometry_solved_faces
            if (
                self.latest is not None
                and self.latest.game_state in (1, 2)
                and self.latest.geometry_valid
                and self.latest.state_hash
                and self.latest.state_hash != base_snap.state_hash
                and self.latest.game_time > base_snap.game_time + 0.05
            ):
                if self.valid_move_count < 1:
                    self.valid_move_count = 1
                    self.total_valid_move_count = max(self.total_valid_move_count, 1)
                self.previous_hash = self.latest.state_hash
            else:
                self.valid_move_count = 0
                self.previous_hash = base_snap.state_hash
                self.latest = base_snap
            self._set_phase_if_mutable(RubiksPhase.PLAYING)
        else:
            if (
                not self.seen_menu_or_loading_since_baseline
                and self.baseline is not None
                and base_snap.state_hash == self.baseline.state_hash
                and base_snap.game_time <= self.baseline.game_time + 0.5
            ):
                return True
            self.restart_count += 1
            self.seen_menu_or_loading_since_baseline = False
            self.baseline = base_snap
            self.previous_hash = base_snap.state_hash
            self.valid_move_count = 0
            self.last_active_snap = None
            self.last_active_partial = 0.0
            self.last_active_metrics = {}
            self.latest = base_snap
            self._set_phase_if_mutable(RubiksPhase.PLAYING)

        if (
            self.has_entered_gaming
            and self.latest is not None
            and self.latest.game_state == 1
            and not self.latest.is_locked
            and self.latest.geometry_valid
        ):
            self._update_last_active_progress(self.latest)

        self.history.append(
            {
                "step": step,
                "event": "baseline_transition",
                "phase": self.phase.value,
                "state": base_snap.game_state_name,
                "game_time": base_snap.game_time,
                "cube_size": base_snap.cube_size,
                "piece_count": base_snap.piece_count,
                "native_test_win": base_snap.native_test_win,
                "native_solved_faces": base_snap.native_solved_face_count,
                "aligned_movable": base_snap.aligned_movable_stickers,
                "total_movable": base_snap.total_movable_stickers,
                "geometry_solved_faces": base_snap.geometry_solved_faces,
                "geometry_valid": base_snap.geometry_valid,
                "is_locked": base_snap.is_locked,
                "saw_post_gaming_unlock": base_snap.saw_post_gaming_unlock,
                "loading_locked_frames": base_snap.loading_locked_frames,
                "random_inter": base_snap.random_inter,
                "valid_move_count": self.valid_move_count,
                "state_hash": base_snap.state_hash,
            }
        )
        return True

    def transition(self, snap: CubeSnapshot, step: int) -> str | None:
        """Validate a snapshot and apply the explicit phase transition.

        Returns the evidence error string if `snap` failed validation, or None if valid.
        """
        prev = self.latest
        ev_err = validate_snapshot_evidence(snap)
        if ev_err is not None:
            if not is_transient_mid_rotation(snap):
                if not (self.win_locked and snap.game_state == 2 and validate_post_win_snapshot(snap) is None):
                    self.enter_error(ev_err)
            self.history.append(
                {
                    "step": step,
                    "phase": self.phase.value,
                    "state": snap.game_state_name,
                    "game_time": snap.game_time,
                    "cube_size": snap.cube_size,
                    "piece_count": snap.piece_count,
                    "native_test_win": snap.native_test_win,
                    "native_solved_faces": snap.native_solved_face_count,
                    "aligned_movable": snap.aligned_movable_stickers,
                    "total_movable": snap.total_movable_stickers,
                    "geometry_solved_faces": snap.geometry_solved_faces,
                    "geometry_valid": snap.geometry_valid,
                    "is_locked": snap.is_locked,
                    "valid_move_count": self.valid_move_count,
                    "state_hash": snap.state_hash,
                    "evidence_error": ev_err,
                }
            )
            return ev_err

        if snap.game_state in (0, 3, 4, 5):
            if self.has_entered_gaming:
                self.seen_menu_or_loading_since_baseline = True
            self.latest = snap
            self._set_phase_if_mutable(RubiksPhase.SCRAMBLING if snap.game_state == 3 else RubiksPhase.MENU)
        elif snap.game_state == 1 and not snap.is_locked and snap.piece_count > 0 and snap.geometry_valid and snap.state_hash:
            premature_live_probe = (
                snap.random_inter is not None
                and snap.random_inter > 0
                and snap.game_time < min_final_scramble_turn_sec(snap.cube_size, target_cube_size=self.target_cube_size)
            )
            if not premature_live_probe:
                game_time_reset = (
                    prev is not None
                    and prev.game_state == 1
                    and snap.game_time + 0.1 < prev.game_time
                )
                if not self.has_entered_gaming:
                    self.has_entered_gaming = True
                    self.baseline = snap
                    if self.initial_baseline_aligned is None:
                        self.initial_baseline_aligned = snap.aligned_movable_stickers
                        self.initial_baseline_faces = snap.geometry_solved_faces
                    self.previous_hash = snap.state_hash
                    self.valid_move_count = 0
                elif (
                    (prev is not None and prev.game_state in (0, 3, 4, 5))
                    or self.seen_menu_or_loading_since_baseline
                    or game_time_reset
                ):
                    self.restart_count += 1
                    self.baseline_authoritative = False
                    self.seen_menu_or_loading_since_baseline = False
                    self.baseline = snap
                    self.previous_hash = snap.state_hash
                    self.valid_move_count = 0
                    self.last_active_snap = None
                    self.last_active_partial = 0.0
                    self.last_active_metrics = {}
                elif self.previous_hash and snap.state_hash != self.previous_hash:
                    self.valid_move_count += 1
                    self.total_valid_move_count += 1
                    self.previous_hash = snap.state_hash
                self.latest = snap
                self._set_phase_if_mutable(RubiksPhase.PLAYING)
                self._update_last_active_progress(snap)
        elif snap.game_state == 2 and not snap.is_locked and snap.piece_count > 0 and snap.geometry_valid and snap.state_hash:
            if not self.win_locked:
                win_without_active_attempt = (
                    not self.has_entered_gaming
                    or self.baseline is None
                    or self.phase != RubiksPhase.PLAYING
                    or self.seen_menu_or_loading_since_baseline
                    or (prev is not None and prev.game_state in (0, 3, 4, 5))
                    or (snap.game_time + 0.1 < self.baseline.game_time)
                    or (prev is not None and prev.game_state in (1, 2) and snap.game_time + 0.1 < prev.game_time)
                )
                if win_without_active_attempt:
                    err = "corrupted_evidence: Win(2) reached after menu/restart without active playing baseline"
                    self.enter_error(err)
                    self.history.append(
                        {
                            "step": step,
                            "phase": self.phase.value,
                            "state": snap.game_state_name,
                            "game_time": snap.game_time,
                            "valid_move_count": self.valid_move_count,
                            "state_hash": snap.state_hash,
                            "evidence_error": err,
                        }
                    )
                    return err
            if self.previous_hash and snap.state_hash != self.previous_hash:
                self.valid_move_count += 1
                self.total_valid_move_count += 1
                self.previous_hash = snap.state_hash
            self.latest = snap
            self._maybe_lock_win(snap)

        self.history.append(
            {
                "step": step,
                "phase": self.phase.value,
                "state": snap.game_state_name,
                "game_time": snap.game_time,
                "cube_size": snap.cube_size,
                "piece_count": snap.piece_count,
                "native_test_win": snap.native_test_win,
                "native_solved_faces": snap.native_solved_face_count,
                "aligned_movable": snap.aligned_movable_stickers,
                "total_movable": snap.total_movable_stickers,
                "geometry_solved_faces": snap.geometry_solved_faces,
                "geometry_valid": snap.geometry_valid,
                "is_locked": snap.is_locked,
                "valid_move_count": self.valid_move_count,
                "state_hash": snap.state_hash,
            }
        )
        return None
