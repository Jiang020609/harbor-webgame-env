"""2D Canvas Sokoban game verifier package."""

from .adapter import Sokoban2DAdapter, compute_sokoban_score
from .geometry import (
    CANONICAL_LEVEL_GRIDS,
    DEFAULT_CANONICAL_SEED,
    EXPECTED_BOXES_PER_LEVEL,
    EXPECTED_TOTAL_LEVELS,
    MIN_CUMULATIVE_MOVES_FOR_CLEARED,
    MIN_MOVES_PER_LEVEL,
    expected_walls_and_goals,
    is_sokoban_solvable,
    parse_board_state,
    transform_canonical_grid,
)
from .validation import ValidatedSokobanState, validate_sokoban_evidence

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
