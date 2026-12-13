"""Backward-compatible re-exports from `gui_game_mcp.core`."""

from .core import (
    ALLOWED_BATCH_KINDS,
    ALLOWED_MODIFIERS,
    ALLOWED_MOUSE_BUTTONS,
    ALLOWED_NAMED_KEYS,
    KEY_ALIASES,
    ActionExecutor,
    ActionPhase,
    BrowserGameSession,
    BudgetTracker,
    VirtualClockController,
)

__all__ = [
    "ActionPhase",
    "ActionExecutor",
    "BrowserGameSession",
    "BudgetTracker",
    "VirtualClockController",
    "ALLOWED_BATCH_KINDS",
    "ALLOWED_MODIFIERS",
    "ALLOWED_MOUSE_BUTTONS",
    "ALLOWED_NAMED_KEYS",
    "KEY_ALIASES",
]
