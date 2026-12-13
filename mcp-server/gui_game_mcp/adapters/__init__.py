"""Backward-compatible adapter package re-exporting `gui_game_mcp.games`."""

from ..games import EvaluationResult, GameTelemetryAdapter, create_adapter

__all__ = ["EvaluationResult", "GameTelemetryAdapter", "create_adapter"]
