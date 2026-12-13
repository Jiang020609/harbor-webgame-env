# Untrusted main agent container for Harbor WebGamePlay task.
# Contains no game assets, no Chromium, no CDP access, and no verifier token.
# Pre-installs pinned Node 22 + npm + procps so Harbor coding harnesses (claude-code,
# codex, opencode) skip slow per-trial apt-get npm installs during agent setup.
FROM node:22-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070 AS node-base
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ENV DEBIAN_FRONTEND=noninteractive

COPY --from=node-base /usr/local/bin/node /usr/local/bin/node
COPY --from=node-base /usr/local/lib/node_modules /usr/local/lib/node_modules

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash \
    ca-certificates \
    curl \
    git \
    jq \
    procps \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && node --version && npm --version && pgrep --version \
    && useradd -m -s /bin/bash -u 1000 agent \
    && mkdir -p /workspace \
    && chown -R agent:agent /workspace

WORKDIR /workspace
