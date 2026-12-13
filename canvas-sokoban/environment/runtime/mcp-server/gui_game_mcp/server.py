"""General GUI-Centric Game MCP Server (:8000) + Privileged Verifier API (:8001)
+ Loopback-Only Offline Game Static Server (127.0.0.1:8080).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import mimetypes
from pathlib import Path
from typing import Any

from PIL import Image
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ImageContent, TextContent
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route

from .browser import BrowserGameSession
from .config import RuntimeConfig
from .verification.evidence import build_signed_artifacts_manifest, build_signed_evaluation


def _png_to_compact_jpeg(png_bytes: bytes, quality: int = 82) -> bytes:
    """Transcode screenshot PNG to compact RGB JPEG (~6x smaller) for inline MCP ImageContent
    so long-horizon VLM sessions avoid premature context-window compaction, while keeping
    lossless PNG at /frames/latest.png."""
    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def _tool_response(meta: dict[str, Any], png_bytes: bytes | None, include_image: bool = True) -> list[Any]:
    parts: list[Any] = [TextContent(type="text", text=json.dumps(meta, ensure_ascii=False))]
    if include_image and png_bytes:
        jpg_bytes = _png_to_compact_jpeg(png_bytes, quality=82)
        parts.append(
            ImageContent(
                type="image",
                data=base64.b64encode(jpg_bytes).decode("ascii"),
                mimeType="image/jpeg",
            )
        )
    return parts


def build_mcp_server(session: BrowserGameSession) -> FastMCP:
    """Create the strictly game-agnostic GUI MCP server."""
    mcp = FastMCP(
        name="gui-game-mcp",
        instructions=(
            "General GUI-centric game interaction server. Use observe() first to inspect "
            "the game screen (1024x768 pixels, origin top-left), then interact exclusively "
            "via mouse (click, move, drag, scroll), keyboard (key_press, key_down, key_up), "
            "wait, or batched execute_actions."
        ),
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @mcp.tool(structured_output=False)
    async def observe(include_image: bool = True, show_grid: bool = False) -> list[Any]:
        """Capture and return the current game screen without consuming action budget.

        Args:
            include_image: Whether to inline the PNG screenshot as an MCP ImageContent block.
            show_grid: If True, overlays a 128px coordinate ruler grid on the returned screenshot
                to help aim clicks and drags accurately.
        """
        meta, png = await session.observe(show_grid=show_grid)
        return _tool_response(meta, png, include_image=include_image)

    @mcp.tool(structured_output=False)
    async def click(
        x: int,
        y: int,
        button: str = "left",
        hold_ms: int = 80,
        clicks: int = 1,
        wait_after_ms: int = 400,
    ) -> list[Any]:
        """Click at viewport pixel coordinates (x, y) and return the resulting game frame.

        Args:
            x: Horizontal pixel coordinate (0..width-1).
            y: Vertical pixel coordinate (0..height-1).
            button: Mouse button: "left", "right", or "middle".
            hold_ms: Press duration in milliseconds (10..3000).
            clicks: Number of clicks (1..3).
            wait_after_ms: Settling wait time in milliseconds after release (0..10000).
        """
        meta, png = await session.click(
            x=x, y=y, button=button, hold_ms=hold_ms, clicks=clicks, wait_after_ms=wait_after_ms
        )
        return _tool_response(meta, png, include_image=True)

    @mcp.tool(structured_output=False)
    async def move(
        x: int,
        y: int,
        steps: int = 5,
        wait_after_ms: int = 150,
    ) -> list[Any]:
        """Move the mouse cursor smoothly to viewport pixel coordinates (x, y).

        Args:
            x: Target horizontal pixel coordinate.
            y: Target vertical pixel coordinate.
            steps: Interpolation steps (1..30).
            wait_after_ms: Settling wait time in milliseconds.
        """
        meta, png = await session.move(x=x, y=y, steps=steps, wait_after_ms=wait_after_ms)
        return _tool_response(meta, png, include_image=True)

    @mcp.tool(structured_output=False)
    async def drag(
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        button: str = "left",
        duration_ms: int = 450,
        steps: int = 16,
        wait_after_ms: int = 650,
    ) -> list[Any]:
        """Press, continuously drag from (start_x, start_y) to (end_x, end_y), and release.

        Useful for 3D slice twists, camera orbit rotation, sliders, and drag-and-drop.

        Args:
            start_x: Starting X coordinate.
            start_y: Starting Y coordinate.
            end_x: Ending X coordinate.
            end_y: Ending Y coordinate.
            button: "left" or "right".
            duration_ms: Total drag duration in milliseconds (50..3000).
            steps: Number of intermediate pointer moves along the drag path (2..60).
            wait_after_ms: Settling wait time after release for animations to complete.
        """
        meta, png = await session.drag(
            start_x=start_x,
            start_y=start_y,
            end_x=end_x,
            end_y=end_y,
            button=button,
            duration_ms=duration_ms,
            steps=steps,
            wait_after_ms=wait_after_ms,
        )
        return _tool_response(meta, png, include_image=True)

    @mcp.tool(structured_output=False)
    async def scroll(
        x: int,
        y: int,
        delta_x: int = 0,
        delta_y: int = 0,
        wait_after_ms: int = 300,
    ) -> list[Any]:
        """Scroll the mouse wheel at (x, y) (e.g., to zoom a 3D camera or scroll menus).

        Args:
            x: Cursor X coordinate.
            y: Cursor Y coordinate.
            delta_x: Horizontal scroll delta.
            delta_y: Vertical scroll delta (negative zooms in / scrolls up, positive zooms out).
            wait_after_ms: Settling wait time after scrolling.
        """
        meta, png = await session.scroll(
            x=x, y=y, delta_x=delta_x, delta_y=delta_y, wait_after_ms=wait_after_ms
        )
        return _tool_response(meta, png, include_image=True)

    @mcp.tool(structured_output=False)
    async def key_press(
        key: str,
        modifiers: list[str] | None = None,
        hold_ms: int = 80,
        wait_after_ms: int = 350,
    ) -> list[Any]:
        """Press and release a single key or modifier key combination.

        Args:
            key: Key name (e.g., "ArrowUp", "ArrowLeft", "Enter", "Space", "r", "z", "Escape").
            modifiers: Optional modifier keys held during press (e.g., ["Control"], ["Shift"]).
            hold_ms: Hold duration in milliseconds (10..3000).
            wait_after_ms: Settling wait time after release.
        """
        meta, png = await session.key_press(
            key=key, modifiers=modifiers or [], hold_ms=hold_ms, wait_after_ms=wait_after_ms
        )
        return _tool_response(meta, png, include_image=True)

    @mcp.tool(structured_output=False)
    async def key_down(key: str) -> list[Any]:
        """Hold a key down until a matching key_up(key) is issued."""
        meta, png = await session.key_down(key=key)
        return _tool_response(meta, png, include_image=True)

    @mcp.tool(structured_output=False)
    async def key_up(key: str, wait_after_ms: int = 200) -> list[Any]:
        """Release a previously held key."""
        meta, png = await session.key_up(key=key, wait_after_ms=wait_after_ms)
        return _tool_response(meta, png, include_image=True)

    @mcp.tool(structured_output=False)
    async def wait(duration_ms: int = 500) -> list[Any]:
        """Advance the game clock by duration_ms (50..10000) and observe the updated screen."""
        meta, png = await session.wait(duration_ms=duration_ms)
        return _tool_response(meta, png, include_image=True)

    @mcp.tool(structured_output=False)
    async def execute_actions(actions: list[dict[str, Any]]) -> list[Any]:
        """Execute a batch sequence of up to 20 GUI actions in one round-trip.

        Each item must include `"type"` in:
        `"click" | "move" | "drag" | "scroll" | "key_press" | "key_down" | "key_up" | "wait"`,
        along with that primitive's parameters. Returns the final settled screenshot.
        """
        meta, png = await session.execute_actions(actions=actions)
        return _tool_response(meta, png, include_image=True)

    return mcp


def build_public_mcp_app(mcp: FastMCP, session: BrowserGameSession) -> Starlette:
    """Mount FastMCP streamable-http plus a safe `/health` endpoint on :8000."""
    mcp_http_app = mcp.streamable_http_app()

    async def health(_request: Request) -> JSONResponse:
        if session.started and session.healthy:
            return JSONResponse({"status": "ok"})
        return JSONResponse({"status": "starting_or_unhealthy"}, status_code=503)

    app = Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Mount("/", app=mcp_http_app),
        ],
        lifespan=mcp_http_app.router.lifespan_context,
    )
    return app


def build_verifier_app(config: RuntimeConfig, session: BrowserGameSession) -> Starlette:
    """Privileged read-only Verifier API on :8001 (Bearer-token authenticated)."""

    def _authorized(request: Request) -> bool:
        expected = config.verifier_token
        if not expected:
            return False
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer "):
            return False
        provided = auth[len("Bearer ") :].strip()
        return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))

    def _unauthorized() -> JSONResponse:
        return JSONResponse({"ok": False, "error": "Unauthorized"}, status_code=401)

    async def verifier_health(request: Request) -> JSONResponse:
        if not _authorized(request):
            return _unauthorized()
        return JSONResponse(
            {
                "ok": True,
                "started": session.started,
                "healthy": session.healthy,
                "crash_reason": session.crash_reason,
                "actions_used": session.actions_used,
            }
        )

    async def verifier_evaluate(request: Request) -> JSONResponse:
        if not _authorized(request):
            return _unauthorized()
        res = await session.evaluate_for_verifier()
        payload = build_signed_evaluation(
            healthy=res.healthy,
            reward=res.reward,
            reason=res.reason,
            trial_nonce=session.trial_nonce,
            metrics=res.metrics,
            token=config.verifier_token,
        )
        status = 200 if res.healthy else 503
        return JSONResponse(payload, status_code=status)

    async def verifier_finalize(request: Request) -> JSONResponse:
        if not _authorized(request):
            return _unauthorized()
        close_for_raw = request.query_params.get("close_browser", "0") in ("1", "true", "yes")
        # First encode annotated frames + telemetry while browser is alive
        result = await session.finalize_artifacts()
        artifacts_sha256 = dict(result.get("artifacts_sha256") or {})
        if close_for_raw:
            # Close context so Playwright flushes raw .webm cleanly, then transcode to gameplay_raw.mp4
            await session.close()
            raw_candidates = sorted(session.recorder.raw_dir.glob("*.webm"))
            raw_exported = session.recorder.export_raw_video(raw_candidates[-1]) if raw_candidates else None
            if raw_exported and raw_exported.is_file():
                result["artifacts"][raw_exported.name] = raw_exported.name
                artifacts_sha256[raw_exported.name] = hashlib.sha256(raw_exported.read_bytes()).hexdigest()
        result["artifacts_manifest"] = build_signed_artifacts_manifest(
            trial_nonce=session.trial_nonce,
            artifacts_sha256=artifacts_sha256,
            token=config.verifier_token,
        )
        return JSONResponse(result)

    async def verifier_artifact(request: Request) -> Response:
        if not _authorized(request):
            return _unauthorized()
        filename = request.path_params["filename"]
        # Prevent path traversal
        if "/" in filename or "\\" in filename or filename in ("", ".", ".."):
            return JSONResponse({"ok": False, "error": "Invalid filename"}, status_code=400)
        target = (config.recording_dir / filename).resolve()
        if target.parent != config.recording_dir.resolve() or not target.is_file():
            return JSONResponse({"ok": False, "error": "Artifact not found"}, status_code=404)
        return FileResponse(path=str(target), filename=filename)

    routes = [
        Route("/verifier/health", verifier_health, methods=["GET"]),
        Route("/verifier/evaluate", verifier_evaluate, methods=["GET"]),
        Route("/verifier/finalize", verifier_finalize, methods=["POST"]),
        Route("/verifier/artifact/{filename:str}", verifier_artifact, methods=["GET"]),
    ]

    if config.enable_dev_fixtures:
        async def dev_fixture(request: Request) -> JSONResponse:
            if not _authorized(request):
                return _unauthorized()
            body = await request.json()
            try:
                res = await session.apply_dev_fixture(body)
                return JSONResponse({"ok": True, "result": res})
            except Exception as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

        routes.append(Route("/dev/fixture", dev_fixture, methods=["POST"]))

    return Starlette(routes=routes)


def build_offline_game_app(assets_dir: Path) -> Starlette:
    """Serve offline game static assets strictly on 127.0.0.1:8080."""
    root = assets_dir.resolve()

    async def serve_file(request: Request) -> Response:
        rel = request.path_params.get("path", "") or "index.html"
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            return Response("Forbidden", status_code=403)
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            return Response("Not Found", status_code=404)

        # UnityLoader.js decompresses .unityweb gzip payloads itself in JS and expects
        # application/octet-stream with NO Content-Encoding header.
        if target.name.endswith(".unityweb"):
            media_type = "application/octet-stream"
        else:
            media_type, _ = mimetypes.guess_type(str(target))
            media_type = media_type or "application/octet-stream"

        return FileResponse(
            path=str(target),
            media_type=media_type,
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "X-Offline-Runtime": "harbor-webgameplay",
            },
        )

    return Starlette(
        routes=[
            Route("/", serve_file, methods=["GET", "HEAD"]),
            Route("/{path:path}", serve_file, methods=["GET", "HEAD"]),
        ]
    )
