"""Core runtime package: virtual clock, action validation, budget accounting, executor, and session."""

from __future__ import annotations

from typing import Any

from .actions import (
    ALLOWED_BATCH_KINDS,
    ALLOWED_MODIFIERS,
    ALLOWED_MOUSE_BUTTONS,
    ALLOWED_NAMED_KEYS,
    KEY_ALIASES,
    ActionPhase,
    normalize_key,
    validate_action,
)
from .budget import BudgetTracker
from .clock import VirtualClockController

__all__ = [
    "ActionPhase",
    "ALLOWED_BATCH_KINDS",
    "ALLOWED_MODIFIERS",
    "ALLOWED_MOUSE_BUTTONS",
    "ALLOWED_NAMED_KEYS",
    "KEY_ALIASES",
    "normalize_key",
    "validate_action",
    "BudgetTracker",
    "VirtualClockController",
    "ActionExecutor",
    "BrowserGameSession",
]


def __getattr__(name: str) -> Any:
    if name == "BrowserGameSession":
        from .session import BrowserGameSession

        return BrowserGameSession
    if name == "ActionExecutor":
        from .executor import ActionExecutor

        return ActionExecutor
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
