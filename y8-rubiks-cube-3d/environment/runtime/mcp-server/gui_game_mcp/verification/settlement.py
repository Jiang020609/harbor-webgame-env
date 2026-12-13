"""Virtual-time-bounded settlement helper for verifier evaluation."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from playwright.async_api import Page


async def settle_until_virtual_deadline(
    page: Page,
    check_done: Callable[[], Awaitable[bool]],
    *,
    target_virtual_ms: float = 8000.0,
    wall_cap_sec: float = 25.0,
    poll_interval_sec: float = 0.15,
) -> None:
    """Resume the gated virtual clock and poll `check_done()` until it returns True,
    `target_virtual_ms` of virtual game time has elapsed, or `wall_cap_sec` expires."""
    v_start = float(await page.evaluate("() => (window.__VCLOCK__ ? window.__VCLOCK__.now() : performance.now())"))
    wall_deadline = time.monotonic() + wall_cap_sec
    try:
        await page.evaluate("window.__VCLOCK__ && window.__VCLOCK__.resume()")
        while time.monotonic() < wall_deadline:
            await asyncio.sleep(poll_interval_sec)
            if await check_done():
                break
            v_now = float(
                await page.evaluate("() => (window.__VCLOCK__ ? window.__VCLOCK__.now() : performance.now())")
            )
            if v_now - v_start >= target_virtual_ms:
                break
    finally:
        try:
            await page.evaluate("window.__VCLOCK__ && window.__VCLOCK__.pause()")
        except Exception:
            pass
