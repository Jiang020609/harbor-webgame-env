"""Signed verifier payload builders binding reward, telemetry, media, and trial_nonce."""

from __future__ import annotations

from typing import Any

from .integrity import sign_payload


def build_signed_evaluation(
    *,
    healthy: bool,
    reward: float | None,
    reason: str,
    trial_nonce: str,
    metrics: dict[str, Any],
    token: str,
) -> dict[str, Any]:
    payload = {
        "ok": healthy,
        "healthy": healthy,
        "reward": reward,
        "reason": reason,
        "trial_nonce": trial_nonce,
        "metrics": metrics,
    }
    return sign_payload(payload, token)


def build_signed_artifacts_manifest(
    *,
    trial_nonce: str,
    artifacts_sha256: dict[str, str],
    token: str,
) -> dict[str, Any]:
    manifest = {
        "trial_nonce": trial_nonce,
        "artifacts_sha256": dict(artifacts_sha256),
    }
    return sign_payload(manifest, token)
