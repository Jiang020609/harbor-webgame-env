"""Rubik's Cube 3D game verifier package."""

from .adapter import RubiksCube3DAdapter
from .geometry import (
    AXIS_DIRS,
    CUBE_ROTATIONS_24,
    FACE_TAG_WORDS,
    GAMESTATE_NAMES,
    CubeSnapshot,
    parse_cube_save,
)
from .probe import (
    CONTROLL_GETCOMP_METHODINFO_WORD,
    CONTROLL_IS_LOCK_OFFSET,
    CONTROLL_RANDOM_INTER_OFFSET,
    CONTROLL_SIZE_OFFSET,
    CREATOR_CLASS_WORD,
    DYN_LOAD_GAME,
    DYN_OBJECT_FIND_OBJECTS_OF_TYPE,
    DYN_SAVE_GAME,
    DYN_TEST_WIN,
    DYN_TEST_WIN_ONE,
    DYN_TYPE_GET_TYPE_FROM_HANDLE,
    snapshot_from_raw,
)
from .scoring import compute_active_partial, compute_rubiks_score
from .state import RubiksPhase, RubiksStateMachine
from .validation import (
    is_transient_mid_rotation,
    min_final_scramble_turn_sec,
    validate_baseline_evidence,
    validate_post_win_snapshot,
    validate_snapshot_evidence,
)

__all__ = [
    "AXIS_DIRS",
    "CONTROLL_GETCOMP_METHODINFO_WORD",
    "CONTROLL_IS_LOCK_OFFSET",
    "CONTROLL_RANDOM_INTER_OFFSET",
    "CONTROLL_SIZE_OFFSET",
    "CREATOR_CLASS_WORD",
    "CUBE_ROTATIONS_24",
    "CubeSnapshot",
    "DYN_LOAD_GAME",
    "DYN_OBJECT_FIND_OBJECTS_OF_TYPE",
    "DYN_SAVE_GAME",
    "DYN_TEST_WIN",
    "DYN_TEST_WIN_ONE",
    "DYN_TYPE_GET_TYPE_FROM_HANDLE",
    "FACE_TAG_WORDS",
    "GAMESTATE_NAMES",
    "RubiksCube3DAdapter",
    "RubiksPhase",
    "RubiksStateMachine",
    "compute_active_partial",
    "compute_rubiks_score",
    "is_transient_mid_rotation",
    "min_final_scramble_turn_sec",
    "parse_cube_save",
    "snapshot_from_raw",
    "validate_baseline_evidence",
    "validate_post_win_snapshot",
    "validate_snapshot_evidence",
]
