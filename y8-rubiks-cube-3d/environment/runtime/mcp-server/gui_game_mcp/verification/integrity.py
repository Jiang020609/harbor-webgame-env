"""Canonical JSON hashing and HMAC-SHA256 payload authentication."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any


def canonical_json_bytes(payload: dict[str, Any]) -> bytes:
    """Serialize payload deterministically excluding integrity/HMAC envelope fields."""
    body = {k: v for k, v in payload.items() if k not in ("integrity_sha256", "hmac_sha256")}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_payload(payload: dict[str, Any], token: str) -> dict[str, Any]:
    """Attach integrity_sha256 and hmac_sha256 to a copy of payload."""
    signed = dict(payload)
    canonical = canonical_json_bytes(signed)
    signed["integrity_sha256"] = hashlib.sha256(canonical).hexdigest()
    signed["hmac_sha256"] = hmac.new(token.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
    return signed


def verify_signed_payload(payload: dict[str, Any], token: str) -> tuple[bool, str | None]:
    """Verify both SHA-256 and HMAC-SHA256 in constant time."""
    reported_sha = payload.get("integrity_sha256")
    reported_hmac = payload.get("hmac_sha256")
    canonical = canonical_json_bytes(payload)
    expected_sha = hashlib.sha256(canonical).hexdigest()
    if not isinstance(reported_sha, str) or not hmac.compare_digest(reported_sha, expected_sha):
        return False, "integrity_sha256_mismatch"
    expected_hmac = hmac.new(token.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
    if not isinstance(reported_hmac, str) or not hmac.compare_digest(reported_hmac, expected_hmac):
        return False, "hmac_sha256_mismatch"
    return True, None
