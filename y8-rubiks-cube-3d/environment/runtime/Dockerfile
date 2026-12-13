# Trusted `game-runtime` sidecar container (runs on internal:true offline Docker network).
# Hosts:
#   - 127.0.0.1:8080  Offline static Rubik's Cube 3D game server (loopback only!)
#   - 0.0.0.0:8000    General GUI Game MCP Server (streamable-http + /health)
#   - 127.0.0.1:8001  Token-authenticated read-only Verifier API (loopback only)
FROM mcr.microsoft.com/playwright/python:v1.50.0-noble@sha256:706130e55f22d2c81e272e0bf987be194bbbca232ab554b440f3116e74b00b60

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GAME_ASSETS_DIR=/opt/game-assets \
    GAME_ADAPTER=rubiks_3d \
    TARGET_CUBE_SIZE=3 \
    VIEWPORT_WIDTH=1024 \
    VIEWPORT_HEIGHT=768 \
    CLOCK_MODE=virtual \
    GAME_SCRAMBLE_SEED=random \
    MAX_ACTIONS=120 \
    BOOT_WAIT_MS=4000 \
    FRAMES_DIR=/shared/frames \
    RECORDING_DIR=/var/lib/game-runtime/recordings \
    VERIFIER_HOST=127.0.0.1 \
    VERIFIER_TOKEN_FILE=/etc/game-runtime/verifier.token \
    ENABLE_DEV_FIXTURES=0

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ffmpeg \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/mcp-server
RUN pip install --no-cache-dir \
    "mcp==1.30.0" \
    "playwright==1.50.0" \
    "Pillow==13.0.0" \
    "starlette==1.10.0" \
    "uvicorn==0.56.0"
COPY mcp-server/ /opt/mcp-server/
RUN pip install --no-cache-dir --no-deps .

COPY game-assets/ /opt/game-assets/
COPY --chmod=0400 verifier.token /etc/game-runtime/verifier.token
RUN mkdir -p /shared/frames /var/lib/game-runtime/recordings

EXPOSE 8000

HEALTHCHECK --interval=3s --timeout=3s --start-period=60s --retries=20 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

CMD ["gui-game-mcp"]
