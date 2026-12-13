"""Read-only Unity IL2CPP memory probing, baseline watcher, and dev-only fixture helpers."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from .geometry import FACE_TAG_WORDS, GAMESTATE_NAMES, CubeSnapshot, parse_cube_save

if TYPE_CHECKING:
    from playwright.async_api import Page

# Exact IL2CPP static word addresses & Emscripten dynCall table indices verified
# from RubiksWGL_build.asm.code.unityweb + global-metadata.dat (Unity 2017.4.32f1).
CREATOR_CLASS_WORD = 374083
CONTROLL_GETCOMP_METHODINFO_WORD = 376477  # GameObject.GetComponent<Controll>() MethodInfo (rgctx at +24)
DYN_TEST_WIN = 3133                        # CubeRubik.TestWin() -> int (dynCall_iii)
DYN_TEST_WIN_ONE = 1757                    # CubeRubik.TestWinOne(string tag) -> int (dynCall_iiii)
DYN_SAVE_GAME = 2300                       # CubeRubik.SaveGame(int size) -> void (dynCall_viii)
DYN_LOAD_GAME = 2301                       # CubeRubik.LoadGame(int size) -> void (dynCall_viii, DEV FIXTURE ONLY)
DYN_TYPE_GET_TYPE_FROM_HANDLE = 1155       # System.Type.GetTypeFromHandle(RuntimeTypeHandle) -> Type (dynCall_iiii)
DYN_OBJECT_FIND_OBJECTS_OF_TYPE = 1550     # UnityEngine.Object.FindObjectsOfType(Type) -> Object[] (dynCall_iiii)

# Exact IL2CPP instance field byte offsets on Controll (verified from Controll.<randomize> & rotateAround*).
CONTROLL_SIZE_OFFSET = 28                  # Controll.size (int32, e.g. 3 for 3x3x3)
CONTROLL_RANDOM_INTER_OFFSET = 32          # Controll.RandomInter (int32, size * 12 = 36 for 3x3x3)
CONTROLL_IS_LOCK_OFFSET = 52               # Controll.isLock (bool, cleared only after UpdateCels() finishes)


def probe_cfg(target_cube_size: int) -> dict[str, Any]:
    return {
        "creatorWord": CREATOR_CLASS_WORD,
        "controllGetCompWord": CONTROLL_GETCOMP_METHODINFO_WORD,
        "dynTestWin": DYN_TEST_WIN,
        "dynTestWinOne": DYN_TEST_WIN_ONE,
        "dynSaveGame": DYN_SAVE_GAME,
        "dynTypeGetTypeFromHandle": DYN_TYPE_GET_TYPE_FROM_HANDLE,
        "dynFindObjectsOfType": DYN_OBJECT_FIND_OBJECTS_OF_TYPE,
        "controllSizeOffset": CONTROLL_SIZE_OFFSET,
        "controllRandomInterOffset": CONTROLL_RANDOM_INTER_OFFSET,
        "controllIsLockOffset": CONTROLL_IS_LOCK_OFFSET,
        "faceWords": FACE_TAG_WORDS,
        "targetSize": target_cube_size,
    }


def snapshot_from_raw(raw: dict[str, Any]) -> CubeSnapshot:
    """Strictly validate raw probe types BEFORE coercion so malformed payloads fail closed."""
    evidence_err: str | None = None

    raw_state = raw.get("state")
    if isinstance(raw_state, bool) or not isinstance(raw_state, int):
        evidence_err = f"corrupted_evidence: Creator.state must be int, got {type(raw_state).__name__} ({raw_state!r})"
        state = -1
    else:
        state = raw_state

    state_name = GAMESTATE_NAMES.get(state, f"Unknown({state})")

    raw_time = raw.get("gameTime")
    if isinstance(raw_time, bool) or not isinstance(raw_time, (int, float)) or not math.isfinite(float(raw_time)):
        if evidence_err is None:
            evidence_err = f"corrupted_evidence: Creator.time must be finite number, got {raw_time!r}"
        game_time = -1.0
    else:
        game_time = float(raw_time)

    raw_win = raw.get("nativeWin")
    if state in (1, 2) and not isinstance(raw_win, bool):
        if evidence_err is None:
            evidence_err = f"corrupted_evidence: nativeWin must be bool, got {type(raw_win).__name__}"
        native_win = False
    else:
        native_win = bool(raw_win) if isinstance(raw_win, bool) else False

    raw_faces = raw.get("facesSolved")
    faces_solved: dict[str, bool] = {}
    if state in (1, 2):
        if not isinstance(raw_faces, dict) or set(raw_faces.keys()) != set(FACE_TAG_WORDS.keys()):
            if evidence_err is None:
                evidence_err = "corrupted_evidence: facesSolved must be dict with all 6 face keys"
        elif any(not isinstance(v, bool) for v in raw_faces.values()):
            if evidence_err is None:
                evidence_err = "corrupted_evidence: facesSolved values must all be bool"
        else:
            faces_solved = dict(raw_faces)
    elif isinstance(raw_faces, dict) and all(isinstance(v, bool) for v in raw_faces.values()):
        faces_solved = dict(raw_faces)

    native_solved_count = sum(1 for v in faces_solved.values() if v)

    raw_save = raw.get("saveLine")
    if state in (1, 2) and not isinstance(raw_save, str):
        if evidence_err is None:
            evidence_err = f"corrupted_evidence: saveLine must be str, got {type(raw_save).__name__}"
        save_line = ""
    else:
        save_line = raw_save if isinstance(raw_save, str) else ""

    if state in (1, 2) and save_line:
        parsed = parse_cube_save(save_line)
    else:
        parsed = {
            "cube_size": None,
            "piece_count": 0,
            "aligned_movable_stickers": 0,
            "total_movable_stickers": 0,
            "geometry_solved_faces": 0,
            "geometry_faces_solved": None,
            "ocf_possible_faces": None,
            "structural_valid": False if state in (1, 2) else True,
            "geometry_valid": False,
            "state_hash": "",
        }

    raw_is_lock = raw.get("isLock")
    if raw_is_lock is not None:
        if not isinstance(raw_is_lock, bool):
            if evidence_err is None:
                evidence_err = f"corrupted_evidence: isLock must be bool, got {type(raw_is_lock).__name__}"
            is_locked = False
        else:
            is_locked = raw_is_lock
    else:
        is_locked = False

    raw_ctrl_size = raw.get("controllSize")
    if raw_ctrl_size is not None:
        if isinstance(raw_ctrl_size, bool) or not isinstance(raw_ctrl_size, int):
            if evidence_err is None:
                evidence_err = f"corrupted_evidence: controllSize must be int, got {type(raw_ctrl_size).__name__}"
            controll_size = None
        else:
            controll_size = raw_ctrl_size
    else:
        controll_size = None

    raw_random_inter = raw.get("randomInter")
    if raw_random_inter is not None:
        if isinstance(raw_random_inter, bool) or not isinstance(raw_random_inter, int):
            if evidence_err is None:
                evidence_err = f"corrupted_evidence: randomInter must be int, got {type(raw_random_inter).__name__}"
            random_inter = None
        else:
            random_inter = raw_random_inter
    else:
        random_inter = None

    raw_saw_unlock = raw.get("sawPostGamingLock")
    if raw_saw_unlock is not None:
        if not isinstance(raw_saw_unlock, bool):
            if evidence_err is None:
                evidence_err = (
                    f"corrupted_evidence: sawPostGamingLock must be bool, got {type(raw_saw_unlock).__name__}"
                )
            saw_post_gaming_unlock = None
        else:
            saw_post_gaming_unlock = raw_saw_unlock
    else:
        saw_post_gaming_unlock = None

    raw_loading_frames = raw.get("loadingLockedFrames")
    if raw_loading_frames is not None:
        if isinstance(raw_loading_frames, bool) or not isinstance(raw_loading_frames, int):
            if evidence_err is None:
                evidence_err = (
                    f"corrupted_evidence: loadingLockedFrames must be int, got {type(raw_loading_frames).__name__}"
                )
            loading_locked_frames = None
        else:
            loading_locked_frames = raw_loading_frames
    else:
        loading_locked_frames = None

    return CubeSnapshot(
        game_state=state,
        game_state_name=state_name,
        game_time=round(game_time, 3) if math.isfinite(game_time) else -1.0,
        cube_size=parsed["cube_size"],
        piece_count=parsed["piece_count"],
        native_test_win=native_win,
        native_faces_solved=faces_solved,
        native_solved_face_count=native_solved_count,
        aligned_movable_stickers=parsed["aligned_movable_stickers"],
        total_movable_stickers=parsed["total_movable_stickers"],
        geometry_solved_faces=parsed["geometry_solved_faces"],
        geometry_valid=parsed["geometry_valid"],
        state_hash=parsed["state_hash"],
        raw_save=save_line,
        geometry_faces_solved=parsed["geometry_faces_solved"],
        ocf_possible_faces=parsed.get("ocf_possible_faces"),
        structural_valid=bool(parsed.get("structural_valid", True)),
        evidence_error=evidence_err,
        is_locked=is_locked,
        controll_size=controll_size,
        random_inter=random_inter,
        saw_post_gaming_unlock=saw_post_gaming_unlock,
        loading_locked_frames=loading_locked_frames,
    )


async def wait_until_ready(page: Page, timeout_ms: int = 45000) -> None:
    await page.wait_for_function(
        """() => {
            const inst = window.gameInstance;
            if (!inst || !inst.Module || !inst.Module.HEAP32) return false;
            if (!window.__UNITY_READY__) return false;
            const h32 = inst.Module.HEAP32;
            const cls = h32[374083];
            if (!cls) return false;
            const sf = h32[(cls + 80) >> 2];
            return !!sf;
        }""",
        timeout=timeout_ms,
    )


async def install_baseline_watcher(page: Page, cfg: dict[str, Any]) -> None:
    """Install an in-page read-only rAF watcher anchoring the baseline on the exact
    Unity frame where the final scramble turn (#RandomInter) clears Controll.isLock."""
    await page.evaluate(
        r"""(cfg) => {
            if (window.__RUBIKS_WATCHER_INSTALLED__) return;
            window.__RUBIKS_WATCHER_INSTALLED__ = true;
            window.__RUBIKS_BASELINE_EVENTS__ = [];
            window.__RUBIKS_WATCHER_PENDING__ = false;
            let prevState = null;
            let pendingBaseline = false;
            let sawPostGamingLock = false;
            let loadingLockedFrames = 0;

            function isAllSnapped90(saveLine) {
                if (!saveLine || !saveLine.startsWith("Save:")) return false;
                const firstLine = saveLine.split(/\r?\n/)[0];
                const entries = firstLine.slice(5).trim().split(";").filter((s) => s.trim().length > 0);
                let pieces = 0;
                for (const entry of entries) {
                    const parts = entry.split(":");
                    if (parts.length !== 7) return false;
                    const coords = parts[0].trim().split(/\s+/);
                    if (coords.length !== 3) return false;
                    for (let k = 4; k <= 6; k++) {
                        const a = parseFloat(parts[k]);
                        if (!Number.isFinite(a)) return false;
                        const rem = Math.abs(((a % 90) + 90) % 90);
                        if (Math.min(rem, 90 - rem) > 0.5) return false;
                    }
                    pieces++;
                }
                return pieces >= 8;
            }

            function readState() {
                const inst = window.gameInstance;
                if (!inst || !inst.Module || !inst.Module.HEAP32 || !inst.Module.HEAPF32) return null;
                const M = inst.Module;
                const h32 = M.HEAP32;
                const cls = h32[cfg.creatorWord];
                if (!cls) return null;
                const sf = h32[(cls + 80) >> 2];
                if (!sf) return null;
                return { M, h32, f32: M.HEAPF32, sf, state: h32[sf >> 2] };
            }

            function readControll(M, h32) {
                try {
                    const mi = h32[cfg.controllGetCompWord];
                    if (!mi) return null;
                    const rgctx = h32[(mi + 24) >> 2];
                    if (!rgctx) return null;
                    const ctrlType = M.dynCall_iiii(cfg.dynTypeGetTypeFromHandle, 0, rgctx, 0);
                    if (!ctrlType) return null;
                    const arr = M.dynCall_iiii(cfg.dynFindObjectsOfType, 0, ctrlType, 0);
                    if (!arr) return null;
                    const len = h32[(arr + 12) >> 2];
                    if (len <= 0) return null;
                    const ptr = h32[(arr + 16) >> 2];
                    if (!ptr) return null;
                    const size = h32[(ptr + cfg.controllSizeOffset) >> 2];
                    const randomInter = h32[(ptr + cfg.controllRandomInterOffset) >> 2];
                    const isLock = M.HEAPU8
                        ? (M.HEAPU8[ptr + cfg.controllIsLockOffset] !== 0)
                        : ((h32[(ptr + cfg.controllIsLockOffset) >> 2] & 0xFF) !== 0);
                    return { ptr, size, randomInter, isLock };
                } catch (e) {
                    return null;
                }
            }

            function tryCaptureBaseline(ctx) {
                const { M, h32, f32, sf, state } = ctx;
                const ctrl = readControll(M, h32);
                if (!ctrl) {
                    return false;
                }
                if (ctrl.isLock) {
                    sawPostGamingLock = true;
                    return false;
                }
                if (!ctrl.size || ctrl.randomInter !== ctrl.size * 12 || !sawPostGamingLock) {
                    return false;
                }
                const gameTime = f32[(sf + 4) >> 2];
                let nativeWin = false;
                const facesSolved = {};
                let saveLine = "";
                try {
                    window.__UNITY_SAVE_LINES__ = [];
                    M.dynCall_viii(cfg.dynSaveGame, 0, cfg.targetSize, 0);
                    if (window.__UNITY_SAVE_LINES__ && window.__UNITY_SAVE_LINES__.length > 0) {
                        saveLine = window.__UNITY_SAVE_LINES__[window.__UNITY_SAVE_LINES__.length - 1];
                    }
                } catch (e) {
                    return false;
                }
                if (!isAllSnapped90(saveLine)) {
                    return false;
                }
                try {
                    nativeWin = Boolean(M.dynCall_iii(cfg.dynTestWin, 0, 0));
                } catch (e) {
                    return false;
                }
                for (const [faceName, wordIdx] of Object.entries(cfg.faceWords)) {
                    const strPtr = h32[wordIdx];
                    if (!strPtr) return false;
                    try {
                        facesSolved[faceName] = Boolean(M.dynCall_iiii(cfg.dynTestWinOne, 0, strPtr, 0));
                    } catch (e) {
                        return false;
                    }
                }
                window.__RUBIKS_BASELINE_EVENTS__.push({
                    state,
                    gameTime,
                    nativeWin,
                    facesSolved,
                    saveLine,
                    isLock: false,
                    controllSize: ctrl.size,
                    randomInter: ctrl.randomInter,
                    sawPostGamingLock,
                    loadingLockedFrames,
                });
                return true;
            }

            function tick() {
                try {
                    const ctx = readState();
                    if (ctx) {
                        if (ctx.state === 3) {
                            if (prevState !== 3) {
                                pendingBaseline = false;
                                sawPostGamingLock = false;
                                loadingLockedFrames = 0;
                            }
                            const ctrl = readControll(ctx.M, ctx.h32);
                            if (ctrl && ctrl.isLock) {
                                loadingLockedFrames++;
                            }
                        } else if (ctx.state === 1 && prevState === 3) {
                            pendingBaseline = true;
                            sawPostGamingLock = false;
                        } else if (ctx.state !== 1) {
                            pendingBaseline = false;
                            sawPostGamingLock = false;
                            loadingLockedFrames = 0;
                        }
                        if (pendingBaseline && ctx.state === 1) {
                            if (tryCaptureBaseline(ctx)) {
                                pendingBaseline = false;
                                sawPostGamingLock = false;
                            }
                        }
                        window.__RUBIKS_WATCHER_PENDING__ = pendingBaseline;
                        prevState = ctx.state;
                    }
                } catch (e) {}
                window.requestAnimationFrame(tick);
            }
            window.requestAnimationFrame(tick);
        }""",
        cfg,
    )


async def drain_baseline_events(page: Page) -> list[Any]:
    events = await page.evaluate(
        """() => {
            if (!Array.isArray(window.__RUBIKS_BASELINE_EVENTS__)) return [];
            return window.__RUBIKS_BASELINE_EVENTS__.splice(0);
        }"""
    )
    return events if isinstance(events, list) else []


async def is_watcher_pending(page: Page) -> bool:
    return bool(await page.evaluate("() => Boolean(window.__RUBIKS_WATCHER_PENDING__)"))


async def probe_raw_state(page: Page, cfg: dict[str, Any]) -> tuple[CubeSnapshot | None, str | None]:
    """Read live Unity IL2CPP state and return `(CubeSnapshot, None)` or `(None, error_detail)`."""
    try:
        raw = await page.evaluate(
            """(cfg) => {
                const inst = window.gameInstance;
                if (!inst || !inst.Module || !inst.Module.HEAP32 || !inst.Module.HEAPF32) {
                    return { error: "Unity Module not initialized" };
                }
                const M = inst.Module;
                const h32 = M.HEAP32;
                const f32 = M.HEAPF32;
                const cls = h32[cfg.creatorWord];
                if (!cls) return { error: "Creator class pointer null" };
                const sf = h32[(cls + 80) >> 2];
                if (!sf) return { error: "Creator static_fields null" };

                const state = h32[sf >> 2];
                const gameTime = f32[(sf + 4) >> 2];

                let nativeWin = false;
                let facesSolved = {};
                let saveLine = "";
                let isLock = null;
                let controllSize = null;
                let randomInter = null;

                function readControll() {
                    try {
                        const mi = h32[cfg.controllGetCompWord];
                        if (!mi) return null;
                        const rgctx = h32[(mi + 24) >> 2];
                        if (!rgctx) return null;
                        const ctrlType = M.dynCall_iiii(cfg.dynTypeGetTypeFromHandle, 0, rgctx, 0);
                        if (!ctrlType) return null;
                        const arr = M.dynCall_iiii(cfg.dynFindObjectsOfType, 0, ctrlType, 0);
                        if (!arr) return null;
                        const len = h32[(arr + 12) >> 2];
                        if (len <= 0) return null;
                        const ptr = h32[(arr + 16) >> 2];
                        if (!ptr) return null;
                        const size = h32[(ptr + cfg.controllSizeOffset) >> 2];
                        const rInter = h32[(ptr + cfg.controllRandomInterOffset) >> 2];
                        const lock = M.HEAPU8
                            ? (M.HEAPU8[ptr + cfg.controllIsLockOffset] !== 0)
                            : ((h32[(ptr + cfg.controllIsLockOffset) >> 2] & 0xFF) !== 0);
                        return { size, randomInter: rInter, isLock: lock };
                    } catch (e) {
                        return null;
                    }
                }

                if (state === 1 || state === 2) {
                    const ctrl = readControll();
                    if (state === 1 && !ctrl) {
                        return { error: "Controll instance missing in Gaming state" };
                    }
                    if (ctrl) {
                        isLock = ctrl.isLock;
                        controllSize = ctrl.size;
                        randomInter = ctrl.randomInter;
                    } else {
                        isLock = false;
                    }
                    try {
                        nativeWin = Boolean(M.dynCall_iii(cfg.dynTestWin, 0, 0));
                    } catch (e) {
                        return { error: "dynCall TestWin failed: " + String(e) };
                    }
                    for (const [faceName, wordIdx] of Object.entries(cfg.faceWords)) {
                        const strPtr = h32[wordIdx];
                        if (!strPtr) {
                            return { error: "Face tag string pointer null for " + faceName };
                        }
                        try {
                            facesSolved[faceName] = Boolean(M.dynCall_iiii(cfg.dynTestWinOne, 0, strPtr, 0));
                        } catch (e) {
                            return { error: "dynCall TestWinOne failed for " + faceName + ": " + String(e) };
                        }
                    }
                    try {
                        window.__UNITY_SAVE_LINES__ = [];
                        M.dynCall_viii(cfg.dynSaveGame, 0, cfg.targetSize, 0);
                        if (window.__UNITY_SAVE_LINES__ && window.__UNITY_SAVE_LINES__.length > 0) {
                            saveLine = window.__UNITY_SAVE_LINES__[window.__UNITY_SAVE_LINES__.length - 1];
                        }
                    } catch (e) {
                        return { error: "dynCall SaveGame failed: " + String(e) };
                    }
                }
                return {
                    state,
                    gameTime,
                    nativeWin,
                    facesSolved,
                    saveLine,
                    isLock,
                    controllSize,
                    randomInter,
                    offlineGuardLog: window.__OFFLINE_GUARD_LOG__ || [],
                };
            }""",
            cfg,
        )
    except Exception as exc:
        return None, f"page_evaluate_failed: {exc}"
    if not raw or not isinstance(raw, dict):
        return None, "empty_or_non_dict_probe"
    if raw.get("error"):
        return None, str(raw.get("error"))
    return snapshot_from_raw(raw), None


async def apply_dev_fixture(page: Page, target_cube_size: int, fixture: dict[str, Any]) -> dict[str, Any]:
    """DEV-ONLY fixture helper for dual-end verifier self-checks (disabled in production)."""
    mode = str(fixture.get("mode", ""))
    size = int(fixture.get("cube_size", target_cube_size))

    if mode == "arm_solved_capture":
        return await page.evaluate(
            r"""(cfg) => {
                window.__DEV_SOLVED_CAPTURE__ = { armed: true, captured: false, captured_near: false };
                function isSnapped(line) {
                    if (!line || !line.startsWith("Save:")) return false;
                    const first = line.split(/\r?\n/)[0];
                    const entries = first.slice(5).trim().split(";").filter((s) => s.trim().length > 0);
                    let count = 0;
                    for (const e of entries) {
                        const p = e.split(":");
                        if (p.length !== 7) continue;
                        for (let k = 4; k <= 6; k++) {
                            const a = parseFloat(p[k]);
                            if (!Number.isFinite(a)) return false;
                            const r = Math.abs(((a % 90) + 90) % 90);
                            if (Math.min(r, 90 - r) > 0.5) return false;
                        }
                        count++;
                    }
                    return count >= 8;
                }
                function pollSolved() {
                    const stObj = window.__DEV_SOLVED_CAPTURE__;
                    if (stObj.captured && stObj.captured_near) return;
                    try {
                        const inst = window.gameInstance;
                        if (inst && inst.Module && inst.Module.HEAP32) {
                            const M = inst.Module;
                            const h32 = M.HEAP32;
                            const cls = h32[cfg.creatorWord];
                            const sf = cls ? h32[(cls + 80) >> 2] : 0;
                            const st = sf ? h32[sf >> 2] : -1;
                            if (st === 3 || st === 1) {
                                const win = Boolean(M.dynCall_iii(cfg.dynTestWin, 0, 0));
                                if (!stObj.captured && win) {
                                    window.__UNITY_SAVE_LINES__ = [];
                                    M.dynCall_viii(cfg.dynSaveGame, 0, 99, 0);
                                    const line = (window.__UNITY_SAVE_LINES__ || []).slice(-1)[0] || "";
                                    if (line.length > 50 && isSnapped(line)) {
                                        stObj.captured = true;
                                        stObj.state = st;
                                        stObj.win = true;
                                        stObj.len = line.length;
                                    }
                                } else if (stObj.captured && !stObj.captured_near && !win) {
                                    window.__UNITY_SAVE_LINES__ = [];
                                    M.dynCall_viii(cfg.dynSaveGame, 0, 98, 0);
                                    const line = (window.__UNITY_SAVE_LINES__ || []).slice(-1)[0] || "";
                                    if (line.length > 50 && isSnapped(line)) {
                                        stObj.captured_near = true;
                                        stObj.armed = false;
                                        stObj.near_len = line.length;
                                        return;
                                    }
                                }
                            }
                        }
                    } catch (e) {}
                    window.requestAnimationFrame(pollSolved);
                }
                window.requestAnimationFrame(pollSolved);
                return window.__DEV_SOLVED_CAPTURE__;
            }""",
            {
                "creatorWord": CREATOR_CLASS_WORD,
                "dynSaveGame": DYN_SAVE_GAME,
                "dynTestWin": DYN_TEST_WIN,
                "size": size,
            },
        )

    if mode == "get_solved_capture_status":
        return await page.evaluate("() => window.__DEV_SOLVED_CAPTURE__ || { captured: false }")

    if mode == "restore_saved_cube":
        trigger_win = bool(fixture.get("trigger_win_if_solved", False))
        slot = int(fixture.get("slot", 99))
        return await page.evaluate(
            """(cfg) => {
                const inst = window.gameInstance;
                const M = inst.Module;
                const h32 = M.HEAP32;
                const f32 = M.HEAPF32;
                const cls = h32[cfg.creatorWord];
                const sf = cls ? h32[(cls + 80) >> 2] : 0;
                const prevTime = sf ? f32[(sf + 4) >> 2] : 0;
                M.dynCall_viii(cfg.dynLoadGame, 0, cfg.slot, 0);
                if (sf && f32[(sf + 4) >> 2] < prevTime) {
                    f32[(sf + 4) >> 2] = prevTime;
                }
                const win = Boolean(M.dynCall_iii(cfg.dynTestWin, 0, 0));
                if (cfg.triggerWin && win && sf) {
                    h32[sf >> 2] = 2; // GameState.Win
                }
                return { loaded: true, slot: cfg.slot, nativeWin: win };
            }""",
            {
                "creatorWord": CREATOR_CLASS_WORD,
                "dynLoadGame": DYN_LOAD_GAME,
                "dynTestWin": DYN_TEST_WIN,
                "slot": slot,
                "triggerWin": trigger_win,
            },
        )

    if mode == "set_gaming_state":
        await page.evaluate(
            """(creatorWord) => {
                const inst = window.gameInstance;
                const h32 = inst.Module.HEAP32;
                const cls = h32[creatorWord];
                const sf = cls ? h32[(cls + 80) >> 2] : 0;
                if (sf) h32[sf >> 2] = 1;
                window.__RUBIKS_BASELINE_EVENTS__ = [];
            }""",
            CREATOR_CLASS_WORD,
        )
        return {"state": "Gaming"}

    if mode == "force_crash_state":
        await page.evaluate("window.gameInstance = null;")
        return {"forced_corrupt": True}

    raise ValueError(f"Unsupported dev fixture mode '{mode}'.")
