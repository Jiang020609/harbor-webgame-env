"""Read-only Unity IL2CPP verifier adapter for Y8 Rubik's Cube 3D.

All evaluation paths pass through one pipeline:
    probe -> validate -> state transition -> score -> EvaluationResult
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...verification.settlement import settle_until_virtual_deadline
from ..base import EvaluationResult, GameTelemetryAdapter
from .geometry import CubeSnapshot
from .probe import (
    apply_dev_fixture as _apply_dev_fixture_js,
    drain_baseline_events,
    install_baseline_watcher,
    is_watcher_pending,
    probe_cfg,
    probe_raw_state,
    snapshot_from_raw,
    wait_until_ready as _wait_until_ready_js,
)
from .scoring import build_locked_settlement_result, compute_rubiks_score
from .state import RubiksPhase, RubiksStateMachine
from .validation import (
    is_transient_mid_rotation,
    min_final_scramble_turn_sec,
    validate_baseline_evidence,
    validate_post_win_snapshot,
    validate_snapshot_evidence,
)

if TYPE_CHECKING:
    from playwright.async_api import Page

# Legacy adapter attribute names mapped to their RubiksStateMachine fields.
_SM_ATTR_MAP: dict[str, str] = {
    "has_entered_gaming": "has_entered_gaming",
    "_baseline_authoritative": "baseline_authoritative",
    "_baseline_rejection_reason": "baseline_rejection_reason",
    "_corrupted_evidence_reason": "corrupted_evidence_reason",
    "_watcher_installed": "watcher_installed",
    "_seen_menu_or_loading_since_baseline": "seen_menu_or_loading_since_baseline",
    "baseline": "baseline",
    "initial_baseline_aligned": "initial_baseline_aligned",
    "initial_baseline_faces": "initial_baseline_faces",
    "win_locked": "win_locked",
    "win_snapshot": "win_snapshot",
    "_last_active_snap": "last_active_snap",
    "_last_active_partial": "last_active_partial",
    "_last_active_metrics": "last_active_metrics",
    "latest": "latest",
    "previous_hash": "previous_hash",
    "valid_move_count": "valid_move_count",
    "total_valid_move_count": "total_valid_move_count",
    "restart_count": "restart_count",
    "history": "history",
}


class RubiksCube3DAdapter(GameTelemetryAdapter):
    """Read-only Unity runtime telemetry and baseline-anchored scorer for Rubik's Cube 3D."""

    name = "rubiks_3d"

    def __init__(self, target_cube_size: int = 3, dev_scramble_steps: int | None = None) -> None:
        object.__setattr__(self, "target_cube_size", target_cube_size)
        object.__setattr__(self, "dev_scramble_steps", dev_scramble_steps)
        object.__setattr__(self, "sm", RubiksStateMachine(target_cube_size=target_cube_size))
        object.__setattr__(self, "_last_probe_error", None)

    @property
    def phase(self) -> RubiksPhase:
        return self.sm.phase

    def __getattr__(self, name: str) -> Any:
        sm_field = _SM_ATTR_MAP.get(name)
        if sm_field is not None:
            return getattr(self.sm, sm_field)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def __setattr__(self, name: str, value: Any) -> None:
        sm_field = _SM_ATTR_MAP.get(name)
        if sm_field is not None:
            if name == "_corrupted_evidence_reason":
                if value is not None:
                    self.sm.enter_error(value)
                else:
                    self.sm.corrupted_evidence_reason = None
                return
            setattr(self.sm, sm_field, value)
            if name == "win_locked" and value and self.sm.phase != RubiksPhase.ERROR:
                self.sm.phase = RubiksPhase.WON
            return
        object.__setattr__(self, name, value)

    def _fail(self, reason: str, action_count: int, **extra: Any) -> EvaluationResult:
        metrics: dict[str, Any] = {"action_count": action_count, "phase": self.sm.phase.value, **extra}
        return EvaluationResult(healthy=False, reward=None, reason=reason, metrics=metrics)

    @staticmethod
    def _snapshot_from_raw(raw: dict[str, Any]) -> CubeSnapshot:
        return snapshot_from_raw(raw)

    def _probe_cfg(self) -> dict[str, Any]:
        return probe_cfg(self.target_cube_size)

    def validate_snapshot_evidence(
        self,
        snap: CubeSnapshot,
        *,
        allow_locked: bool = False,
        allow_post_win_twist: bool = False,
    ) -> str | None:
        return validate_snapshot_evidence(
            snap,
            allow_locked=allow_locked,
            allow_post_win_twist=allow_post_win_twist,
        )

    def validate_baseline_evidence(self, base: CubeSnapshot) -> str | None:
        return validate_baseline_evidence(base, target_cube_size=self.target_cube_size)

    def record_baseline_transition(self, base_snap: CubeSnapshot, step: int) -> bool:
        return self.sm.record_baseline_transition(base_snap, step=step)

    def _record_snapshot(self, snap: CubeSnapshot, step: int) -> None:
        self.sm.transition(snap, step=step)

    def compute_score(self, snap: CubeSnapshot) -> tuple[float, str, dict[str, Any]]:
        return compute_rubiks_score(self.sm, snap)

    def _validate_action_count(self, action_count: int, *, active_or_win: bool, is_win: bool) -> str | None:
        if isinstance(action_count, bool) or not isinstance(action_count, int) or action_count < 0:
            return f"corrupted_evidence: invalid action_count={action_count!r}"
        if active_or_win or self.sm.has_entered_gaming or self.sm.win_locked:
            min_required = 1 + self.sm.total_valid_move_count
            if is_win or self.sm.win_locked:
                min_required = max(2, min_required)
            if action_count < min_required:
                return (
                    f"corrupted_evidence: action_count={action_count} < minimum {min_required} "
                    f"required for active game/moves (total_valid_move_count={self.sm.total_valid_move_count})"
                )
        return None

    def _check_baseline_invariants(self, snap: CubeSnapshot, action_count: int) -> EvaluationResult | None:
        if snap.game_state in (1, 2):
            if self.sm.watcher_installed and not self.sm.baseline_authoritative:
                return self._fail(
                    "missing_baseline_transition_evidence: entered active game without authoritative "
                    "post-scramble unlock baseline",
                    action_count,
                    final_game_state=snap.game_state_name,
                )
            if not self.sm.has_entered_gaming or self.sm.baseline is None:
                return self._fail(
                    "corrupted_evidence: active game state without valid baseline snapshot",
                    action_count,
                    final_game_state=snap.game_state_name,
                    final_game_time_sec=snap.game_time,
                )
            base_err = self.validate_baseline_evidence(self.sm.baseline)
            if base_err is not None:
                return self._fail(
                    base_err,
                    action_count,
                    final_game_state=snap.game_state_name,
                    baseline_game_time_sec=self.sm.baseline.game_time,
                )
            return None

        if self.sm.has_entered_gaming:
            if self.sm.baseline is None:
                return self._fail(
                    "corrupted_evidence: missing baseline snapshot after entering active game",
                    action_count,
                    final_game_state=snap.game_state_name,
                )
            base_err = self.validate_baseline_evidence(self.sm.baseline)
            if base_err is not None:
                return self._fail(base_err, action_count, final_game_state=snap.game_state_name)
        if self.sm.last_active_snap is not None:
            last_err = validate_snapshot_evidence(self.sm.last_active_snap)
            if last_err is not None:
                return self._fail(
                    f"corrupted_preserved_evidence: {last_err}",
                    action_count,
                    final_game_state=snap.game_state_name,
                )
        return None

    async def wait_until_ready(self, page: Page, timeout_ms: int = 45000) -> None:
        await _wait_until_ready_js(page, timeout_ms=timeout_ms)

    async def _install_baseline_watcher(self, page: Page) -> None:
        self.sm.watcher_installed = True
        await install_baseline_watcher(page, self._probe_cfg())

    async def _drain_baseline_transitions(self, page: Page, step: int) -> None:
        for ev in await drain_baseline_events(page):
            if not isinstance(ev, dict):
                self.sm.enter_error("corrupted_evidence: malformed non-dict baseline watcher event")
                continue
            if ev.get("error"):
                self.sm.enter_error(f"corrupted_evidence: baseline watcher error ({ev.get('error')})")
                continue
            self.sm.record_baseline_transition(snapshot_from_raw(ev), step=step)

    async def _probe_raw(self, page: Page) -> CubeSnapshot | None:
        snap, err = await probe_raw_state(page, self._probe_cfg())
        self._last_probe_error = err
        return snap

    async def on_boot_complete(self, page: Page) -> dict[str, Any]:
        await self._install_baseline_watcher(page)
        await self._drain_baseline_transitions(page, step=0)
        snap = await self._probe_raw(page)
        if snap is not None:
            self.sm.transition(snap, step=0)
            return self.sm.history[-1]
        return self.sm.latch_probe_failure(step=0, stage="boot", detail=self._last_probe_error or "null_snapshot")

    async def on_after_action(self, page: Page, action_record: dict[str, Any]) -> dict[str, Any]:
        step = int(action_record.get("step", 0))
        await self._install_baseline_watcher(page)
        await self._drain_baseline_transitions(page, step=step)
        snap = await self._probe_raw(page)
        if snap is not None:
            self.sm.transition(snap, step=step)
            return self.sm.history[-1]
        return self.sm.latch_probe_failure(
            step=step, stage="after_action", detail=self._last_probe_error or "null_snapshot"
        )

    def progress_hud_hint(self) -> str:
        s = self.sm.latest
        if s is None:
            return "STATE: INIT"
        if s.game_state == 0:
            return "STATE: MENU"
        if s.game_state == 3:
            return "STATE: SCRAMBLING"
        if s.game_state == 2:
            return f"STATE: SOLVED! ({s.cube_size}x{s.cube_size})"
        return (
            f"STATE: PLAY {s.cube_size}x{s.cube_size} | "
            f"MOVES: {self.sm.valid_move_count} | "
            f"ALIGN: {s.aligned_movable_stickers}/{s.total_movable_stickers} | "
            f"FACES: {s.geometry_solved_faces}/6"
        )

    def _evaluate_latched_win(self, snap: CubeSnapshot, action_count: int) -> EvaluationResult:
        assert self.sm.win_snapshot is not None
        if self.sm.baseline_rejection_reason is not None:
            return self._fail(self.sm.baseline_rejection_reason, action_count, final_game_state=snap.game_state_name)
        if self.sm.watcher_installed and not self.sm.baseline_authoritative:
            return self._fail(
                "missing_baseline_transition_evidence: entered active game without authoritative "
                "post-scramble unlock baseline",
                action_count,
                final_game_state=snap.game_state_name,
            )
        if self.sm.baseline is None or self.validate_baseline_evidence(self.sm.baseline) is not None:
            return self._fail(
                "corrupted_evidence: win_locked without valid baseline snapshot",
                action_count,
                final_game_state=snap.game_state_name,
            )
        post_err = validate_post_win_snapshot(snap)
        if post_err is not None:
            self.sm.enter_error(post_err)
            return self._fail(post_err, action_count, final_game_state=snap.game_state_name)
        win_err = validate_snapshot_evidence(self.sm.win_snapshot)
        if win_err is not None:
            self.sm.enter_error(f"corrupted_win_evidence: {win_err}")
            return self._fail(f"corrupted_win_evidence: {win_err}", action_count)
        ac_err = self._validate_action_count(action_count, active_or_win=True, is_win=True)
        if ac_err is not None:
            return self._fail(ac_err, action_count, final_game_state=snap.game_state_name)

        reward, _, metrics = compute_rubiks_score(self.sm, self.sm.win_snapshot)
        metrics["post_win_final_state"] = snap.game_state_name
        reason = (
            "solved_native_win"
            if (snap.game_state == 2 and snap.native_test_win and snap.native_solved_face_count == 6)
            else "solved_native_win_locked"
        )
        return EvaluationResult(healthy=True, reward=reward, reason=reason, metrics=metrics)

    def evaluate_snapshot(
        self,
        snap: CubeSnapshot | None,
        *,
        runtime_healthy: bool = True,
        crash_reason: str | None = None,
        action_count: int = 0,
    ) -> EvaluationResult:
        """Single evaluation pipeline: validate -> transition -> verify invariants -> score."""
        if not runtime_healthy:
            return self._fail(f"Runtime unhealthy: {crash_reason}", action_count)
        if isinstance(action_count, bool) or not isinstance(action_count, int) or action_count < 0:
            return self._fail(f"corrupted_evidence: invalid action_count={action_count!r}", action_count)
        if snap is None:
            detail = self._last_probe_error or "null_snapshot"
            self.sm.enter_error(f"Failed to read Unity IL2CPP runtime state ({detail})")
            return self._fail(
                self.sm.corrupted_evidence_reason or f"Failed to read Unity IL2CPP runtime state ({detail})",
                action_count,
            )
        if self.sm.phase == RubiksPhase.ERROR or self.sm.corrupted_evidence_reason is not None:
            return self._fail(
                self.sm.corrupted_evidence_reason or "corrupted_evidence: state machine in ERROR phase",
                action_count,
                final_game_state=snap.game_state_name,
            )
        if self.sm.win_locked and self.sm.win_snapshot is not None:
            return self._evaluate_latched_win(snap, action_count)

        evidence_err = validate_snapshot_evidence(snap)
        if evidence_err is not None:
            if not is_transient_mid_rotation(snap):
                self.sm.enter_error(evidence_err)
            return self._fail(
                evidence_err,
                action_count,
                final_game_state=snap.game_state_name,
                actual_cube_size=snap.cube_size,
                piece_count=snap.piece_count,
                geometry_valid=snap.geometry_valid,
            )

        if snap.game_state in (1, 2):
            min_turn_sec = min_final_scramble_turn_sec(snap.cube_size, target_cube_size=self.target_cube_size)
            if snap.game_time < min_turn_sec:
                return self._fail(
                    f"corrupted_evidence: premature active state={snap.game_state_name} "
                    f"game_time={snap.game_time:.3f}s < final scramble turn lower bound {min_turn_sec:.3f}s",
                    action_count,
                    final_game_state=snap.game_state_name,
                    final_game_time_sec=snap.game_time,
                )

        self.sm.transition(snap, step=action_count)
        if self.sm.phase == RubiksPhase.ERROR or self.sm.corrupted_evidence_reason is not None:
            return self._fail(
                self.sm.corrupted_evidence_reason or "corrupted_evidence: state machine in ERROR phase",
                action_count,
                final_game_state=snap.game_state_name,
            )
        if self.sm.baseline_rejection_reason is not None:
            return self._fail(self.sm.baseline_rejection_reason, action_count, final_game_state=snap.game_state_name)

        if snap.game_state == 1 and self.sm.phase != RubiksPhase.PLAYING:
            return self._fail(
                f"corrupted_evidence: Gaming(1) snapshot rejected while state machine phase={self.sm.phase.value}",
                action_count,
                final_game_state=snap.game_state_name,
            )
        if snap.game_state == 2 and self.sm.phase not in (RubiksPhase.PLAYING, RubiksPhase.WON):
            return self._fail(
                f"corrupted_evidence: Win(2) snapshot rejected while state machine phase={self.sm.phase.value}",
                action_count,
                final_game_state=snap.game_state_name,
            )

        inv_err = self._check_baseline_invariants(snap, action_count)
        if inv_err is not None:
            return inv_err

        ac_err = self._validate_action_count(
            action_count, active_or_win=(snap.game_state in (1, 2)), is_win=(snap.game_state == 2)
        )
        if ac_err is not None:
            return self._fail(ac_err, action_count, final_game_state=snap.game_state_name)

        reward, reason, metrics = compute_rubiks_score(self.sm, snap)
        return EvaluationResult(healthy=True, reward=reward, reason=reason, metrics=metrics)

    async def evaluate(
        self,
        page: Page,
        runtime_healthy: bool,
        crash_reason: str | None,
        action_count: int,
    ) -> EvaluationResult:
        """Probe live Unity memory, settle active rotations by virtual time, then score."""
        if not runtime_healthy:
            return self._fail(f"Runtime unhealthy: {crash_reason}", action_count)
        await self._install_baseline_watcher(page)
        await self._drain_baseline_transitions(page, step=action_count)
        snap = await self._probe_raw(page)
        if snap is None:
            self.sm.latch_probe_failure(
                step=action_count, stage="evaluate", detail=self._last_probe_error or "null_snapshot"
            )

        watcher_pending = await is_watcher_pending(page)
        need_settle = (
            snap is not None
            and snap.game_state in (1, 2)
            and snap.piece_count > 0
            and (not snap.geometry_valid or snap.is_locked or watcher_pending or not self.sm.baseline_authoritative)
        )
        if need_settle:
            async def _poll_settled() -> bool:
                nonlocal snap, watcher_pending
                await self._drain_baseline_transitions(page, step=action_count)
                snap = await self._probe_raw(page)
                watcher_pending = await is_watcher_pending(page)
                if snap is None:
                    self.sm.latch_probe_failure(
                        step=action_count, stage="evaluate_settle", detail=self._last_probe_error or "null_snapshot"
                    )
                    return True
                return snap.game_state not in (1, 2) or (
                    snap.geometry_valid
                    and not snap.is_locked
                    and not watcher_pending
                    and self.sm.baseline_authoritative
                )

            await settle_until_virtual_deadline(
                page, _poll_settled, target_virtual_ms=8000.0, wall_cap_sec=25.0, poll_interval_sec=0.15
            )

        if self.sm.phase == RubiksPhase.ERROR or self.sm.corrupted_evidence_reason is not None:
            return self._fail(
                self.sm.corrupted_evidence_reason or "corrupted_evidence: state machine in ERROR phase",
                action_count,
            )
        if self.sm.win_locked and self.sm.win_snapshot is not None:
            return self.evaluate_snapshot(
                snap, runtime_healthy=runtime_healthy, crash_reason=crash_reason, action_count=action_count
            )

        if (
            snap is not None
            and snap.game_state in (1, 2)
            and snap.is_locked
            and self.sm.baseline_rejection_reason is None
            and validate_snapshot_evidence(snap, allow_locked=True) is None
        ):
            if self.sm.last_active_snap is not None:
                last_err = validate_snapshot_evidence(self.sm.last_active_snap)
                if last_err is not None:
                    return self._fail(f"corrupted_preserved_evidence: {last_err}", action_count)
            if self.sm.has_entered_gaming and self.sm.baseline is not None:
                base_err = self.validate_baseline_evidence(self.sm.baseline)
                if base_err is not None:
                    return self._fail(base_err, action_count)
            ac_err = self._validate_action_count(action_count, active_or_win=True, is_win=(snap.game_state == 2))
            if ac_err is not None:
                return self._fail(ac_err, action_count)
            return build_locked_settlement_result(
                self.sm, snap, action_count=action_count, watcher_pending=watcher_pending
            )

        if (
            snap is not None
            and snap.game_state in (1, 2)
            and self.sm.watcher_installed
            and not self.sm.baseline_authoritative
        ):
            detail = f" ({self.sm.baseline_rejection_reason})" if self.sm.baseline_rejection_reason else ""
            return self._fail(
                f"missing_baseline_transition_evidence: entered active game without authoritative "
                f"post-scramble unlock baseline{detail}",
                action_count,
                final_game_state=snap.game_state_name,
            )

        return self.evaluate_snapshot(
            snap, runtime_healthy=runtime_healthy, crash_reason=crash_reason, action_count=action_count
        )

    def export_telemetry(self) -> dict[str, Any]:
        b = self.sm.baseline
        return {
            "adapter": self.name,
            "phase": self.sm.phase.value,
            "target_cube_size": self.target_cube_size,
            "has_entered_gaming": self.sm.has_entered_gaming,
            "valid_move_count": self.sm.valid_move_count,
            "total_valid_move_count": self.sm.total_valid_move_count,
            "restart_count": self.sm.restart_count,
            "baseline": (
                {
                    "cube_size": b.cube_size,
                    "game_time": b.game_time,
                    "is_locked": b.is_locked,
                    "saw_post_gaming_unlock": b.saw_post_gaming_unlock,
                    "loading_locked_frames": b.loading_locked_frames,
                    "random_inter": b.random_inter,
                    "aligned_movable_stickers": b.aligned_movable_stickers,
                    "native_solved_face_count": b.native_solved_face_count,
                    "state_hash": b.state_hash,
                }
                if b
                else None
            ),
            "history": self.sm.history,
        }

    async def apply_dev_fixture(self, page: Page, fixture: dict[str, Any]) -> dict[str, Any]:
        mode = str(fixture.get("mode", ""))
        res = await _apply_dev_fixture_js(page, self.target_cube_size, fixture)
        if mode in ("restore_saved_cube", "set_gaming_state"):
            snap = await self._probe_raw(page)
            if snap is not None:
                if mode == "restore_saved_cube" and not self.sm.has_entered_gaming:
                    self.sm.has_entered_gaming = True
                self.sm.latest = snap
                self.sm.previous_hash = snap.state_hash
        return res
