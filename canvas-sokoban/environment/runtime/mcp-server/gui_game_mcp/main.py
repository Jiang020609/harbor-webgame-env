"""Process entrypoint for the trusted `game-runtime` container.

Runs three coordinated async services in one isolated container:
  1. 127.0.0.1:8080  Offline static game asset server (loopback only)
  2. 0.0.0.0:8000    General GUI Game MCP Server (streamable-http + /health)
  3. 127.0.0.1:8001  Token-authenticated read-only Verifier API (loopback default)
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys

import uvicorn

from .config import RuntimeConfig
from .core import BrowserGameSession
from .games import create_adapter
from .server import (
    build_mcp_server,
    build_offline_game_app,
    build_public_mcp_app,
    build_verifier_app,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("gui_game_mcp")


async def _serve_app(app, host: str, port: int, name: str) -> uvicorn.Server:
    cfg = uvicorn.Config(app=app, host=host, port=port, log_level="warning", access_log=False)
    server = uvicorn.Server(cfg)
    # Disable uvicorn's own signal handlers so main orchestrates shutdown cleanly
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    asyncio.create_task(server.serve(), name=f"uvicorn-{name}")
    while not server.started:
        await asyncio.sleep(0.05)
    logger.info("Started %s on %s:%d", name, host, port)
    return server


async def run_runtime() -> None:
    config = RuntimeConfig.from_env()
    if not config.verifier_token:
        logger.warning("VERIFIER_TOKEN is empty; all /verifier/* endpoints will reject requests with 401.")

    adapter = create_adapter(config)
    session = BrowserGameSession(config=config, adapter=adapter)

    # 1. Start loopback-only offline static game server FIRST
    static_app = build_offline_game_app(config.game_assets_dir)
    static_srv = await _serve_app(static_app, config.game_http_host, config.game_http_port, "offline-game-static")

    # 2. Boot headless Chromium & wait for the offline game to reach interactive screen
    logger.info(
        "Booting headless browser for %s (adapter=%s, clock=%s, seed=%s)...",
        config.game_url,
        config.game_adapter,
        config.clock_mode,
        config.scramble_seed,
    )
    await session.start()
    logger.info("Game runtime ready (viewport=%dx%d).", config.viewport_width, config.viewport_height)

    # 3. Start privileged Verifier API (:8001) BEFORE public MCP server (:8000) so /health
    #    on :8000 only goes green once every internal & external endpoint is listening.
    mcp = build_mcp_server(session)
    mcp_app = build_public_mcp_app(mcp, session)
    verifier_app = build_verifier_app(config, session)

    verifier_srv = await _serve_app(verifier_app, config.verifier_host, config.verifier_port, "verifier-api")
    mcp_srv = await _serve_app(mcp_app, config.mcp_host, config.mcp_port, "gui-game-mcp")

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    await stop_event.wait()
    logger.info("Shutting down game runtime...")
    for srv in (mcp_srv, verifier_srv, static_srv):
        srv.should_exit = True
    await session.close()


def main() -> None:
    try:
        asyncio.run(run_runtime())
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
