"""Domain tests: MCP core session, explicit ActionPhase lifecycle, BudgetTracker,
verifier preemption, modifier key chords, virtual clock determinism, and GameplayRecorder."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from ._helpers import ROOT, make_solid_png, playwright_and_recorder_stubs


def test_action_phase_and_budget_tracker_invariants() -> None:
    """Explicit ActionPhase (VALIDATED -> DISPATCHED -> RECORDED -> COMPLETED) and BudgetTracker
    enforce free key_up cap and strictly non-exceedable action budgets."""
    from gui_game_mcp.core.actions import ActionPhase
    from gui_game_mcp.core.budget import BudgetTracker

    assert [p.value for p in ActionPhase] == ["VALIDATED", "DISPATCHED", "RECORDED", "COMPLETED"]

    bt = BudgetTracker(max_actions=2)
    assert bt.remaining == 2 and bt.check_budget(1) is None
    assert bt.check_budget(3)["batch_exceeds_remaining_budget"] is True
    assert bt.check_budget(3)["budget_exhausted"] is False

    # First action charges 1, holds Shift
    bt.commit_dispatched(step=1, step_cost=1)
    bt.held_keys.add("Shift")
    assert bt.actions_used == 1 and bt.step_count == 1
    # Second action exhausts budget
    bt.commit_dispatched(step=2, step_cost=1)
    assert bt.actions_used == 2 and bt.remaining == 0

    # At 0 remaining budget, releasing a held key has cost 0, but releasing twice in one batch costs 1 (rejected)
    assert bt.sequence_cost([{"type": "key_up", "key": "Shift"}]) == 0
    assert bt.sequence_cost([{"type": "key_up", "key": "Shift"}, {"type": "key_up", "key": "Shift"}]) == 1
    assert bt.check_budget(1)["budget_exhausted"] is True

    # Releasing held key advances step_count without exceeding max_actions
    bt.commit_dispatched(step=3, step_cost=0)
    assert bt.actions_used == 2 and bt.step_count == 3


def test_mid_batch_verifier_preemption_and_virtual_clock_isolation() -> None:
    """A 20-action batch yields immediately when evaluate_for_verifier() arrives, and slow
    screenshots do not leak wall-clock time into wait(300)."""
    with playwright_and_recorder_stubs():
        from gui_game_mcp.core import BrowserGameSession
        from gui_game_mcp.config import RuntimeConfig
        from gui_game_mcp.games.base import EvaluationResult, GameTelemetryAdapter

        class _FakePage:
            def __init__(self, slow_screenshot_sec: float = 0.0) -> None:
                self._png = make_solid_png(1024, 768, (10, 20, 30))
                self._slow_screenshot_sec = slow_screenshot_sec
                self._vnow = 1000.0
                self._paused = True
                self._budget_until: float | None = None
                self._last_wall = time.monotonic()

            def _tick_clock(self) -> float:
                now = time.monotonic()
                if not self._paused:
                    delta_ms = max(0.0, (now - self._last_wall) * 1000.0)
                    if self._budget_until is not None and self._vnow + delta_ms >= self._budget_until:
                        self._vnow = self._budget_until
                        self._paused = True
                        self._budget_until = None
                    else:
                        self._vnow += delta_ms
                self._last_wall = now
                return self._vnow

            def is_closed(self) -> bool:
                return False

            async def evaluate(self, expr: str, arg: Any = None) -> Any:
                if "resumeUntil" in expr:
                    self._tick_clock()
                    target = float(arg)
                    if self._vnow >= target:
                        self._paused = True
                        self._budget_until = None
                    else:
                        self._budget_until = target
                        self._paused = False
                        self._last_wall = time.monotonic()
                    return None
                if "isPaused" in expr:
                    self._tick_clock()
                    return self._paused
                if ".pause()" in expr:
                    self._tick_clock()
                    self._paused = True
                    self._budget_until = None
                    return None
                if ".resume()" in expr:
                    self._paused = False
                    self._budget_until = None
                    self._last_wall = time.monotonic()
                    return None
                return self._tick_clock()

            async def screenshot(self, **_kw: Any) -> bytes:
                if self._slow_screenshot_sec > 0:
                    await asyncio.sleep(self._slow_screenshot_sec)
                return self._png

        class _PositiveAdapter(GameTelemetryAdapter):
            async def evaluate(self, page, runtime_healthy, crash_reason, action_count):
                return EvaluationResult(healthy=True, reward=0.3333, reason="level_1_cleared", metrics={"levels_cleared": 1})

        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = RuntimeConfig(
                    game_assets_dir=Path(tmp),
                    frames_dir=Path(tmp) / "frames",
                    recording_dir=Path(tmp) / "rec",
                    max_actions=120,
                    max_batch_actions=20,
                    max_wait_ms=10000,
                )
                sess = BrowserGameSession(cfg, _PositiveAdapter())
                sess.started = True
                sess.healthy = True
                sess._page = _FakePage()  # type: ignore[assignment]

                long_batch = [{"type": "wait", "duration_ms": 10000} for _ in range(20)]
                batch_task = asyncio.create_task(sess.execute_actions(long_batch))
                await asyncio.sleep(0.15)

                t0 = time.monotonic()
                ev = await sess.evaluate_for_verifier()
                elapsed = time.monotonic() - t0
                meta, _ = await batch_task

                assert ev.healthy is True and ev.reward == 0.3333
                assert elapsed < 1.0 and meta.get("preempted_for_verification") is True
                assert meta.get("executed_count", 99) < 20 and sess.actions_used < 20

                # Slow screenshot isolation: wait(300) advances virtual_time_ms by exactly 300ms
                sess2 = BrowserGameSession(cfg, _PositiveAdapter())
                sess2.started = True
                sess2.healthy = True
                sess2._page = _FakePage(slow_screenshot_sec=0.04)  # type: ignore[assignment]
                v_before = await sess2._virtual_now_ms()
                m_wait, _ = await sess2.wait(300)
                v_after = await sess2._virtual_now_ms()
                assert m_wait.get("ok") is True and abs((v_after - v_before) - 300.0) <= 5.0
                assert sess2.action_log[-1]["phase"] == "COMPLETED"

        asyncio.run(_run())


def test_mcp_schema_preemption_keys_and_budget() -> None:
    """structured_output=False on all 10 tools, clean click/drag preemption, key aliases,
    observe non-overwrite, duplicate key_up at 0 budget, and held-key release on verify."""
    tools_doc = json.loads((ROOT / "mcp-server" / "tools.json").read_text(encoding="utf-8"))
    assert tools_doc["tool_count"] == 10 and all("outputSchema" not in t for t in tools_doc["tools"])
    server_src = (ROOT / "mcp-server" / "gui_game_mcp" / "server.py").read_text(encoding="utf-8")
    assert server_src.count("@mcp.tool(structured_output=False)") == 10 and "@mcp.tool()" not in server_src

    with playwright_and_recorder_stubs():
        from gui_game_mcp.core import BrowserGameSession
        from gui_game_mcp.config import RuntimeConfig
        from gui_game_mcp.games.base import EvaluationResult, GameTelemetryAdapter

        class _InputTracker:
            def __init__(self) -> None:
                self.mouse_downs = 0
                self.mouse_ups = 0
                self.mouse_moves = 0
                self.keys_down: list[str] = []
                self.keys_up: list[str] = []

        class _MockMouse:
            def __init__(self, tr: _InputTracker) -> None:
                self._tr = tr

            async def move(self, _x: float, _y: float, **_kw: Any) -> None:
                self._tr.mouse_moves += 1

            async def down(self, **_kw: Any) -> None:
                self._tr.mouse_downs += 1

            async def up(self, **_kw: Any) -> None:
                self._tr.mouse_ups += 1

            async def wheel(self, _dx: int, _dy: int) -> None:
                pass

        class _MockKeyboard:
            def __init__(self, tr: _InputTracker) -> None:
                self._tr = tr

            async def down(self, key: str) -> None:
                self._tr.keys_down.append(key)

            async def up(self, key: str) -> None:
                self._tr.keys_up.append(key)

        class _MockPage:
            def __init__(self) -> None:
                self.tr = _InputTracker()
                self.mouse = _MockMouse(self.tr)
                self.keyboard = _MockKeyboard(self.tr)
                self._vnow = 0.0
                self._paused = True
                self._budget_until: float | None = None
                self._last_wall = time.monotonic()
                self._shot_n = 0

            def _tick(self) -> float:
                now = time.monotonic()
                if not self._paused:
                    delta = max(0.0, (now - self._last_wall) * 1000.0)
                    if self._budget_until is not None and self._vnow + delta >= self._budget_until:
                        self._vnow = self._budget_until
                        self._paused = True
                        self._budget_until = None
                    else:
                        self._vnow += delta
                self._last_wall = now
                return self._vnow

            def is_closed(self) -> bool:
                return False

            async def evaluate(self, expr: str, arg: Any = None) -> Any:
                if "resumeUntil" in expr:
                    self._tick()
                    self._budget_until = float(arg)
                    self._paused = False
                    self._last_wall = time.monotonic()
                    return None
                if "isPaused" in expr:
                    self._tick()
                    return self._paused
                if ".pause()" in expr:
                    self._tick()
                    self._paused = True
                    self._budget_until = None
                    return None
                if ".resume()" in expr:
                    self._paused = False
                    self._last_wall = time.monotonic()
                    return None
                return self._tick()

            async def screenshot(self, **_kw: Any) -> bytes:
                self._shot_n += 1
                return make_solid_png(1024, 768, ((self._shot_n * 17) & 0xFF, 40, 80))

        class _NoopAdp(GameTelemetryAdapter):
            async def evaluate(self, page, runtime_healthy, crash_reason, action_count):
                return EvaluationResult(healthy=True, reward=0.0, reason="ok", metrics={})

        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = RuntimeConfig(
                    game_assets_dir=Path(tmp),
                    frames_dir=Path(tmp) / "frames",
                    recording_dir=Path(tmp) / "rec",
                    max_actions=3,
                )

                # Preempt multi-click -> stops after 1st click
                s1 = BrowserGameSession(cfg, _NoopAdp())
                s1.started, s1.healthy = True, True
                p1 = _MockPage()
                s1._page = p1  # type: ignore[assignment]
                t_click = asyncio.create_task(s1.click(100, 100, clicks=3, hold_ms=3000, wait_after_ms=400))
                await asyncio.sleep(0.08)
                await s1.evaluate_for_verifier()
                m_c, _ = await t_click
                assert m_c.get("preempted_for_verification") is True
                assert p1.tr.mouse_downs == 1 and p1.tr.mouse_ups == 1

                # Preempt 60-step drag -> stops early and records partial metadata
                s2 = BrowserGameSession(cfg, _NoopAdp())
                s2.started, s2.healthy = True, True
                p2 = _MockPage()
                s2._page = p2  # type: ignore[assignment]
                t_drag = asyncio.create_task(s2.drag(100, 100, 500, 100, duration_ms=3000, steps=60, wait_after_ms=400))
                await asyncio.sleep(0.08)
                await s2.evaluate_for_verifier()
                m_d, _ = await t_drag
                assert m_d.get("preempted_for_verification") is True
                assert m_d.get("partial_last_action") is True
                assert p2.tr.mouse_downs == 1 and p2.tr.mouse_ups == 1 and p2.tr.mouse_moves < 15
                rec = s2.action_log[0]
                assert rec.get("preempted") is True and rec.get("partial") is True
                assert rec["completed_steps"] < 60 and rec["requested_steps"] == 60

                # Key aliases, invalid key rejection before budget, observe non-overwrite, free key_up cap
                s3 = BrowserGameSession(cfg, _NoopAdp())
                s3.started, s3.healthy = True, True
                p3 = _MockPage()
                s3._page = p3  # type: ignore[assignment]

                for bad_k in ("BadKeyName", "X" * 500, ""):
                    m_bad, _ = await s3.key_press(bad_k)
                    assert m_bad["ok"] is False and s3.actions_used == 0 and len(m_bad["error"]) < 120

                m_ent, _ = await s3.key_press("enter", hold_ms=20, wait_after_ms=0)
                assert m_ent["ok"] is True and p3.tr.keys_down[-1] == "Enter"
                step1_bytes = (cfg.frames_dir / "step_0001.png").read_bytes()

                m_obs, _ = await s3.observe(show_grid=False)
                assert m_obs["ok"] is True and (cfg.frames_dir / "step_0001.png").read_bytes() == step1_bytes

                m_over, _ = await s3.execute_actions([{"type": "wait", "duration_ms": 50} for _ in range(5)])
                assert m_over["ok"] is False and m_over.get("budget_exhausted") is False and m_over.get("batch_exceeds_remaining_budget") is True

                await s3.key_press(" ", hold_ms=20, wait_after_ms=0)
                await s3.key_down("shift")
                assert s3.actions_used == 3 and "Shift" in s3.held_keys

                m_dup_ku, _ = await s3.execute_actions([{"type": "key_up", "key": "shift", "wait_after_ms": 0}] * 2)
                assert m_dup_ku["ok"] is False and m_dup_ku.get("budget_exhausted") is True and s3.actions_used == 3

                m_ku, _ = await s3.key_up("shift", wait_after_ms=0)
                assert m_ku["ok"] is True and "Shift" not in s3.held_keys and s3.actions_used == 3

                m_ku2, _ = await s3.key_up("shift", wait_after_ms=0)
                assert m_ku2["ok"] is False and m_ku2.get("budget_exhausted") is True and s3.actions_used == 3

                m_direct, _ = await s3._execute_validated_sequence([{"type": "wait", "duration_ms": 50}])
                assert s3.actions_used == 3 and m_direct["executed_count"] == 0

                s3.held_keys.add("Control")
                await s3.evaluate_for_verifier()
                assert "Control" not in s3.held_keys and "Control" in p3.tr.keys_up

        asyncio.run(_run())


def test_modifier_chords_and_post_dispatch_timeout_charging() -> None:
    """Holding Control/ControlLeft during a modifier chord preserves it; screenshot timeout
    after input dispatch STILL charges budget and logs ActionPhase.RECORDED."""
    with playwright_and_recorder_stubs():
        from gui_game_mcp.core import BrowserGameSession
        from gui_game_mcp.config import RuntimeConfig
        from gui_game_mcp.games.base import EvaluationResult, GameTelemetryAdapter

        class _RecKbd:
            def __init__(self) -> None:
                self.events: list[tuple[str, str]] = []
                self.presses = 0

            async def down(self, key: str) -> None:
                self.events.append(("down", key))
                self.presses += 1

            async def up(self, key: str) -> None:
                self.events.append(("up", key))

        class _KbdPage:
            def __init__(self, fail_shot_at_press: int | None = None) -> None:
                self.keyboard = _RecKbd()
                self._v = 0.0
                self._fail_at = fail_shot_at_press
                self._png = make_solid_png(1024, 768, (32, 48, 64))

            def is_closed(self) -> bool:
                return False

            async def evaluate(self, expr: str, arg: Any = None) -> Any:
                if "resumeUntil" in expr and arg is not None:
                    self._v = float(arg)
                    return None
                if "isPaused" in expr:
                    return True
                return self._v

            async def screenshot(self, **_kw: Any) -> bytes:
                if self._fail_at is not None and self.keyboard.presses == self._fail_at:
                    raise TimeoutError("simulated Playwright screenshot timeout")
                return self._png

        class _NoopAdp(GameTelemetryAdapter):
            async def evaluate(self, page, runtime_healthy, crash_reason, action_count):
                return EvaluationResult(healthy=True, reward=0.0, reason="ok", metrics={})

        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                # Part A: Modifier chords preserve held Control / ControlLeft
                cfg = RuntimeConfig(game_assets_dir=Path(tmp), frames_dir=Path(tmp) / "f1", recording_dir=Path(tmp) / "r1", max_actions=20)
                sess = BrowserGameSession(cfg, _NoopAdp())
                sess.started, sess.healthy = True, True
                page = _KbdPage()
                sess._page = page  # type: ignore[assignment]

                await sess.key_down("ctrl")
                page.keyboard.events.clear()
                m1, _ = await sess.key_press("z", modifiers=["ctrl"], hold_ms=20, wait_after_ms=0)
                assert m1["ok"] is True and page.keyboard.events == [("down", "z"), ("up", "z")] and "Control" in sess.held_keys

                page.keyboard.events.clear()
                m2, _ = await sess.key_press("z", modifiers=["ctrl", "shift"], hold_ms=20, wait_after_ms=0)
                assert m2["ok"] is True and page.keyboard.events == [("down", "Shift"), ("down", "z"), ("up", "z"), ("up", "Shift")]
                assert "Control" in sess.held_keys and "Shift" not in sess.held_keys

                page.keyboard.events.clear()
                m3, _ = await sess.key_press("ctrl", hold_ms=20, wait_after_ms=0)
                assert m3["ok"] is True and ("up", "Control") not in page.keyboard.events

                page.keyboard.events.clear()
                m4, _ = await sess.key_up("ctrl", wait_after_ms=0)
                assert m4["ok"] is True and page.keyboard.events == [("up", "Control")] and "Control" not in sess.held_keys

                await sess.key_down("ControlLeft")
                page.keyboard.events.clear()
                m5, _ = await sess.key_press("c", modifiers=["ctrl"], hold_ms=20, wait_after_ms=0)
                assert m5["ok"] is True and page.keyboard.events == [("down", "c"), ("up", "c")] and "ControlLeft" in sess.held_keys

                # Part B: Screenshot timeout after dispatch STILL charges budget & blocks 3rd move
                cfg2 = RuntimeConfig(game_assets_dir=Path(tmp), frames_dir=Path(tmp) / "f2", recording_dir=Path(tmp) / "r2", max_actions=2)
                sess2 = BrowserGameSession(cfg2, _NoopAdp())
                sess2.started, sess2.healthy = True, True
                pg2 = _KbdPage(fail_shot_at_press=2)
                sess2._page = pg2  # type: ignore[assignment]

                m_ok, _ = await sess2.key_press("ArrowRight", hold_ms=20, wait_after_ms=100)
                assert m_ok["ok"] is True and sess2.actions_used == 1 and pg2.keyboard.presses == 1

                m_fail, _ = await sess2.key_press("ArrowRight", hold_ms=20, wait_after_ms=250)
                assert m_fail["ok"] is False and pg2.keyboard.presses == 2 and sess2.actions_used == 2
                assert len(sess2.action_log) == 2 and "post_input_error" in sess2.action_log[-1]
                assert sess2.action_log[-1]["phase"] == "RECORDED"

                m_blocked, _ = await sess2.key_press("ArrowRight", hold_ms=20, wait_after_ms=100)
                assert m_blocked["ok"] is False and m_blocked.get("budget_exhausted") is True and pg2.keyboard.presses == 2

        asyncio.run(_run())


def test_clock_shim_deterministic_boot_epoch() -> None:
    """clock_shim.js pins Date.now() / _time(0) to BASE_EPOCH_MS during cold boot across boot jitter."""
    node_bin = shutil.which("node")
    if not node_bin:
        return
    shim_path = ROOT / "mcp-server" / "gui_game_mcp" / "clock_shim.js"
    js_check = f"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync({json.dumps(str(shim_path))}, 'utf8');
function runShim(seed, bootElapsedMs, clockMode) {{
  let perf = 0;
  const ctx = {{
    console, Math, Number, Array, Map, Uint8Array, Object, Date,
    __GUI_GAME_SHIM_CONFIG__: {{ seed, clockMode }},
    performance: {{ now: () => perf }},
    requestAnimationFrame: () => 1, cancelAnimationFrame: () => {{}},
    setTimeout: () => 1, clearTimeout: () => {{}},
    setInterval: () => 1, clearInterval: () => {{}},
    crypto: {{ getRandomValues: (a) => a }},
  }};
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(src, ctx);
  perf += bootElapsedMs;
  const bootDateNow = ctx.window.Date.now();
  const bootTimeSec = (bootDateNow / 1000) | 0;
  ctx.window.__VCLOCK__.pause();
  ctx.window.__VCLOCK__.resumeUntil(ctx.window.__VCLOCK__.now() + 2500);
  perf += 2500;
  for (let i = 0; i < 100; i++) {{ perf += 30; ctx.window.__VCLOCK__.now(); }}
  const afterDateNow = ctx.window.Date.now();
  return {{ bootDateNow, bootTimeSec, afterDateNow }};
}}
const fast = runShim(20260401, 420, 'virtual');
const slow = runShim(20260401, 4890, 'virtual');
const alt  = runShim(20260402, 1750, 'virtual');
const rt   = runShim(20260401, 3120, 'realtime');
if (fast.bootDateNow !== 1700000000000 || slow.bootDateNow !== 1700000000000) throw new Error('Boot jitter leaked');
if (fast.bootTimeSec !== slow.bootTimeSec || fast.bootTimeSec !== 1700000000) throw new Error('_time(0) differed');
if (rt.bootDateNow !== 1700000000000) throw new Error('Realtime boot Date.now() not pinned');
if (alt.bootTimeSec === fast.bootTimeSec) throw new Error('Alt seed collided');
if (!(fast.afterDateNow > fast.bootDateNow)) throw new Error('Date.now() did not advance');
console.log('SHIM_OK');
"""
    proc = subprocess.run([node_bin, "-e", js_check], capture_output=True, text=True, check=False)
    assert proc.returncode == 0 and "SHIM_OK" in proc.stdout, proc.stderr + proc.stdout


def test_gameplay_recorder_and_single_transcode_invariants() -> None:
    """core/session.py never double-transcodes WebM before close(); GameplayRecorder enforces
    max_frames cap, uses hard links for repeats, and atomic-replaces final frame without clobbering."""
    from gui_game_mcp import snapshot_verifier as sv

    st0, body0 = sv._req("http://127.0.0.1:1", "GET", "/verifier/finalize", "tok", timeout=0.2)
    assert st0 == 0 and isinstance(body0, bytes)
    session_src = (ROOT / "mcp-server" / "gui_game_mcp" / "core" / "session.py").read_text(encoding="utf-8")
    assert "self.recorder.export_raw_video(" not in session_src

    try:
        import io as _io
        from PIL import Image as _Image
        from gui_game_mcp.recording import ActionOverlay as _Overlay, GameplayRecorder as _Rec

        def _solid_jpg(rgb: tuple[int, int, int]) -> bytes:
            b = _io.BytesIO()
            _Image.new("RGB", (1024, 768), rgb).save(b, format="JPEG", quality=85)
            return b.getvalue()

        blue_jpg = _solid_jpg((20, 40, 220))
        red_jpg = _solid_jpg((220, 30, 30))
        with tempfile.TemporaryDirectory() as tmp:
            rec = _Rec(Path(tmp), fps=15, max_frames=30)
            ov = _Overlay(step=1, label="wait(1000ms)", kind="wait", virtual_time_ms=1000.0)
            for _ in range(10):
                rec.add_frame(blue_jpg, ov, repeat=5)
            assert rec.frame_index == 30 and rec.frames_dropped == 20
            f_prev = rec.frames_dir / "frame_000028.jpg"
            f_last = rec.frames_dir / "frame_000029.jpg"
            assert f_prev.stat().st_ino == f_last.stat().st_ino
            prev_bytes_before = f_prev.read_bytes()

            rec.add_frame(red_jpg, _Overlay(step=99, label="FINAL STATE", kind="observe"), repeat=5, force_final=True)
            assert rec.frame_index == 30 and f_last.is_file()
            assert f_prev.stat().st_ino != f_last.stat().st_ino
            assert f_prev.read_bytes() == prev_bytes_before and f_last.read_bytes() != prev_bytes_before
    except ImportError:
        pass


def run_all() -> int:
    tests = [
        test_action_phase_and_budget_tracker_invariants,
        test_mid_batch_verifier_preemption_and_virtual_clock_isolation,
        test_mcp_schema_preemption_keys_and_budget,
        test_modifier_chords_and_post_dispatch_timeout_charging,
        test_clock_shim_deterministic_boot_epoch,
        test_gameplay_recorder_and_single_transcode_invariants,
    ]
    for fn in tests:
        fn()
    return len(tests)


if __name__ == "__main__":
    n = run_all()
    print(f"test_mcp_session_budget_and_recording: {n}/{n} passed")
