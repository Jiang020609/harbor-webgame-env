"""Abstract interface for read-only game verifier adapters.

Adapters run inside the isolated `game-runtime` container. Their outputs are kept
out of MCP tool responses and exposed only through the authenticated verifier API.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from playwright.async_api import Page


@dataclass
class EvaluationResult:
    healthy: bool
    reward: float | None  # None when unhealthy (verifier exits non-zero rather than writing 0.0)
    reason: str
    metrics: dict[str, Any] = field(default_factory=dict)


class GameTelemetryAdapter(ABC):
    """Per-game runtime state inspector and objective scorer."""

    name: str = "base"

    async def wait_until_ready(self, page: Page, timeout_ms: int = 30000) -> None:
        """Wait until the game engine finishes booting into its initial interactive screen."""
        return None

    async def on_boot_complete(self, page: Page) -> dict[str, Any]:
        """Record initial boot telemetry snapshot."""
        return {}

    async def on_after_action(self, page: Page, action_record: dict[str, Any]) -> dict[str, Any]:
        """Inspect read-only game state after a GUI action and update internal history."""
        return {}

    def progress_hud_hint(self) -> str:
        """Short optional status hint for the offline video HUD (never sent to the agent)."""
        return ""

    @abstractmethod
    async def evaluate(
        self,
        page: Page,
        runtime_healthy: bool,
        crash_reason: str | None,
        action_count: int,
    ) -> EvaluationResult:
        """Compute objective reward in [0.0, 1.0], or healthy=False on runtime/evidence failure."""

    def export_telemetry(self) -> dict[str, Any]:
        """Return full append-only telemetry history for auditing."""
        return {"adapter": self.name}

    async def apply_dev_fixture(self, page: Page, fixture: dict[str, Any]) -> dict[str, Any]:
        """DEV-ONLY fixture hook (blocked unless ENABLE_DEV_FIXTURES=1)."""
        raise NotImplementedError(f"Adapter {self.name} does not implement dev fixtures.")
