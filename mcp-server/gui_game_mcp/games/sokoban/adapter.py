"""Read-only programmatic Verifier adapter for Bonus 2: 2D HTML5 Canvas Sokoban.

Enforces the single verifier pipeline:
    probe -> validate_sokoban_evidence -> compute_sokoban_score -> EvaluationResult
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..base import EvaluationResult, GameTelemetryAdapter
from .geometry import is_sokoban_solvable
from .validation import ValidatedSokobanState, validate_sokoban_evidence

if TYPE_CHECKING:
    from playwright.async_api import Page


def compute_sokoban_score(st: ValidatedSokobanState) -> EvaluationResult:
    """Pure scoring function operating exclusively on pre-validated Sokoban state."""
    active_level_deadlocked = False
    if st.started and not st.all_cleared and st.parsed_board is not None:
        b_walls, b_goals, b_boxes, b_player = st.parsed_board
        active_level_deadlocked = not is_sokoban_solvable(b_walls, b_goals, b_boxes, b_player)

    metrics = {
        "total_levels": st.total_levels,
        "levels_cleared": st.levels_cleared,
        "all_cleared": st.all_cleared,
        "current_level_index": st.level_index,
        "boxes_on_goals": st.boxes_on_goals,
        "total_boxes": st.total_boxes,
        "level_initial_boxes_on_goals": st.baseline_boxes,
        "total_moves": st.total_moves,
        "level_moves": st.level_moves,
        "started": st.started,
        "active_level_deadlocked": active_level_deadlocked,
    }

    if not st.started or st.total_moves < 1:
        return EvaluationResult(healthy=True, reward=0.0, reason="not_started_or_zero_moves", metrics=metrics)

    if st.all_cleared and st.levels_cleared >= st.total_levels:
        return EvaluationResult(healthy=True, reward=1.0, reason="all_levels_cleared", metrics=metrics)

    level_share = 1.0 / st.total_levels
    net_boxes = max(0, st.boxes_on_goals - st.baseline_boxes)
    denom = max(1, st.total_boxes)
    active_level_credit = 0.0 if active_level_deadlocked else (0.7 * level_share * (net_boxes / denom))
    score = min(0.95, st.levels_cleared * level_share + active_level_credit)
    if active_level_deadlocked and net_boxes > 0:
        reason = "partial_progress_active_level_deadlocked"
    elif score > 0:
        reason = "partial_level_progress"
    else:
        reason = "no_net_progress"
    return EvaluationResult(healthy=True, reward=round(score, 4), reason=reason, metrics=metrics)


class Sokoban2DAdapter(GameTelemetryAdapter):
    """Programmatic verifier for our 3-level deterministic 2D Canvas Sokoban benchmark."""

    name = "sokoban_2d"

    def __init__(self, expected_seed: int | None = None) -> None:
        self.expected_seed = expected_seed
        self.latest: dict[str, Any] | None = None
        self.history: list[dict[str, Any]] = []

    async def wait_until_ready(self, page: Page, timeout_ms: int = 15000) -> None:
        await page.wait_for_function("() => Boolean(window.__SOKOBAN_STATE__)", timeout=timeout_ms)

    async def _probe(self, page: Page) -> dict[str, Any] | None:
        raw = await page.evaluate(
            """() => {
                if (typeof window.__SOKOBAN_STATE__ !== "function") return null;
                return window.__SOKOBAN_STATE__();
            }"""
        )
        return raw if isinstance(raw, dict) else None

    async def on_boot_complete(self, page: Page) -> dict[str, Any]:
        snap = await self._probe(page)
        if snap:
            self.latest = snap
            self.history.append({"step": 0, **snap})
            return snap
        return {}

    async def on_after_action(self, page: Page, action_record: dict[str, Any]) -> dict[str, Any]:
        snap = await self._probe(page)
        if snap:
            self.latest = snap
            self.history.append({"step": int(action_record.get("step", 0)), **snap})
            return snap
        return {}

    def progress_hud_hint(self) -> str:
        if not self.latest:
            return "SOKOBAN: INIT"
        s = self.latest
        return (
            f"LVL {s.get('level_index', 0) + 1}/{s.get('total_levels', 3)} | "
            f"CLEARED: {s.get('levels_cleared', 0)}/{s.get('total_levels', 3)} | "
            f"BOXES: {s.get('boxes_on_goals', 0)}/{s.get('total_boxes', 0)} | "
            f"MOVES: {s.get('total_moves', 0)}"
        )

    def evaluate_state(
        self,
        snap: dict[str, Any] | None,
        *,
        runtime_healthy: bool = True,
        crash_reason: str | None = None,
        action_count: int = 0,
    ) -> EvaluationResult:
        """Single synchronous entry: validate -> score -> EvaluationResult."""
        validated, err_result = validate_sokoban_evidence(
            snap,
            runtime_healthy=runtime_healthy,
            crash_reason=crash_reason,
            action_count=action_count,
            expected_seed=self.expected_seed,
        )
        if err_result is not None or validated is None:
            assert err_result is not None
            return err_result
        self.latest = snap
        return compute_sokoban_score(validated)

    async def evaluate(
        self,
        page: Page,
        runtime_healthy: bool,
        crash_reason: str | None,
        action_count: int,
    ) -> EvaluationResult:
        if not runtime_healthy:
            return EvaluationResult(
                healthy=False,
                reward=None,
                reason=f"Runtime unhealthy: {crash_reason}",
                metrics={"action_count": action_count},
            )
        snap = await self._probe(page)
        return self.evaluate_state(
            snap,
            runtime_healthy=runtime_healthy,
            crash_reason=crash_reason,
            action_count=action_count,
        )

    def export_telemetry(self) -> dict[str, Any]:
        return {"adapter": self.name, "latest": self.latest, "history": self.history}
