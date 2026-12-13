"""Game adapter registry and factory (strictly invisible to MCP clients)."""

from __future__ import annotations

import importlib
import inspect
import re
from typing import TYPE_CHECKING

from .base import EvaluationResult, GameTelemetryAdapter

if TYPE_CHECKING:
    from ..config import RuntimeConfig


def _find_adapter_subclass(mod: object, mod_name: str) -> type[GameTelemetryAdapter] | None:
    candidates = [
        obj
        for _, obj in inspect.getmembers(mod, inspect.isclass)
        if issubclass(obj, GameTelemetryAdapter)
        and obj is not GameTelemetryAdapter
        and obj.__module__ == mod_name
    ]
    return candidates[0] if candidates else None


def create_adapter(config: RuntimeConfig) -> GameTelemetryAdapter:
    """Resolve built-in or dynamically added adapter by GAME_ADAPTER name."""
    name = config.game_adapter.strip()
    if name == "rubiks_3d":
        from .rubiks import RubiksCube3DAdapter

        return RubiksCube3DAdapter(
            target_cube_size=config.target_cube_size,
            dev_scramble_steps=config.dev_scramble_steps if config.enable_dev_fixtures else None,
        )
    if name == "sokoban_2d":
        from .sokoban import Sokoban2DAdapter

        return Sokoban2DAdapter(expected_seed=config.scramble_seed)

    if ":" in name:
        mod_path, cls_name = name.split(":", 1)
        mod = importlib.import_module(mod_path)
        cls = getattr(mod, cls_name, None)
        if not (isinstance(cls, type) and issubclass(cls, GameTelemetryAdapter) and cls is not GameTelemetryAdapter):
            raise ValueError(f"Adapter '{name}' is not a GameTelemetryAdapter subclass.")
        return cls()

    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", name):
        raise ValueError(f"Invalid GAME_ADAPTER identifier '{name}'.")

    for prefix in ("gui_game_mcp.games", "gui_game_mcp.adapters"):
        mod_path = f"{prefix}.{name}"
        try:
            mod = importlib.import_module(mod_path)
        except ModuleNotFoundError as exc:
            if exc.name == mod_path:
                continue
            raise
        cls = _find_adapter_subclass(mod, mod.__name__)
        if cls is not None:
            return cls()
        raise ValueError(f"Adapter module '{mod_path}' defines no GameTelemetryAdapter subclass.")

    raise ValueError(
        f"Unknown GAME_ADAPTER '{name}'. Provide gui_game_mcp.games.{name}, "
        f"gui_game_mcp.adapters.{name}, or module:ClassName."
    )


__all__ = ["GameTelemetryAdapter", "EvaluationResult", "create_adapter"]
