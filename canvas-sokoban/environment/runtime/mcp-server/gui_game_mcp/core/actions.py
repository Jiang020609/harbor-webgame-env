"""Action lifecycle states and strict pre-dispatch parameter validation."""

from __future__ import annotations

import math
from enum import Enum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..config import RuntimeConfig


class ActionPhase(str, Enum):
    """Execution lifecycle for a GUI action:
    VALIDATED -> DISPATCHED -> RECORDED -> COMPLETED.

    Once an action reaches DISPATCHED, input has been delivered to the browser
    and is charged to the budget regardless of post-input recording errors."""

    VALIDATED = "VALIDATED"
    DISPATCHED = "DISPATCHED"
    RECORDED = "RECORDED"
    COMPLETED = "COMPLETED"


ALLOWED_MOUSE_BUTTONS = {"left", "right", "middle"}
ALLOWED_MODIFIERS = {"Alt", "Control", "Meta", "Shift"}
ALLOWED_BATCH_KINDS = {"click", "move", "drag", "scroll", "key_press", "key_down", "key_up", "wait"}

# Normalize friendly key aliases (case-insensitive) to canonical Playwright key names
KEY_ALIASES = {
    "up": "ArrowUp",
    "down": "ArrowDown",
    "left": "ArrowLeft",
    "right": "ArrowRight",
    "arrowup": "ArrowUp",
    "arrowdown": "ArrowDown",
    "arrowleft": "ArrowLeft",
    "arrowright": "ArrowRight",
    "arrow_up": "ArrowUp",
    "arrow_down": "ArrowDown",
    "arrow_left": "ArrowLeft",
    "arrow_right": "ArrowRight",
    "esc": "Escape",
    "escape": "Escape",
    "enter": "Enter",
    "return": "Enter",
    "tab": "Tab",
    "space": " ",
    "spacebar": " ",
    "ctrl": "Control",
    "control": "Control",
    "shift": "Shift",
    "alt": "Alt",
    "meta": "Meta",
    "cmd": "Meta",
    "del": "Delete",
    "delete": "Delete",
    "bs": "Backspace",
    "backspace": "Backspace",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "PageUp",
    "page_up": "PageUp",
    "pagedown": "PageDown",
    "page_down": "PageDown",
    "capslock": "CapsLock",
    **{f"f{n}": f"F{n}" for n in range(1, 13)},
    **{f"digit{n}": f"Digit{n}" for n in range(10)},
    **{f"numpad{n}": f"Numpad{n}" for n in range(10)},
    **{f"key{ch}": f"Key{ch.upper()}" for ch in "abcdefghijklmnopqrstuvwxyz"},
}

ALLOWED_NAMED_KEYS = set(KEY_ALIASES.values()) | {
    "NumpadAdd",
    "NumpadSubtract",
    "NumpadMultiply",
    "NumpadDivide",
    "NumpadEnter",
    "NumpadDecimal",
    "ShiftLeft",
    "ShiftRight",
    "ControlLeft",
    "ControlRight",
    "AltLeft",
    "AltRight",
    "MetaLeft",
    "MetaRight",
}


def require_int(val: Any, name: str) -> int:
    if isinstance(val, bool):
        raise ValueError(f"{name} must be an integer, not boolean.")
    if isinstance(val, int):
        return val
    if isinstance(val, float) and math.isfinite(val) and val.is_integer():
        return int(val)
    raise ValueError(f"{name} must be an integer.")


def validate_point(x: Any, y: Any, viewport_w: int, viewport_h: int, name: str = "point") -> tuple[int, int]:
    if isinstance(x, bool) or isinstance(y, bool):
        raise ValueError(f"{name} coordinates must be numeric, not boolean.")
    try:
        fx, fy = float(x), float(y)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} coordinates must be finite numbers.") from exc
    if not (math.isfinite(fx) and math.isfinite(fy)):
        raise ValueError(f"{name} coordinates must be finite numbers.")
    ix, iy = int(round(fx)), int(round(fy))
    if not (0 <= ix < viewport_w and 0 <= iy < viewport_h):
        raise ValueError(
            f"{name} ({ix}, {iy}) is out of viewport bounds [0..{viewport_w - 1}, 0..{viewport_h - 1}]."
        )
    return ix, iy


def normalize_key(key: Any) -> str:
    if not isinstance(key, str) or len(key) == 0:
        raise ValueError("key must be a non-empty string.")
    if key == " ":
        return " "
    if len(key) > 32:
        raise ValueError("key name exceeds maximum length (32).")
    raw = key.strip()
    if not raw:
        raise ValueError("key must be a non-empty string.")
    lower = raw.lower()
    if lower in KEY_ALIASES:
        return KEY_ALIASES[lower]
    if raw in ALLOWED_NAMED_KEYS:
        return raw
    if len(raw) == 1 and 0x20 <= ord(raw) <= 0x7E:
        return raw
    raise ValueError(f"Unsupported key '{raw[:24]}'.")


def validate_action(raw: dict[str, Any], config: RuntimeConfig) -> dict[str, Any]:
    """Validate and normalize a raw GUI action dict before any state or budget mutation."""
    if not isinstance(raw, dict):
        raise ValueError("Action must be a JSON object.")
    kind = str(raw.get("type", "")).strip().lower()
    if kind not in ALLOWED_BATCH_KINDS:
        raise ValueError(f"Unsupported action type '{kind}'. Allowed: {sorted(ALLOWED_BATCH_KINDS)}")

    vw, vh = config.viewport_width, config.viewport_height
    max_wait = config.max_wait_ms

    if kind == "click":
        x, y = validate_point(raw.get("x"), raw.get("y"), vw, vh, "click")
        button = str(raw.get("button", "left")).lower()
        if button not in ALLOWED_MOUSE_BUTTONS:
            raise ValueError(f"Invalid mouse button '{button}'.")
        hold_ms = require_int(raw.get("hold_ms", 80), "hold_ms")
        clicks = require_int(raw.get("clicks", 1), "clicks")
        wait_after_ms = require_int(raw.get("wait_after_ms", 400), "wait_after_ms")
        if not (10 <= hold_ms <= 3000):
            raise ValueError("hold_ms must be within [10, 3000].")
        if not (1 <= clicks <= 3):
            raise ValueError("clicks must be within [1, 3].")
        if not (0 <= wait_after_ms <= max_wait):
            raise ValueError(f"wait_after_ms must be within [0, {max_wait}].")
        return {
            "type": "click",
            "x": x,
            "y": y,
            "button": button,
            "hold_ms": hold_ms,
            "clicks": clicks,
            "wait_after_ms": wait_after_ms,
        }

    if kind == "move":
        x, y = validate_point(raw.get("x"), raw.get("y"), vw, vh, "move")
        steps = require_int(raw.get("steps", 5), "steps")
        wait_after_ms = require_int(raw.get("wait_after_ms", 150), "wait_after_ms")
        if not (1 <= steps <= 30):
            raise ValueError("steps must be within [1, 30].")
        if not (0 <= wait_after_ms <= max_wait):
            raise ValueError(f"wait_after_ms must be within [0, {max_wait}].")
        return {"type": "move", "x": x, "y": y, "steps": steps, "wait_after_ms": wait_after_ms}

    if kind == "drag":
        sx, sy = validate_point(raw.get("start_x"), raw.get("start_y"), vw, vh, "drag start")
        ex, ey = validate_point(raw.get("end_x"), raw.get("end_y"), vw, vh, "drag end")
        button = str(raw.get("button", "left")).lower()
        if button not in ("left", "right"):
            raise ValueError(f"Invalid drag button '{button}'. Use 'left' or 'right'.")
        duration_ms = require_int(raw.get("duration_ms", 450), "duration_ms")
        steps = require_int(raw.get("steps", 16), "steps")
        wait_after_ms = require_int(raw.get("wait_after_ms", 650), "wait_after_ms")
        if not (50 <= duration_ms <= config.max_drag_duration_ms):
            raise ValueError(f"duration_ms must be within [50, {config.max_drag_duration_ms}].")
        if not (2 <= steps <= 60):
            raise ValueError("steps must be within [2, 60].")
        if not (0 <= wait_after_ms <= max_wait):
            raise ValueError(f"wait_after_ms must be within [0, {max_wait}].")
        return {
            "type": "drag",
            "start_x": sx,
            "start_y": sy,
            "end_x": ex,
            "end_y": ey,
            "button": button,
            "duration_ms": duration_ms,
            "steps": steps,
            "wait_after_ms": wait_after_ms,
        }

    if kind == "scroll":
        x, y = validate_point(raw.get("x"), raw.get("y"), vw, vh, "scroll")
        dx = require_int(raw.get("delta_x", 0), "delta_x")
        dy = require_int(raw.get("delta_y", 0), "delta_y")
        if abs(dx) > 5000 or abs(dy) > 5000:
            raise ValueError("Scroll delta magnitude must be <= 5000.")
        wait_after_ms = require_int(raw.get("wait_after_ms", 300), "wait_after_ms")
        if not (0 <= wait_after_ms <= max_wait):
            raise ValueError(f"wait_after_ms must be within [0, {max_wait}].")
        return {"type": "scroll", "x": x, "y": y, "delta_x": dx, "delta_y": dy, "wait_after_ms": wait_after_ms}

    if kind == "key_press":
        key = normalize_key(raw.get("key"))
        mods_raw = raw.get("modifiers") or []
        if not isinstance(mods_raw, list):
            raise ValueError("modifiers must be a list of strings.")
        mods: list[str] = []
        seen_mods: set[str] = set()
        for m in mods_raw:
            nm = normalize_key(m)
            if nm not in ALLOWED_MODIFIERS:
                raise ValueError(f"Unsupported modifier '{m}'. Allowed: {sorted(ALLOWED_MODIFIERS)}")
            if nm != key and nm not in seen_mods:
                seen_mods.add(nm)
                mods.append(nm)
        hold_ms = require_int(raw.get("hold_ms", 80), "hold_ms")
        wait_after_ms = require_int(raw.get("wait_after_ms", 350), "wait_after_ms")
        if not (10 <= hold_ms <= 3000):
            raise ValueError("hold_ms must be within [10, 3000].")
        if not (0 <= wait_after_ms <= max_wait):
            raise ValueError(f"wait_after_ms must be within [0, {max_wait}].")
        return {
            "type": "key_press",
            "key": key,
            "modifiers": mods,
            "hold_ms": hold_ms,
            "wait_after_ms": wait_after_ms,
        }

    if kind == "key_down":
        return {"type": "key_down", "key": normalize_key(raw.get("key"))}

    if kind == "key_up":
        wait_after_ms = require_int(raw.get("wait_after_ms", 200), "wait_after_ms")
        if not (0 <= wait_after_ms <= max_wait):
            raise ValueError(f"wait_after_ms must be within [0, {max_wait}].")
        return {"type": "key_up", "key": normalize_key(raw.get("key")), "wait_after_ms": wait_after_ms}

    duration_ms = require_int(raw.get("duration_ms", 500), "duration_ms")
    if not (50 <= duration_ms <= max_wait):
        raise ValueError(f"duration_ms must be within [50, {max_wait}].")
    return {"type": "wait", "duration_ms": duration_ms}
