"""Backward-compatible re-export shim for `gui_game_mcp.games.base`."""

from ..games.base import EvaluationResult, GameTelemetryAdapter

__all__ = ["EvaluationResult", "GameTelemetryAdapter"]
