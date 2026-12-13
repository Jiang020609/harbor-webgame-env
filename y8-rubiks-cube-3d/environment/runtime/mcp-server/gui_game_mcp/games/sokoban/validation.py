"""Single authoritative fail-closed evidence validation for 2D Canvas Sokoban."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..base import EvaluationResult
from .geometry import (
    DEFAULT_CANONICAL_SEED,
    EXPECTED_BOXES_PER_LEVEL,
    EXPECTED_TOTAL_LEVELS,
    MIN_CUMULATIVE_MOVES_FOR_CLEARED,
    MIN_MOVES_PER_LEVEL,
    ParsedBoard,
    expected_walls_and_goals,
    parse_board_state,
)


@dataclass(frozen=True)
class ValidatedSokobanState:
    started: bool
    all_cleared: bool
    total_levels: int
    levels_cleared: int
    level_index: int
    total_moves: int
    level_moves: int
    boxes_on_goals: int
    total_boxes: int
    baseline_boxes: int
    parsed_board: ParsedBoard | None


def _require_bool(snap: dict[str, Any], key: str) -> tuple[bool | None, str | None]:
    if key not in snap:
        return None, f"missing required field '{key}'"
    val = snap[key]
    if not isinstance(val, bool):
        return None, f"field '{key}' must be bool, got {type(val).__name__}"
    return val, None


def _require_int(snap: dict[str, Any], key: str) -> tuple[int | None, str | None]:
    if key not in snap:
        return None, f"missing required field '{key}'"
    val = snap[key]
    if isinstance(val, bool) or not isinstance(val, int):
        return None, f"field '{key}' must be int, got {type(val).__name__}"
    return val, None


def _fail(reason: str, action_count: int) -> EvaluationResult:
    return EvaluationResult(healthy=False, reward=None, reason=reason, metrics={"action_count": action_count})


def validate_sokoban_evidence(
    snap: dict[str, Any] | None,
    *,
    runtime_healthy: bool,
    crash_reason: str | None,
    action_count: int,
    expected_seed: int | None,
) -> tuple[ValidatedSokobanState | None, EvaluationResult | None]:
    """Validate Sokoban runtime state fail-closed against structural, move-count, seed,
    and canonical D4 geometry invariants."""
    if not runtime_healthy:
        return None, _fail(f"Runtime unhealthy: {crash_reason}", action_count)
    if isinstance(action_count, bool) or not isinstance(action_count, int) or action_count < 0:
        return None, _fail(f"corrupted_evidence: invalid action_count={action_count!r}", action_count)
    if not isinstance(snap, dict):
        return None, _fail("Missing or corrupted Sokoban runtime state", action_count)

    started, err = _require_bool(snap, "started")
    if err or started is None:
        return None, _fail(f"corrupted_evidence: {err}", action_count)
    all_cleared, err = _require_bool(snap, "all_cleared")
    if err or all_cleared is None:
        return None, _fail(f"corrupted_evidence: {err}", action_count)

    int_fields: dict[str, int] = {}
    for key in (
        "total_levels",
        "levels_cleared",
        "level_index",
        "total_moves",
        "level_moves",
        "boxes_on_goals",
        "total_boxes",
        "level_initial_boxes_on_goals",
    ):
        val, err = _require_int(snap, key)
        if err or val is None:
            return None, _fail(f"corrupted_evidence: {err}", action_count)
        int_fields[key] = val

    total_levels = int_fields["total_levels"]
    levels_cleared = int_fields["levels_cleared"]
    level_index = int_fields["level_index"]
    total_moves = int_fields["total_moves"]
    level_moves = int_fields["level_moves"]
    boxes_on_goals = int_fields["boxes_on_goals"]
    total_boxes = int_fields["total_boxes"]
    baseline_boxes = int_fields["level_initial_boxes_on_goals"]

    if total_levels != EXPECTED_TOTAL_LEVELS:
        return None, _fail(
            f"corrupted_evidence: total_levels={total_levels} != expected {EXPECTED_TOTAL_LEVELS}",
            action_count,
        )
    if not (0 <= levels_cleared <= total_levels):
        return None, _fail("corrupted_evidence: levels_cleared out of range", action_count)
    if not (0 <= level_index < total_levels):
        return None, _fail("corrupted_evidence: level_index out of range", action_count)
    if total_moves < 0 or level_moves < 0 or boxes_on_goals < 0 or total_boxes < 0 or baseline_boxes < 0:
        return None, _fail("corrupted_evidence: negative counter", action_count)
    if level_moves > total_moves:
        return None, _fail("corrupted_evidence: level_moves exceeds total_moves", action_count)
    if boxes_on_goals > total_boxes or baseline_boxes > total_boxes:
        return None, _fail("corrupted_evidence: box count exceeds total_boxes", action_count)

    parsed_board: ParsedBoard | None = None
    if not started:
        if (
            levels_cleared != 0
            or level_index != 0
            or all_cleared
            or total_moves != 0
            or level_moves != 0
            or boxes_on_goals != 0
            or total_boxes != 0
            or baseline_boxes != 0
        ):
            return None, _fail("corrupted_evidence: non-zero gameplay counters while started=False", action_count)
    else:
        min_required_actions = total_moves + 1
        if action_count < min_required_actions:
            return None, _fail(
                f"corrupted_evidence: action_count={action_count} < minimum {min_required_actions} "
                f"required for started=True, total_moves={total_moves}",
                action_count,
            )
        expected_boxes = EXPECTED_BOXES_PER_LEVEL[level_index]
        if total_boxes != expected_boxes:
            return None, _fail(
                f"corrupted_evidence: level {level_index + 1} total_boxes={total_boxes} != expected {expected_boxes}",
                action_count,
            )
        min_cleared_moves = MIN_CUMULATIVE_MOVES_FOR_CLEARED[levels_cleared]
        if total_moves < min_cleared_moves:
            return None, _fail(
                f"corrupted_evidence: total_moves={total_moves} below minimum "
                f"{min_cleared_moves} required for levels_cleared={levels_cleared}",
                action_count,
            )
        if all_cleared != (levels_cleared == total_levels):
            return None, _fail(
                f"corrupted_evidence: all_cleared={all_cleared} inconsistent with "
                f"levels_cleared={levels_cleared}/{total_levels}",
                action_count,
            )
        if all_cleared:
            if level_index != total_levels - 1:
                return None, _fail(
                    f"corrupted_evidence: all_cleared=True with level_index={level_index} (expected {total_levels - 1})",
                    action_count,
                )
            if boxes_on_goals != total_boxes:
                return None, _fail(
                    f"corrupted_evidence: all_cleared=True but final level has "
                    f"boxes_on_goals={boxes_on_goals}/{total_boxes}",
                    action_count,
                )
            if level_moves < MIN_MOVES_PER_LEVEL[level_index]:
                return None, _fail(
                    f"corrupted_evidence: final level cleared in level_moves={level_moves} "
                    f"< optimal minimum {MIN_MOVES_PER_LEVEL[level_index]}",
                    action_count,
                )
            prior_levels_min = MIN_CUMULATIVE_MOVES_FOR_CLEARED[level_index]
            if total_moves < prior_levels_min + level_moves:
                return None, _fail(
                    f"corrupted_evidence: total_moves={total_moves} < prior_levels_min({prior_levels_min}) "
                    f"+ level_moves({level_moves})",
                    action_count,
                )
        else:
            if level_index != levels_cleared:
                return None, _fail(
                    f"corrupted_evidence: active level_index={level_index} inconsistent "
                    f"with levels_cleared={levels_cleared}",
                    action_count,
                )
            if boxes_on_goals == total_boxes:
                return None, _fail(
                    f"corrupted_evidence: active level has all {boxes_on_goals}/{total_boxes} "
                    f"boxes on goals without advancing level_index/all_cleared",
                    action_count,
                )
            if total_moves < min_cleared_moves + level_moves:
                return None, _fail(
                    f"corrupted_evidence: total_moves={total_moves} < cleared_min({min_cleared_moves}) "
                    f"+ level_moves({level_moves})",
                    action_count,
                )
            if level_moves < max(0, boxes_on_goals - baseline_boxes):
                return None, _fail(
                    f"corrupted_evidence: level_moves={level_moves} insufficient for "
                    f"net box placements ({boxes_on_goals - baseline_boxes})",
                    action_count,
                )

        if snap.get("board_state") is None:
            return None, _fail("corrupted_evidence: missing required 'board_state' while started=True", action_count)
        parsed_board, board_err = parse_board_state(
            snap.get("board_state"),
            expected_boxes=total_boxes,
            expected_on_goals=boxes_on_goals,
        )
        if board_err is not None or parsed_board is None:
            return None, _fail(f"corrupted_evidence: {board_err}", action_count)

        if expected_seed is not None and snap.get("board_seed") != expected_seed:
            return None, _fail(
                f"corrupted_evidence: board_seed={snap.get('board_seed')!r} != expected {expected_seed!r}",
                action_count,
            )
        raw_tf = snap.get("level_transform")
        if not isinstance(raw_tf, dict):
            return None, _fail(
                "corrupted_evidence: missing or non-dict 'level_transform' while started=True",
                action_count,
            )
        rot90 = raw_tf.get("rot90")
        mirror_x = raw_tf.get("mirror_x")
        if (
            isinstance(rot90, bool)
            or not isinstance(rot90, int)
            or rot90 not in (0, 1, 2, 3)
            or not isinstance(mirror_x, bool)
        ):
            return None, _fail(f"corrupted_evidence: invalid level_transform={raw_tf!r}", action_count)

        b_seed = snap.get("board_seed")
        if "board_seed" in snap:
            if b_seed == DEFAULT_CANONICAL_SEED and (rot90 != 0 or mirror_x):
                return None, _fail(
                    f"corrupted_evidence: canonical seed {DEFAULT_CANONICAL_SEED} expects identity transform, got {raw_tf!r}",
                    action_count,
                )
            if b_seed != DEFAULT_CANONICAL_SEED and (rot90 == 0 and not mirror_x):
                return None, _fail(
                    f"corrupted_evidence: non-canonical seed {b_seed!r} must use non-identity D4 transform, got {raw_tf!r}",
                    action_count,
                )

        exp_w, exp_h, exp_walls, exp_goals = expected_walls_and_goals(level_index, rot90, mirror_x)
        b_walls, b_goals, _b_boxes, _b_player = parsed_board
        raw_bs = snap["board_state"]
        if raw_bs.get("grid_w") != exp_w or raw_bs.get("grid_h") != exp_h:
            return None, _fail(
                f"corrupted_evidence: board_state dims {raw_bs.get('grid_w')}x{raw_bs.get('grid_h')} "
                f"!= expected {exp_w}x{exp_h} for level {level_index + 1} transform {raw_tf}",
                action_count,
            )
        if b_walls != exp_walls or b_goals != exp_goals:
            return None, _fail(
                f"corrupted_evidence: board_state walls/goals do not match canonical "
                f"level {level_index + 1} under transform {raw_tf}",
                action_count,
            )

    return (
        ValidatedSokobanState(
            started=started,
            all_cleared=all_cleared,
            total_levels=total_levels,
            levels_cleared=levels_cleared,
            level_index=level_index,
            total_moves=total_moves,
            level_moves=level_moves,
            boxes_on_goals=boxes_on_goals,
            total_boxes=total_boxes,
            baseline_boxes=baseline_boxes,
            parsed_board=parsed_board,
        ),
        None,
    )
