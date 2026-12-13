"""Virtual-clock controller driving the injected `window.__VCLOCK__` shim."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from playwright.async_api import Page


class VirtualClockController:
    """Manages gated-rAF virtual clock pause, resume, and exact budget advancement."""

    def __init__(self, clock_mode: str = "virtual") -> None:
        self.clock_mode = clock_mode

    async def resume(self, page: Page | None) -> None:
        if page and not page.is_closed():
            await page.evaluate("window.__VCLOCK__ && window.__VCLOCK__.resume()")

    async def pause(self, page: Page | None) -> None:
        if page and not page.is_closed():
            await page.evaluate("window.__VCLOCK__ && window.__VCLOCK__.pause()")

    async def now_ms(self, page: Page | None) -> float:
        if page and not page.is_closed():
            try:
                val = await page.evaluate("window.__VCLOCK__ ? window.__VCLOCK__.now() : performance.now()")
                return float(val)
            except Exception:
                return 0.0
        return 0.0

    async def advance_ms(
        self,
        page: Page | None,
        duration_ms: float,
        *,
        should_stop: Callable[[], bool],
    ) -> float:
        """Advance game time by an exact virtual-clock budget, then auto-pause so
        subsequent screenshots, HUD encoding, and telemetry never leak game time."""
        if duration_ms <= 0 or page is None or page.is_closed():
            return await self.now_ms(page)
        if self.clock_mode != "virtual":
            await asyncio.sleep(duration_ms / 1000.0)
            return await self.now_ms(page)

        v_start = await self.now_ms(page)
        target = v_start + float(duration_ms)
        await page.evaluate("(t) => window.__VCLOCK__ && window.__VCLOCK__.resumeUntil(t)", target)
        max_wall = max(3.0, (duration_ms / 1000.0) * 12.0)
        deadline = time.monotonic() + max_wall
        try:
            while time.monotonic() < deadline:
                if should_stop():
                    break
                done = await page.evaluate("() => !window.__VCLOCK__ || window.__VCLOCK__.isPaused()")
                if done:
                    break
                await asyncio.sleep(0.015)
        finally:
            await self.pause(page)
        return await self.now_ms(page)
