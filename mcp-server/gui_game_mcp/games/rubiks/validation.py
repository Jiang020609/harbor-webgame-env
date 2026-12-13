"""Single authoritative fail-closed evidence validation for Rubik's Cube 3D."""

from __future__ import annotations

import math

from .geometry import FACE_TAG_WORDS, CubeSnapshot


def min_final_scramble_turn_sec(cube_size: int | None, target_cube_size: int = 3) -> float:
    """Physics lower bound for the final scramble turn duration in Creator.time.

    Controll.rotateAround* rotates 90 deg at angular speed 200 * size deg/sec
    (0.15s for 3x3x3, 0.09s for 5x5x5) before case 5 runs UpdateCels() and unlocks isLock.
    Using 50% of nominal turn time rejects premature pre-turn-36 frames while preserving
    wide margin against frame timing jitter.
    """
    sz = cube_size if (cube_size is not None and cube_size > 0) else target_cube_size
    return (90.0 / (200.0 * max(1, sz))) * 0.5


def validate_snapshot_evidence(
    snap: CubeSnapshot,
    *,
    allow_locked: bool = False,
    allow_post_win_twist: bool = False,
) -> str | None:
    """Fail-closed check separating corrupted/missing runtime evidence from valid 0.0 play."""
    if snap.evidence_error:
        return snap.evidence_error
    if isinstance(snap.game_state, bool) or snap.game_state not in (0, 1, 2, 3, 4, 5):
        return f"corrupted_evidence: invalid Creator.state={snap.game_state!r}"
    if not math.isfinite(snap.game_time) or snap.game_time < 0.0:
        return f"corrupted_evidence: invalid Creator.time={snap.game_time!r}"
    if snap.game_state in (1, 2):
        if not allow_locked and snap.is_locked:
            return "corrupted_evidence: cube rotation still locked (Controll.isLock=True) at evaluation"
        if snap.cube_size is None or snap.piece_count <= 0 or snap.cube_size <= 0:
            return (
                f"missing_or_corrupted_save_evidence: active state={snap.game_state_name} "
                f"with empty cube dump (cube_size={snap.cube_size}, piece_count={snap.piece_count})"
            )
        expected_pieces = snap.cube_size**3 - max(0, snap.cube_size - 2) ** 3
        if snap.piece_count != expected_pieces:
            return (
                f"corrupted_save_evidence: piece_count={snap.piece_count} disagrees with "
                f"cube_size={snap.cube_size} (expected {expected_pieces})"
            )
        expected_movable = (
            6 * (snap.cube_size * snap.cube_size - 1)
            if snap.cube_size % 2 == 1
            else 6 * snap.cube_size * snap.cube_size
        )
        if not snap.structural_valid:
            return (
                f"corrupted_save_evidence: structural cubie ID, token, or coordinate-bounds error "
                f"(cube_size={snap.cube_size}, piece_count={snap.piece_count})"
            )
        if snap.controll_size is not None and snap.controll_size != snap.cube_size:
            return (
                f"corrupted_evidence: Controll.size={snap.controll_size} "
                f"disagrees with parsed cube_size={snap.cube_size}"
            )
        if not allow_locked and not snap.geometry_valid:
            return (
                f"corrupted_save_evidence: geometry reconstruction invalid "
                f"(cube_size={snap.cube_size}, piece_count={snap.piece_count})"
            )
        if not snap.state_hash:
            return "missing_save_evidence: empty state_hash in active game"
        if not (0 <= snap.aligned_movable_stickers <= max(0, snap.total_movable_stickers)):
            return (
                f"corrupted_save_evidence: sticker counts out of range "
                f"({snap.aligned_movable_stickers}/{snap.total_movable_stickers})"
            )
        if not (0 <= snap.native_solved_face_count <= 6):
            return f"corrupted_evidence: native_solved_face_count={snap.native_solved_face_count}"
        if not isinstance(snap.native_faces_solved, dict) or set(snap.native_faces_solved.keys()) != set(
            FACE_TAG_WORDS.keys()
        ):
            return (
                f"corrupted_evidence: incomplete native_faces_solved keys "
                f"{sorted(snap.native_faces_solved.keys()) if isinstance(snap.native_faces_solved, dict) else type(snap.native_faces_solved).__name__}"
            )
        if any(not isinstance(v, bool) for v in snap.native_faces_solved.values()):
            return "corrupted_evidence: non-boolean face solved flag in native_faces_solved"
        counted_faces = sum(1 for v in snap.native_faces_solved.values() if v)
        if counted_faces != snap.native_solved_face_count:
            return (
                f"corrupted_evidence: native_solved_face_count={snap.native_solved_face_count} "
                f"disagrees with native_faces_solved sum={counted_faces}"
            )
        if not allow_locked or snap.geometry_valid:
            if snap.total_movable_stickers != expected_movable:
                return (
                    f"corrupted_save_evidence: total_movable_stickers={snap.total_movable_stickers} "
                    f"disagrees with cube_size={snap.cube_size} (expected {expected_movable})"
                )
            if snap.geometry_faces_solved is not None:
                for face_tag, geom_ok in snap.geometry_faces_solved.items():
                    nat_ok = snap.native_faces_solved.get(face_tag, False)
                    if geom_ok and not nat_ok:
                        return (
                            f"corrupted_evidence: face '{face_tag}' is geometrically solved "
                            f"but native TestWinOne returned False"
                        )
                    if nat_ok and not geom_ok:
                        allowed_ocf = bool(
                            snap.ocf_possible_faces is not None and snap.ocf_possible_faces.get(face_tag, False)
                        )
                        if not allowed_ocf:
                            return (
                                f"corrupted_evidence: per-face native_faces_solved['{face_tag}']=True "
                                f"disagrees with geometry_faces_solved"
                            )
            else:
                if snap.native_solved_face_count != snap.geometry_solved_faces:
                    return (
                        f"corrupted_evidence: native_solved_face_count={snap.native_solved_face_count} "
                        f"disagrees with geometry_solved_faces={snap.geometry_solved_faces}"
                    )
            if snap.native_test_win != (snap.geometry_solved_faces == 6):
                return (
                    f"corrupted_evidence: native_test_win={snap.native_test_win} "
                    f"inconsistent with geometry_solved_faces={snap.geometry_solved_faces}"
                )
            if (snap.geometry_solved_faces == 6) != (
                snap.aligned_movable_stickers == snap.total_movable_stickers
            ):
                return (
                    f"corrupted_evidence: geometry_solved_faces={snap.geometry_solved_faces} "
                    f"inconsistent with aligned_movable_stickers={snap.aligned_movable_stickers}/"
                    f"{snap.total_movable_stickers}"
                )
        if snap.game_state == 2 and not snap.native_test_win and not allow_post_win_twist:
            return "corrupted_evidence: Creator.state=Win with native_test_win=False"
    return None


def validate_post_win_snapshot(snap: CubeSnapshot) -> str | None:
    """Validate runtime integrity after Win is already locked (Unity keeps Creator.state=2
    even if the user twists a slice after winning, so state=2 with native_test_win=False is valid)."""
    if snap.evidence_error:
        return snap.evidence_error
    if isinstance(snap.game_state, bool) or snap.game_state not in (0, 1, 2, 3, 4, 5):
        return f"corrupted_evidence: invalid Creator.state={snap.game_state!r}"
    if not math.isfinite(snap.game_time) or snap.game_time < 0.0:
        return f"corrupted_evidence: invalid Creator.time={snap.game_time!r}"
    if snap.game_state in (1, 2):
        return validate_snapshot_evidence(snap, allow_locked=True, allow_post_win_twist=True)
    return None


def validate_baseline_evidence(base: CubeSnapshot, *, target_cube_size: int = 3) -> str | None:
    """Fail-closed check ensuring an anchored baseline occurred strictly AFTER scramble completion."""
    err = validate_snapshot_evidence(base)
    if err is not None:
        return f"invalid_baseline: {err}"
    if base.game_state != 1:
        return f"invalid_baseline: expected Creator.state=Gaming(1), got {base.game_state_name}"
    if base.is_locked:
        return "invalid_baseline: Controll.isLock=True (final scramble turn still in progress)"
    if base.cube_size is None or base.cube_size <= 0:
        return f"invalid_baseline: invalid cube_size={base.cube_size!r}"
    expected_inter = base.cube_size * 12
    if (
        base.random_inter is None
        or isinstance(base.random_inter, bool)
        or base.random_inter <= 0
        or base.random_inter != expected_inter
    ):
        return (
            f"invalid_baseline: Controll.RandomInter={base.random_inter!r} disagrees with "
            f"expected 12 * size={expected_inter}"
        )
    if base.saw_post_gaming_unlock is not True:
        return (
            "invalid_baseline: baseline captured without observing post-Gaming "
            f"Controll.isLock unlock (saw_post_gaming_unlock={base.saw_post_gaming_unlock!r}, "
            f"random_inter={base.random_inter})"
        )
    if (
        base.loading_locked_frames is None
        or isinstance(base.loading_locked_frames, bool)
        or base.loading_locked_frames < 1
    ):
        return (
            "invalid_baseline: Loading state never locked during scramble "
            f"(loading_locked_frames={base.loading_locked_frames!r}, random_inter={base.random_inter})"
        )
    min_turn_sec = min_final_scramble_turn_sec(base.cube_size, target_cube_size=target_cube_size)
    if base.game_time < min_turn_sec:
        return (
            f"invalid_baseline: baseline game_time={base.game_time:.3f}s is earlier than "
            f"final scramble turn minimum duration {min_turn_sec:.3f}s"
        )
    return None


def is_transient_mid_rotation(snap: CubeSnapshot) -> bool:
    """Return True ONLY when an active snapshot fails full settled validation solely because
    a slice animation is currently mid-turn (is_locked=True or unsnapped geometry_valid=False),
    with all structural cubie IDs, coordinate bounds, and native evidence fields intact."""
    if snap.game_state not in (1, 2) or snap.evidence_error is not None or not snap.structural_valid:
        return False
    if not (snap.is_locked or not snap.geometry_valid):
        return False
    return validate_snapshot_evidence(snap, allow_locked=True) is None
