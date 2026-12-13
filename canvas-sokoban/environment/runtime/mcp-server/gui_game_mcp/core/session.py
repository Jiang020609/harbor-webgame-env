"""Isolated headless Chromium game session coordinating clock, budget, executor, and recorder."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import Browser, BrowserContext, Page, Route, async_playwright

from ..config import RuntimeConfig
from ..games.base import EvaluationResult, GameTelemetryAdapter
from ..recording import ActionOverlay, GameplayRecorder, add_coordinate_grid
from .actions import normalize_key, validate_action
from .budget import BudgetTracker
from .clock import VirtualClockController
from .executor import ActionExecutor


class BrowserGameSession:
    """Single isolated headless Chromium game session with virtual clock, budget, and recorder."""

    def __init__(self, config: RuntimeConfig, adapter: GameTelemetryAdapter) -> None:
        self.config = config
        self.adapter = adapter
        self.recorder = GameplayRecorder(config.recording_dir, fps=config.record_fps)
        self.clock = VirtualClockController(clock_mode=config.clock_mode)
        self.budget = BudgetTracker(max_actions=config.max_actions)

        self._lock = asyncio.Lock()
        self._verifier_waiting = 0
        self._verifier_preempt = asyncio.Event()
        self._playwright = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

        self.started = False
        self.healthy = False
        self.crash_reason: str | None = None
        self.finalized = False

        self.trial_nonce = secrets.token_hex(16)
        self.action_log: list[dict[str, Any]] = []
        self.blocked_external_requests: list[str] = []
        self.console_errors: list[str] = []
        self._last_png: bytes | None = None
        self._raw_video_path: Path | None = None
        self._boot_wall_time = 0.0

        self.executor = ActionExecutor(
            config=self.config,
            clock=self.clock,
            budget=self.budget,
            recorder=self.recorder,
            adapter=self.adapter,
            action_log=self.action_log,
            should_preempt=self._should_preempt,
            capture_record_frame=self._capture_record_frame,
            capture_and_save_frame=self._capture_and_save_frame,
            safe_metadata=self._safe_metadata,
            get_last_png=lambda: self._last_png,
        )

    # Compatibility accessors delegating cleanly to BudgetTracker
    @property
    def step_count(self) -> int:
        return self.budget.step_count

    @step_count.setter
    def step_count(self, value: int) -> None:
        self.budget.step_count = value

    @property
    def actions_used(self) -> int:
        return self.budget.actions_used

    @actions_used.setter
    def actions_used(self, value: int) -> None:
        self.budget.actions_used = value

    @property
    def held_keys(self) -> set[str]:
        return self.budget.held_keys

    @held_keys.setter
    def held_keys(self, value: set[str]) -> None:
        self.budget.held_keys = value

    def _should_preempt(self) -> bool:
        return self._verifier_preempt.is_set() or self.finalized

    async def start(self) -> None:
        async with self._lock:
            if self.started:
                return
            self.config.frames_dir.mkdir(parents=True, exist_ok=True)
            self.config.recording_dir.mkdir(parents=True, exist_ok=True)

            self._playwright = await async_playwright().start()
            launch_args = [
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--use-gl=angle",
                "--use-angle=swiftshader-webgl",
                "--enable-webgl",
                "--enable-unsafe-swiftshader",
                "--ignore-gpu-blocklist",
                "--autoplay-policy=no-user-gesture-required",
                "--disable-background-timer-throttling",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
                f"--window-size={self.config.viewport_width},{self.config.viewport_height}",
            ]
            self._browser = await self._playwright.chromium.launch(headless=True, args=launch_args)
            self._context = await self._browser.new_context(
                viewport={"width": self.config.viewport_width, "height": self.config.viewport_height},
                device_scale_factor=1,
                record_video_dir=str(self.recorder.raw_dir),
                record_video_size={"width": self.config.viewport_width, "height": self.config.viewport_height},
            )

            shim_path = Path(__file__).resolve().parent.parent / "clock_shim.js"
            shim_source = shim_path.read_text(encoding="utf-8")
            shim_cfg = json.dumps({"seed": self.config.scramble_seed, "clockMode": self.config.clock_mode})
            await self._context.add_init_script(f"window.__GUI_GAME_SHIM_CONFIG__ = {shim_cfg};\n{shim_source}")

            self._page = await self._context.new_page()
            self._page.set_default_timeout(15000)

            def _on_crash(*_args: Any) -> None:
                if not self.finalized:
                    self.healthy = False
                    self.crash_reason = "Chromium page crashed unexpectedly"

            def _on_close(*_args: Any) -> None:
                if not self.finalized:
                    self.healthy = False
                    if not self.crash_reason:
                        self.crash_reason = "Chromium page closed unexpectedly"

            def _on_pageerror(err: Any) -> None:
                self.console_errors.append(str(err))

            self._page.on("crash", _on_crash)
            self._page.on("close", _on_close)
            self._page.on("pageerror", _on_pageerror)

            await self._page.route("**/*", self._handle_route)
            self._boot_wall_time = time.time()
            await self._page.goto(self.config.game_url, wait_until="domcontentloaded", timeout=30000)
            await self.adapter.wait_until_ready(self._page, timeout_ms=45000)
            if self.config.boot_wait_ms > 0:
                await asyncio.sleep(self.config.boot_wait_ms / 1000.0)

            await self.adapter.on_boot_complete(self._page)
            vnow = await self.clock.now_ms(self._page)
            png = await self._capture_and_save_frame(step=0)
            self.recorder.add_frame(
                png,
                ActionOverlay(
                    step=0,
                    label="INITIAL SCREEN",
                    kind="boot",
                    virtual_time_ms=vnow,
                    progress_hint=self.adapter.progress_hud_hint(),
                ),
                repeat=max(8, int(self.config.record_fps * 0.8)),
            )
            await self.clock.pause(self._page)
            self.started = True
            self.healthy = True

    async def _handle_route(self, route: Route) -> None:
        url = route.request.url
        parsed = urlparse(url)
        if parsed.scheme in ("data", "blob", "about") or parsed.hostname in ("127.0.0.1", "localhost"):
            await route.continue_()
            return
        if parsed.hostname == "testrubikbuild.ucoz.ru":
            local_stub = self.config.game_assets_dir / "offline-audio" / os.path.basename(parsed.path)
            if local_stub.is_file():
                await route.fulfill(status=200, body=local_stub.read_bytes())
                return
        self.blocked_external_requests.append(url)
        await route.abort("blockedbyclient")

    async def _capture_png(self) -> bytes:
        assert self._page is not None
        png = await self._page.screenshot(type="png")
        self._last_png = png
        return png

    async def _capture_record_frame(self) -> bytes:
        assert self._page is not None
        try:
            return await self._page.screenshot(type="jpeg", quality=85)
        except TypeError:
            return await self._page.screenshot(type="png")

    async def _capture_and_save_frame(self, step: int, *, save_step: bool = True) -> bytes:
        png = await self._capture_png()
        if save_step:
            self._atomic_write(self.config.frames_dir / f"step_{step:04d}.png", png)
        self._atomic_write(self.config.frames_dir / "latest.png", png)
        return png

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)

    async def _virtual_now_ms(self) -> float:
        assert self._page is not None
        return await self.clock.now_ms(self._page)

    @staticmethod
    def _normalize_key(key: Any) -> str:
        return normalize_key(key)

    def _validate_action(self, raw: dict[str, Any]) -> dict[str, Any]:
        return validate_action(raw, self.config)

    def _check_ready_and_budget(self, cost: int) -> dict[str, Any] | None:
        if not self.started or not self.healthy or self._page is None or self._page.is_closed():
            return {
                "ok": False,
                "error": f"Game runtime is unavailable: {self.crash_reason or 'not started'}",
                "runtime_healthy": False,
            }
        return self.budget.check_budget(cost)

    def _safe_metadata(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "ok": True,
            "step": self.budget.step_count,
            "actions_used": self.budget.actions_used,
            "budget_remaining": self.budget.remaining,
            "viewport": [self.config.viewport_width, self.config.viewport_height],
            "frame_path": "/frames/latest.png",
            "clock_mode": self.config.clock_mode,
        }
        if extra:
            meta.update(extra)
        return meta

    async def _release_all_held_keys(self) -> None:
        if not self.budget.held_keys or self._page is None or self._page.is_closed():
            self.budget.held_keys.clear()
            return
        for key in list(self.budget.held_keys):
            try:
                await self._page.keyboard.up(key)
            except Exception:
                pass
        self.budget.held_keys.clear()

    async def _execute_validated_sequence(self, specs: list[dict[str, Any]]) -> tuple[dict[str, Any], bytes | None]:
        assert self._page is not None
        try:
            return await self.executor.execute_sequence(self._page, specs)
        except Exception as exc:
            if self._page is None or self._page.is_closed():
                self.healthy = False
                self.crash_reason = f"Page failure during action: {exc}"
            try:
                await self.clock.pause(self._page)
            except Exception:
                pass
            return {
                "ok": False,
                "error": f"Action execution error: {exc}",
                "runtime_healthy": self.healthy,
            }, self._last_png

    # Public game-agnostic GUI primitives

    async def observe(self, show_grid: bool = False) -> tuple[dict[str, Any], bytes | None]:
        if self._should_preempt():
            return {"ok": False, "error": "Session is settling for verification; observe aborted.", "preempted_for_verification": True}, self._last_png
        async with self._lock:
            if self._should_preempt():
                return {"ok": False, "error": "Session is settling for verification; observe aborted.", "preempted_for_verification": True}, self._last_png
            err = self._check_ready_and_budget(cost=0)
            if err:
                return err, self._last_png
            png = await self._capture_and_save_frame(self.budget.step_count, save_step=False)
            vnow = await self.clock.now_ms(self._page)
            out_png = add_coordinate_grid(png) if show_grid else png
            return self._safe_metadata({"action": "observe", "virtual_time_ms": round(vnow, 1)}), out_png

    async def click(self, x: int, y: int, button: str = "left", hold_ms: int = 80, clicks: int = 1, wait_after_ms: int = 400) -> tuple[dict[str, Any], bytes | None]:
        return await self._run_single_action({"type": "click", "x": x, "y": y, "button": button, "hold_ms": hold_ms, "clicks": clicks, "wait_after_ms": wait_after_ms})

    async def move(self, x: int, y: int, steps: int = 5, wait_after_ms: int = 150) -> tuple[dict[str, Any], bytes | None]:
        return await self._run_single_action({"type": "move", "x": x, "y": y, "steps": steps, "wait_after_ms": wait_after_ms})

    async def drag(self, start_x: int, start_y: int, end_x: int, end_y: int, button: str = "left", duration_ms: int = 450, steps: int = 16, wait_after_ms: int = 650) -> tuple[dict[str, Any], bytes | None]:
        return await self._run_single_action({"type": "drag", "start_x": start_x, "start_y": start_y, "end_x": end_x, "end_y": end_y, "button": button, "duration_ms": duration_ms, "steps": steps, "wait_after_ms": wait_after_ms})

    async def scroll(self, x: int, y: int, delta_x: int = 0, delta_y: int = 0, wait_after_ms: int = 300) -> tuple[dict[str, Any], bytes | None]:
        return await self._run_single_action({"type": "scroll", "x": x, "y": y, "delta_x": delta_x, "delta_y": delta_y, "wait_after_ms": wait_after_ms})

    async def key_press(self, key: str, modifiers: list[str] | None = None, hold_ms: int = 80, wait_after_ms: int = 350) -> tuple[dict[str, Any], bytes | None]:
        return await self._run_single_action({"type": "key_press", "key": key, "modifiers": modifiers or [], "hold_ms": hold_ms, "wait_after_ms": wait_after_ms})

    async def key_down(self, key: str) -> tuple[dict[str, Any], bytes | None]:
        return await self._run_single_action({"type": "key_down", "key": key})

    async def key_up(self, key: str, wait_after_ms: int = 200) -> tuple[dict[str, Any], bytes | None]:
        return await self._run_single_action({"type": "key_up", "key": key, "wait_after_ms": wait_after_ms})

    async def wait(self, duration_ms: int = 500) -> tuple[dict[str, Any], bytes | None]:
        return await self._run_single_action({"type": "wait", "duration_ms": duration_ms})

    async def execute_actions(self, actions: list[dict[str, Any]]) -> tuple[dict[str, Any], bytes | None]:
        if self._should_preempt():
            return {"ok": False, "error": "Session is settling for verification; batch aborted.", "preempted_for_verification": True}, self._last_png
        async with self._lock:
            if self._should_preempt():
                return {"ok": False, "error": "Session is settling for verification; batch aborted.", "preempted_for_verification": True}, self._last_png
            if not isinstance(actions, list) or len(actions) == 0:
                return {"ok": False, "error": "actions must be a non-empty list."}, self._last_png
            if len(actions) > self.config.max_batch_actions:
                return {"ok": False, "error": f"Batch size {len(actions)} exceeds limit {self.config.max_batch_actions}."}, self._last_png
            validated: list[dict[str, Any]] = []
            try:
                for idx, raw in enumerate(actions):
                    validated.append(validate_action(raw, self.config))
            except ValueError as exc:
                return {"ok": False, "error": f"Invalid action at index {idx}: {exc}"}, self._last_png
            err = self._check_ready_and_budget(cost=self.budget.sequence_cost(validated))
            if err:
                return err, self._last_png
            return await self._execute_validated_sequence(validated)

    async def _run_single_action(self, raw: dict[str, Any]) -> tuple[dict[str, Any], bytes | None]:
        if self._should_preempt():
            return {"ok": False, "error": "Session is settling for verification; action aborted.", "preempted_for_verification": True}, self._last_png
        async with self._lock:
            if self._should_preempt():
                return {"ok": False, "error": "Session is settling for verification; action aborted.", "preempted_for_verification": True}, self._last_png
            try:
                spec = validate_action(raw, self.config)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}, self._last_png
            err = self._check_ready_and_budget(cost=self.budget.sequence_cost([spec]))
            if err:
                return err, self._last_png
            return await self._execute_validated_sequence([spec])

    # Privileged verifier methods (exposed only on token-guarded loopback :8001)

    async def evaluate_for_verifier(self) -> EvaluationResult:
        self._verifier_waiting += 1
        self._verifier_preempt.set()
        try:
            async with self._lock:
                if not self.started or self._page is None or self._page.is_closed() or not self.healthy:
                    return EvaluationResult(
                        healthy=False,
                        reward=None,
                        reason=f"Runtime unhealthy: {self.crash_reason or 'browser not running'}",
                        metrics={
                            "actions_used": self.budget.actions_used,
                            "trial_nonce": self.trial_nonce,
                            "console_errors": self.console_errors[-10:],
                            "blocked_external_requests": self.blocked_external_requests[-20:],
                        },
                    )
                try:
                    await self._release_all_held_keys()
                    res = await self.adapter.evaluate(
                        page=self._page,
                        runtime_healthy=self.healthy,
                        crash_reason=self.crash_reason,
                        action_count=self.budget.actions_used,
                    )
                    res.metrics.setdefault("actions_used", self.budget.actions_used)
                    res.metrics.setdefault("step_count", self.budget.step_count)
                    res.metrics.setdefault("trial_nonce", self.trial_nonce)
                    res.metrics.setdefault("virtual_time_ms", round(await self.clock.now_ms(self._page), 1))
                    res.metrics.setdefault("blocked_external_count", len(self.blocked_external_requests))
                    res.metrics.setdefault("clock_mode", self.config.clock_mode)
                    res.metrics.setdefault("scramble_seed", self.config.scramble_seed)
                    return res
                except Exception as exc:
                    return EvaluationResult(
                        healthy=False,
                        reward=None,
                        reason=f"Verifier adapter evaluation failed: {exc}",
                        metrics={"actions_used": self.budget.actions_used, "trial_nonce": self.trial_nonce},
                    )
        finally:
            self._verifier_waiting -= 1
            if self._verifier_waiting == 0:
                self._verifier_preempt.clear()

    async def finalize_artifacts(self) -> dict[str, Any]:
        self._verifier_waiting += 1
        self._verifier_preempt.set()
        try:
            async with self._lock:
                if self._page and not self._page.is_closed() and self.healthy:
                    try:
                        final_png = await self._capture_and_save_frame(self.budget.step_count)
                        vnow = await self.clock.now_ms(self._page)
                        self.recorder.add_frame(
                            final_png,
                            ActionOverlay(
                                step=self.budget.step_count,
                                label="FINAL STATE",
                                kind="observe",
                                virtual_time_ms=vnow,
                                progress_hint=self.adapter.progress_hud_hint(),
                            ),
                            repeat=max(6, self.config.record_fps // 2),
                            force_final=True,
                        )
                    except Exception:
                        pass

                annotated_path = self.recorder.encode_annotated_mp4()
                annotated_sha256: str | None = None
                annotated_bytes: int | None = None
                if annotated_path and annotated_path.is_file():
                    raw_mp4 = annotated_path.read_bytes()
                    annotated_sha256 = hashlib.sha256(raw_mp4).hexdigest()
                    annotated_bytes = len(raw_mp4)

                telemetry_path = self.config.recording_dir / "telemetry.json"
                telemetry = {
                    "config": {
                        "adapter": self.config.game_adapter,
                        "viewport": [self.config.viewport_width, self.config.viewport_height],
                        "clock_mode": self.config.clock_mode,
                        "scramble_seed": self.config.scramble_seed,
                        "max_actions": self.config.max_actions,
                    },
                    "runtime": {
                        "trial_nonce": self.trial_nonce,
                        "healthy": self.healthy,
                        "crash_reason": self.crash_reason,
                        "step_count": self.budget.step_count,
                        "actions_used": self.budget.actions_used,
                        "blocked_external_requests": self.blocked_external_requests,
                        "console_errors": self.console_errors,
                        "annotated_frames": self.recorder.frame_index,
                        "annotated_video_sha256": annotated_sha256,
                        "annotated_video_bytes": annotated_bytes,
                    },
                    "adapter_telemetry": self.adapter.export_telemetry(),
                    "actions": self.action_log,
                }
                tel_bytes = json.dumps(telemetry, indent=2).encode("utf-8")
                telemetry_path.write_bytes(tel_bytes)
                telemetry_sha256 = hashlib.sha256(tel_bytes).hexdigest()

                artifacts: dict[str, str] = {}
                artifacts_sha256: dict[str, str] = {}
                if annotated_path and annotated_path.is_file() and annotated_sha256:
                    artifacts["gameplay_annotated.mp4"] = annotated_path.name
                    artifacts_sha256["gameplay_annotated.mp4"] = annotated_sha256
                artifacts["telemetry.json"] = telemetry_path.name
                artifacts_sha256["telemetry.json"] = telemetry_sha256
                return {
                    "ok": True,
                    "trial_nonce": self.trial_nonce,
                    "annotated_frames": self.recorder.frame_index,
                    "annotated_frames_dropped": self.recorder.frames_dropped,
                    "artifacts": artifacts,
                    "artifacts_sha256": artifacts_sha256,
                }
        finally:
            self._verifier_waiting -= 1
            if self._verifier_waiting == 0:
                self._verifier_preempt.clear()

    async def apply_dev_fixture(self, fixture: dict[str, Any]) -> dict[str, Any]:
        if not self.config.enable_dev_fixtures:
            raise PermissionError("Dev fixtures are disabled in production mode.")
        async with self._lock:
            assert self._page is not None
            await self.clock.resume(self._page)
            try:
                res = await self.adapter.apply_dev_fixture(self._page, fixture)
                await asyncio.sleep(0.25)
                await self._capture_and_save_frame(self.budget.step_count)
                return res
            finally:
                await self.clock.pause(self._page)

    async def close(self) -> None:
        async with self._lock:
            self.finalized = True
            for obj in (self._context, self._browser):
                if obj:
                    try:
                        await obj.close()
                    except Exception:
                        pass
            if self._playwright:
                try:
                    await self._playwright.stop()
                except Exception:
                    pass
