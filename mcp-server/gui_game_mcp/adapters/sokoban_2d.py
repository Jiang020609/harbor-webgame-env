"""Backward-compatible re-export shim for `gui_game_mcp.games.sokoban`."""

from ..games.sokoban import (
    CANONICAL_LEVEL_GRIDS,
    DEFAULT_CANONICAL_SEED,
    EXPECTED_BOXES_PER_LEVEL,
    EXPECTED_TOTAL_LEVELS,
    MIN_CUMULATIVE_MOVES_FOR_CLEARED,
    MIN_MOVES_PER_LEVEL,
    Sokoban2DAdapter,
    ValidatedSokobanState,
    compute_sokoban_score,
    expected_walls_and_goals,
    is_sokoban_solvable,
    parse_board_state,
    transform_canonical_grid,
    validate_sokoban_evidence,
)

__all__ = [
    "CANONICAL_LEVEL_GRIDS",
    "DEFAULT_CANONICAL_SEED",
    "EXPECTED_BOXES_PER_LEVEL",
    "EXPECTED_TOTAL_LEVELS",
    "MIN_CUMULATIVE_MOVES_FOR_CLEARED",
    "MIN_MOVES_PER_LEVEL",
    "Sokoban2DAdapter",
    "ValidatedSokobanState",
    "compute_sokoban_score",
    "expected_walls_and_goals",
    "is_sokoban_solvable",
    "parse_board_state",
    "transform_canonical_grid",
    "validate_sokoban_evidence",
]
