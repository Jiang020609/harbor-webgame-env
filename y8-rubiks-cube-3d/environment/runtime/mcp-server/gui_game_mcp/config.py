"""Environment-driven configuration for the trusted game-runtime container."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class RuntimeConfig:
    # Offline static game server (bound to loopback ONLY so untrusted agent cannot access source assets)
    game_assets_dir: Path
    game_http_host: str = "127.0.0.1"
    game_http_port: int = 8080
    game_entry_path: str = "/index.html"

    # Game-specific read-only verifier adapter (never exposed in MCP tool schema)
    game_adapter: str = "rubiks_3d"
    target_cube_size: int = 3

    # Viewport & browser runtime
    viewport_width: int = 1024
    viewport_height: int = 768
    clock_mode: str = "virtual"  # "virtual" (pause-on-idle gated rAF) or "realtime"
    scramble_seed: int | None = None
    boot_wait_ms: int = 4500

    # Interaction budget & limits
    max_actions: int = 120
    max_batch_actions: int = 20
    max_wait_ms: int = 10000
    max_drag_duration_ms: int = 3000

    # Shared read-only frame output (mounted :ro in main) and private recording/telemetry storage
    frames_dir: Path = Path("/shared/frames")
    recording_dir: Path = Path("/var/lib/game-runtime/recordings")
    record_fps: int = 15

    # Public MCP server (streamable-http)
    mcp_host: str = "0.0.0.0"
    mcp_port: int = 8000

    # Privileged Verifier API (token-authenticated, loopback-only by default)
    verifier_host: str = "127.0.0.1"
    verifier_port: int = 8001
    verifier_token: str = ""

    # Dev fixture flag (disabled in production Harbor tasks)
    enable_dev_fixtures: bool = False
    dev_scramble_steps: int | None = None

    @property
    def game_url(self) -> str:
        entry = self.game_entry_path
        if not entry.startswith("/"):
            entry = "/" + entry
        return f"http://{self.game_http_host}:{self.game_http_port}{entry}"

    @classmethod
    def from_env(cls) -> "RuntimeConfig":
        seed_raw = os.environ.get("GAME_SCRAMBLE_SEED", "random").strip()
        if seed_raw.lower() in ("", "none", "random"):
            seed: int | None = None
        else:
            seed = int(seed_raw)

        token = os.environ.get("VERIFIER_TOKEN", "").strip()
        token_file = os.environ.get("VERIFIER_TOKEN_FILE", "/etc/game-runtime/verifier.token")
        if not token and token_file and Path(token_file).is_file():
            token = Path(token_file).read_text(encoding="utf-8").strip()

        dev_steps_raw = os.environ.get("DEV_SCRAMBLE_STEPS", "").strip()
        dev_steps = int(dev_steps_raw) if dev_steps_raw else None

        clock_mode = os.environ.get("CLOCK_MODE", "virtual").strip().lower()
        if clock_mode not in ("virtual", "realtime"):
            clock_mode = "virtual"

        return cls(
            game_assets_dir=Path(os.environ.get("GAME_ASSETS_DIR", "/opt/game-assets")),
            game_http_host=os.environ.get("GAME_HTTP_HOST", "127.0.0.1"),
            game_http_port=_env_int("GAME_HTTP_PORT", 8080),
            game_entry_path=os.environ.get("GAME_ENTRY_PATH", "/index.html"),
            game_adapter=os.environ.get("GAME_ADAPTER", "rubiks_3d").strip().lower(),
            target_cube_size=_env_int("TARGET_CUBE_SIZE", 3),
            viewport_width=_env_int("VIEWPORT_WIDTH", 1024),
            viewport_height=_env_int("VIEWPORT_HEIGHT", 768),
            clock_mode=clock_mode,
            scramble_seed=seed,
            boot_wait_ms=_env_int("BOOT_WAIT_MS", 4500),
            max_actions=_env_int("MAX_ACTIONS", 120),
            max_batch_actions=_env_int("MAX_BATCH_ACTIONS", 20),
            max_wait_ms=_env_int("MAX_WAIT_MS", 10000),
            max_drag_duration_ms=_env_int("MAX_DRAG_DURATION_MS", 3000),
            frames_dir=Path(os.environ.get("FRAMES_DIR", "/shared/frames")),
            recording_dir=Path(os.environ.get("RECORDING_DIR", "/var/lib/game-runtime/recordings")),
            record_fps=_env_int("RECORD_FPS", 15),
            mcp_host=os.environ.get("MCP_HOST", "0.0.0.0"),
            mcp_port=_env_int("MCP_PORT", 8000),
            verifier_host=os.environ.get("VERIFIER_HOST", "127.0.0.1"),
            verifier_port=_env_int("VERIFIER_PORT", 8001),
            verifier_token=token,
            enable_dev_fixtures=_env_bool("ENABLE_DEV_FIXTURES", False),
            dev_scramble_steps=dev_steps,
        )
