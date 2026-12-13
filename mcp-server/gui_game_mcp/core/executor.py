"""GUI action executor with explicit phase transitions.

Each validated action advances through:
    VALIDATED -> DISPATCHED -> RECORDED -> COMPLETED

Once an action reaches DISPATCHED, budget and telemetry commitment happen in a
`finally` block so post-input screenshot or recording errors never grant free moves.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..recording.overlay import ActionOverlay
from .actions import ALLOWED_MODIFIERS, ActionPhase

if TYPE_CHECKING:
    from playwright.async_api import Page

    from ..config import RuntimeConfig
    from ..games.base import GameTelemetryAdapter
    from ..recording.recorder import GameplayRecorder
    from .budget import BudgetTracker
    from .clock import VirtualClockController


@dataclass
class _StepContext:
    step: int
    step_cost: int
    phase: ActionPhase = ActionPhase.VALIDATED
    preempted: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


class ActionExecutor:
    def __init__(
        self,
        *,
        config: RuntimeConfig,
        clock: VirtualClockController,
        budget: BudgetTracker,
        recorder: GameplayRecorder,
        adapter: GameTelemetryAdapter,
        action_log: list[dict[str, Any]],
        should_preempt: Callable[[], bool],
        capture_record_frame: Callable[[], Awaitable[bytes]],
        capture_and_save_frame: Callable[[int], Awaitable[bytes]],
        safe_metadata: Callable[[dict[str, Any] | None], dict[str, Any]],
        get_last_png: Callable[[], bytes | None],
    ) -> None:
        self.config = config
        self.clock = clock
        self.budget = budget
        self.recorder = recorder
        self.adapter = adapter
        self.action_log = action_log
        self._should_preempt = should_preempt
        self._capture_record_frame = capture_record_frame
        self._capture_and_save_frame = capture_and_save_frame
        self._safe_metadata = safe_metadata
        self._get_last_png = get_last_png
        self._handlers: dict[str, Callable[[Page, dict[str, Any], _StepContext], Awaitable[None]]] = {
            "click": self._run_click,
            "move": self._run_move,
            "drag": self._run_drag,
            "scroll": self._run_scroll,
            "key_press": self._run_key_press,
            "key_down": self._run_key_down,
            "key_up": self._run_key_up,
            "wait": self._run_wait,
        }

    async def settle_and_record(
        self,
        page: Page,
        wait_ms: int,
        overlay_base: ActionOverlay,
        capture_interval_ms: int = 160,
    ) -> bytes:
        """Advance virtual game time by wait_ms while keeping the clock paused during
        frame capture and overlay rendering."""
        wait_ms = max(0, min(int(wait_ms), self.config.max_wait_ms))
        frame_ms = 1000.0 / max(1, self.recorder.fps)
        v_start = await self.clock.now_ms(page)
        v_target = v_start + float(wait_ms)
        v_cur = v_start
        v_prev = v_start
        last_frame: bytes | None = None

        while not self._should_preempt():
            rem = v_target - v_cur
            if rem <= 0.5:
                break
            chunk = min(float(capture_interval_ms), rem)
            v_now = await self.clock.advance_ms(page, chunk, should_stop=self._should_preempt)
            if self._should_preempt():
                break
            last_frame = await self._capture_record_frame()
            rep = max(1, min(15, int(round(max(1.0, v_now - v_prev) / frame_ms))))
            v_prev = v_now
            overlay_base.virtual_time_ms = v_now
            overlay_base.phase = min(1.0, (v_now - v_start) / max(1.0, float(wait_ms)))
            overlay_base.progress_hint = self.adapter.progress_hud_hint()
            self.recorder.add_frame(last_frame, overlay_base, repeat=rep)
            if v_now <= v_cur + 0.01:
                break
            v_cur = v_now

        if last_frame is None and not self._should_preempt():
            last_frame = await self._capture_record_frame()
            overlay_base.virtual_time_ms = await self.clock.now_ms(page)
            overlay_base.progress_hint = self.adapter.progress_hud_hint()
            self.recorder.add_frame(last_frame, overlay_base, repeat=2)
        return last_frame or self._get_last_png() or b""

    async def _make_overlay(self, page: Page, step: int, label: str, kind: str, **kwargs: Any) -> ActionOverlay:
        return ActionOverlay(
            step=step,
            label=label,
            kind=kind,
            virtual_time_ms=await self.clock.now_ms(page),
            progress_hint=self.adapter.progress_hud_hint(),
            **kwargs,
        )

    async def _run_click(self, page: Page, spec: dict[str, Any], ctx: _StepContext) -> None:
        x, y, btn = spec["x"], spec["y"], spec["button"]
        ov = await self._make_overlay(page, ctx.step, f"click({x},{y}, {btn})", "click", x=x, y=y, phase=0.1)
        await page.mouse.move(x, y)

        clicks_done = 0
        for idx in range(spec["clicks"]):
            if self._should_preempt():
                ctx.preempted = True
                break
            ctx.phase = ActionPhase.DISPATCHED
            await page.mouse.down(button=btn)
            clicks_done += 1
            try:
                if spec["hold_ms"] > 160:
                    await self.settle_and_record(page, spec["hold_ms"], ov)
                else:
                    v_now = await self.clock.advance_ms(page, spec["hold_ms"], should_stop=self._should_preempt)
                    if not self._should_preempt():
                        frame = await self._capture_record_frame()
                        frame_ms = 1000.0 / max(1, self.recorder.fps)
                        rep = max(1, min(30, int(round(max(frame_ms, float(spec["hold_ms"])) / frame_ms))))
                        ov.phase = 0.45
                        ov.virtual_time_ms = v_now
                        self.recorder.add_frame(frame, ov, repeat=rep)
            finally:
                await page.mouse.up(button=btn)
            if self._should_preempt():
                ctx.preempted = True
                break
            if idx + 1 < spec["clicks"]:
                await self.clock.advance_ms(page, 60, should_stop=self._should_preempt)
                if self._should_preempt():
                    ctx.preempted = True
                    break

        if clicks_done > 0 and ctx.preempted:
            ctx.meta = {
                "preempted": True,
                "partial": clicks_done < spec["clicks"],
                "completed_clicks": clicks_done,
                "requested_clicks": spec["clicks"],
            }
            return
        if clicks_done > 0:
            if spec["wait_after_ms"] == 0:
                await self.clock.advance_ms(page, 20, should_stop=self._should_preempt)
            await self.settle_and_record(page, spec["wait_after_ms"], ov)
            if self._should_preempt():
                ctx.preempted = True
                ctx.meta["preempted"] = True

    async def _run_move(self, page: Page, spec: dict[str, Any], ctx: _StepContext) -> None:
        x, y = spec["x"], spec["y"]
        ctx.phase = ActionPhase.DISPATCHED
        await page.mouse.move(x, y, steps=spec["steps"])
        if spec["wait_after_ms"] == 0:
            await self.clock.advance_ms(page, 20, should_stop=self._should_preempt)
        ov = await self._make_overlay(page, ctx.step, f"move({x},{y})", "move", x=x, y=y)
        await self.settle_and_record(page, spec["wait_after_ms"], ov)
        if self._should_preempt():
            ctx.preempted = True
            ctx.meta["preempted"] = True

    async def _run_drag(self, page: Page, spec: dict[str, Any], ctx: _StepContext) -> None:
        sx, sy, ex, ey = spec["start_x"], spec["start_y"], spec["end_x"], spec["end_y"]
        btn, steps = spec["button"], spec["steps"]
        step_ms = float(spec["duration_ms"]) / steps
        ov = await self._make_overlay(
            page, ctx.step, f"drag({sx},{sy}->{ex},{ey}, {btn})", "drag", x=sx, y=sy, end_x=ex, end_y=ey, phase=0.05
        )
        await page.mouse.move(sx, sy)
        await self.clock.advance_ms(page, 30, should_stop=self._should_preempt)
        if self._should_preempt():
            ctx.preempted = True
            return

        drag_steps_done = 0
        last_x, last_y = float(sx), float(sy)
        ctx.phase = ActionPhase.DISPATCHED
        await page.mouse.down(button=btn)
        try:
            await self.clock.advance_ms(page, 16, should_stop=self._should_preempt)
            capture_every = max(1, steps // 4)
            frame_ms = 1000.0 / max(1, self.recorder.fps)
            v_prev = await self.clock.now_ms(page)
            for i in range(1, steps + 1):
                if self._should_preempt():
                    ctx.preempted = True
                    break
                frac = i / steps
                cx = sx + (ex - sx) * frac
                cy = sy + (ey - sy) * frac
                await page.mouse.move(cx, cy)
                drag_steps_done = i
                last_x, last_y = cx, cy
                v_now = await self.clock.advance_ms(page, step_ms, should_stop=self._should_preempt)
                if self._should_preempt():
                    ctx.preempted = True
                    break
                if i % capture_every == 0 or i == steps:
                    frame = await self._capture_record_frame()
                    rep = max(1, min(6, int(round(max(1.0, v_now - v_prev) / frame_ms))))
                    v_prev = v_now
                    ov.phase = frac
                    ov.virtual_time_ms = v_now
                    self.recorder.add_frame(frame, ov, repeat=rep)
        finally:
            await page.mouse.up(button=btn)

        if ctx.preempted or drag_steps_done < steps:
            ctx.meta = {
                "preempted": True,
                "partial": drag_steps_done < steps,
                "completed_steps": drag_steps_done,
                "requested_steps": steps,
                "actual_end_x": round(last_x, 1),
                "actual_end_y": round(last_y, 1),
            }
            return

        if spec["wait_after_ms"] == 0:
            await self.clock.advance_ms(page, 20, should_stop=self._should_preempt)
        ov.phase = 1.0
        await self.settle_and_record(page, spec["wait_after_ms"], ov)
        if self._should_preempt():
            ctx.preempted = True
            ctx.meta["preempted"] = True

    async def _run_scroll(self, page: Page, spec: dict[str, Any], ctx: _StepContext) -> None:
        x, y = spec["x"], spec["y"]
        await page.mouse.move(x, y)
        ctx.phase = ActionPhase.DISPATCHED
        await page.mouse.wheel(spec["delta_x"], spec["delta_y"])
        if spec["wait_after_ms"] == 0:
            await self.clock.advance_ms(page, 20, should_stop=self._should_preempt)
        ov = await self._make_overlay(page, ctx.step, f"scroll({x},{y}, dy={spec['delta_y']})", "scroll", x=x, y=y)
        await self.settle_and_record(page, spec["wait_after_ms"], ov)

    async def _run_key_press(self, page: Page, spec: dict[str, Any], ctx: _StepContext) -> None:
        key = spec["key"]
        mods = spec["modifiers"]
        label = "+".join(mods + [key]) if mods else key
        pressed_mods: list[str] = []
        key_was_held = key in self.budget.held_keys or (
            key in ALLOWED_MODIFIERS and self.budget.is_modifier_held(key)
        )
        try:
            for mod in mods:
                if not self.budget.is_modifier_held(mod):
                    ctx.phase = ActionPhase.DISPATCHED
                    await page.keyboard.down(mod)
                    pressed_mods.append(mod)
            ctx.phase = ActionPhase.DISPATCHED
            if key_was_held:
                await self.clock.advance_ms(page, spec["hold_ms"], should_stop=self._should_preempt)
            else:
                await page.keyboard.down(key)
                try:
                    await self.clock.advance_ms(page, spec["hold_ms"], should_stop=self._should_preempt)
                finally:
                    await page.keyboard.up(key)
        finally:
            for mod in reversed(pressed_mods):
                await page.keyboard.up(mod)

        if not self._should_preempt():
            if spec["wait_after_ms"] == 0:
                await self.clock.advance_ms(page, 20, should_stop=self._should_preempt)
            ov = await self._make_overlay(page, ctx.step, f"key({label})", "key")
            await self.settle_and_record(page, spec["wait_after_ms"], ov)

    async def _run_key_down(self, page: Page, spec: dict[str, Any], ctx: _StepContext) -> None:
        key = spec["key"]
        ctx.phase = ActionPhase.DISPATCHED
        await page.keyboard.down(key)
        self.budget.held_keys.add(key)
        ov = await self._make_overlay(page, ctx.step, f"key_down({key})", "key")
        await self.settle_and_record(page, 100, ov)

    async def _run_key_up(self, page: Page, spec: dict[str, Any], ctx: _StepContext) -> None:
        key = spec["key"]
        ctx.phase = ActionPhase.DISPATCHED
        await page.keyboard.up(key)
        self.budget.held_keys.discard(key)
        eff_wait = min(spec["wait_after_ms"], 100) if ctx.step_cost == 0 else spec["wait_after_ms"]
        if eff_wait == 0:
            await self.clock.advance_ms(page, 20, should_stop=self._should_preempt)
        ov = await self._make_overlay(page, ctx.step, f"key_up({key})", "key")
        await self.settle_and_record(page, eff_wait, ov)

    async def _run_wait(self, page: Page, spec: dict[str, Any], ctx: _StepContext) -> None:
        ov = await self._make_overlay(page, ctx.step, f"wait({spec['duration_ms']}ms)", "wait")
        ctx.phase = ActionPhase.DISPATCHED
        await self.settle_and_record(page, spec["duration_ms"], ov)

    async def execute_sequence(
        self,
        page: Page,
        specs: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], bytes | None]:
        executed_count = 0
        last_action: str | None = None
        preempted = False

        if self.config.clock_mode != "virtual":
            await self.clock.resume(page)

        for spec in specs:
            if self._should_preempt():
                preempted = True
                break
            step_cost = self.budget.step_cost_for(spec)
            if not self.budget.can_afford_step(step_cost):
                break

            ctx = _StepContext(step=self.budget.step_count + 1, step_cost=step_cost)
            kind = spec["type"]
            t0 = time.time()
            action_exc: Exception | None = None

            try:
                await self._handlers[kind](page, spec, ctx)
            except Exception as exc:
                action_exc = exc
                raise
            finally:
                # Commit budget and log once input is dispatched, even if post-input capture fails.
                if ctx.phase == ActionPhase.DISPATCHED:
                    if (ctx.preempted or self._should_preempt()) and "preempted" not in ctx.meta:
                        ctx.meta["preempted"] = True
                    if action_exc is not None:
                        ctx.meta["post_input_error"] = str(action_exc)[:240]
                    self.budget.commit_dispatched(ctx.step, ctx.step_cost)
                    executed_count += 1
                    last_action = kind
                    try:
                        vms = round(await self.clock.now_ms(page), 1)
                    except Exception:
                        vms = -1.0
                    rec: dict[str, Any] = {
                        "step": ctx.step,
                        "wall_ts": round(time.time(), 3),
                        "elapsed_ms": round((time.time() - t0) * 1000.0, 1),
                        "virtual_time_ms": vms,
                        "spec": spec,
                        "phase": ActionPhase.RECORDED.value,
                        **ctx.meta,
                    }
                    self.action_log.append(rec)
                    ctx.phase = ActionPhase.RECORDED
                    try:
                        await self.adapter.on_after_action(page, rec)
                    except Exception:
                        if action_exc is None:
                            raise
                    if action_exc is None:
                        rec["phase"] = ActionPhase.COMPLETED.value
                        ctx.phase = ActionPhase.COMPLETED

            if ctx.phase == ActionPhase.VALIDATED or ctx.preempted or self._should_preempt():
                preempted = True
                break

        vnow = await self.clock.now_ms(page)
        if preempted:
            await self.clock.pause(page)
            return self._safe_metadata(
                {
                    "executed_count": executed_count,
                    "requested_count": len(specs),
                    "last_action": last_action,
                    "preempted_for_verification": True,
                    "partial_last_action": bool(self.action_log and self.action_log[-1].get("partial")),
                    "virtual_time_ms": round(vnow, 1),
                }
            ), self._get_last_png()

        final_png = await self._capture_and_save_frame(self.budget.step_count)
        vnow = await self.clock.now_ms(page)
        self.recorder.add_frame(
            final_png,
            ActionOverlay(
                step=self.budget.step_count,
                label=f"SETTLED ({last_action})",
                kind="observe",
                virtual_time_ms=vnow,
                progress_hint=self.adapter.progress_hud_hint(),
            ),
            repeat=max(5, int(self.config.record_fps * 0.4)),
        )
        await self.clock.pause(page)
        return self._safe_metadata(
            {
                "executed_count": executed_count,
                "requested_count": len(specs),
                "last_action": last_action,
                "preempted_for_verification": False,
                "virtual_time_ms": round(vnow, 1),
            }
        ), final_png
