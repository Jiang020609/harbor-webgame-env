#!/usr/bin/env python3
"""Harbor programmatic Verifier for y8-rubiks-cube-3d (stdlib-only, works 100% offline).

Execution modes:
  1. Separate-verifier bundle mode (default in Harbor `environment_mode = "separate"`):
     Reads the HMAC-signed sidecar bundle collected by Harbor directly from trusted
     `game-runtime` after `main` was stopped, verifies SHA-256 + HMAC-SHA256 against
     `/tests/verifier.token`, writes `/logs/verifier/reward.txt` atomically, and copies
     telemetry + gameplay recordings into `/logs/verifier/`.
  2. Live HTTP mode (when `VERIFIER_BASE_URL` is explicitly set, e.g. dev-tests):
     Queries the token-authenticated verifier API directly with `ProxyHandler({})`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

VERIFIER_BASE_URL = os.environ.get("VERIFIER_BASE_URL", "").strip().rstrip("/")
BUNDLE_DIR = Path(os.environ.get("VERIFIER_BUNDLE_DIR", "/var/lib/game-runtime/verifier_bundle"))
LOG_DIR = Path(os.environ.get("VERIFIER_LOG_DIR", "/logs/verifier"))
REWARD_PATH = LOG_DIR / "reward.txt"
DETAILS_PATH = LOG_DIR / "reward_details.json"
VIEWER_DETAILS_PATH = LOG_DIR / "reward-details.json"
TOKEN_PATH = Path(os.environ.get("VERIFIER_TOKEN_PATH", str(Path(__file__).parent / "verifier.token")))

# Direct opener with all HTTP proxies disabled so Bearer tokens never traverse proxies.
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_BUNDLE_ARTIFACTS = ("telemetry.json", "gameplay_annotated.mp4", "gameplay_raw.mp4", "gameplay_raw.webm")
_REQUIRED_DELIVERY_ARTIFACTS = ("telemetry.json", "gameplay_annotated.mp4")
ARTIFACTS_CHECK_PATH = LOG_DIR / "artifacts_check.json"


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"Duplicate JSON key: {k!r}")
        out[k] = v
    return out


def _safe_unlink_path(path: Path) -> None:
    if not os.path.lexists(path):
        return
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    _safe_unlink_path(target)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except Exception:
        if os.path.lexists(tmp_name):
            os.unlink(tmp_name)
        raise


def _prepare_log_dir() -> None:
    if os.path.lexists(LOG_DIR) and LOG_DIR.is_symlink():
        print(f"[verifier] ERROR: symlinked verifier log dir rejected: {LOG_DIR}", file=sys.stderr)
        sys.exit(2)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if LOG_DIR.is_symlink() or not LOG_DIR.is_dir():
        print(f"[verifier] ERROR: invalid verifier log dir: {LOG_DIR}", file=sys.stderr)
        sys.exit(2)
    try:
        # Clear ALL pre-existing entries (including stale reward.json, telemetry, symlinks)
        # while preserving Harbor's own redirected test-stdout.txt / test-stderr.txt logs.
        for child in list(LOG_DIR.iterdir()):
            if child.name in ("test-stdout.txt", "test-stderr.txt") and not child.is_symlink() and child.is_file():
                continue
            _safe_unlink_path(child)
    except OSError as exc:
        print(f"[verifier] ERROR: failed to clear stale verifier log dir: {exc}", file=sys.stderr)
        sys.exit(2)


def _load_token() -> str:
    env_tok = os.environ.get("VERIFIER_TOKEN", "").strip()
    if env_tok:
        return env_tok
    if TOKEN_PATH.is_symlink() or not TOKEN_PATH.is_file():
        print(
            f"[verifier] ERROR: missing or invalid verifier token at {TOKEN_PATH} "
            "(run `python3 scripts/gen_verifier_tokens.py` to generate it)",
            file=sys.stderr,
        )
        sys.exit(2)
    tok = TOKEN_PATH.read_text(encoding="utf-8").strip()
    if not tok:
        print(f"[verifier] ERROR: empty verifier token at {TOKEN_PATH}", file=sys.stderr)
        sys.exit(2)
    return tok


def _http_request(method: str, path: str, token: str, timeout: float = 60.0) -> tuple[int, bytes]:
    url = f"{VERIFIER_BASE_URL}{path}"
    req = urllib.request.Request(
        url,
        method=method,
        headers={"Authorization": f"Bearer {token}"},
        data=b"" if method == "POST" else None,
    )
    try:
        with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read() if exc.fp else b""
        return exc.code, body
    except Exception as exc:
        print(f"[verifier] ERROR: failed to reach {url}: {exc}", file=sys.stderr)
        sys.exit(3)


def _validate_artifact_name(name: Any) -> str | None:
    if not isinstance(name, str) or not name:
        return None
    if name != Path(name).name or "/" in name or "\\" in name or name.startswith(".") or ".." in name:
        return None
    return name


def _parse_and_verify_payload(body: bytes, token: str) -> tuple[dict[str, Any], float]:
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys)
    except Exception as exc:
        print(f"[verifier] ERROR: invalid JSON evaluation payload: {exc}", file=sys.stderr)
        sys.exit(5)

    if not isinstance(data, dict):
        print("[verifier] ERROR: evaluation payload must be a JSON object", file=sys.stderr)
        sys.exit(5)

    reported_sha = data.get("integrity_sha256")
    reported_hmac = data.get("hmac_sha256")
    check_payload = {k: v for k, v in data.items() if k not in ("integrity_sha256", "hmac_sha256")}
    canonical = json.dumps(check_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")

    expected_sha = hashlib.sha256(canonical).hexdigest()
    if not isinstance(reported_sha, str) or not hmac.compare_digest(reported_sha, expected_sha):
        print("[verifier] ERROR: evidence SHA-256 integrity checksum mismatch!", file=sys.stderr)
        sys.exit(6)

    expected_hmac = hmac.new(token.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
    if not isinstance(reported_hmac, str) or not hmac.compare_digest(reported_hmac, expected_hmac):
        print("[verifier] ERROR: evidence HMAC-SHA256 authentication failed!", file=sys.stderr)
        sys.exit(6)

    if data.get("healthy") is not True or data.get("reward") is None:
        print(
            f"[verifier] ERROR: runtime unhealthy or evidence missing: {data.get('reason')}",
            file=sys.stderr,
        )
        sys.exit(7)

    raw_reward = data["reward"]
    if isinstance(raw_reward, bool) or not isinstance(raw_reward, (int, float)):
        print(f"[verifier] ERROR: non-numeric reward type {type(raw_reward).__name__}", file=sys.stderr)
        sys.exit(8)
    reward = float(raw_reward)
    if not math.isfinite(reward) or not (0.0 <= reward <= 1.0):
        print(f"[verifier] ERROR: invalid reward value {reward!r}", file=sys.stderr)
        sys.exit(8)
    return data, reward


def _validate_delivery_artifact(name: str, path: Path) -> str | None:
    if not path.is_file():
        return "missing"
    raw = path.read_bytes()
    if not raw:
        return "empty"
    if name == "telemetry.json":
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            return f"invalid_json:{exc}"
        if not isinstance(obj, dict) or not all(k in obj for k in ("config", "runtime", "adapter_telemetry", "actions")):
            return "missing_required_keys"
    elif name.endswith(".mp4"):
        if len(raw) < 1024 or b"ftyp" not in raw[:64] or b"moov" not in raw:
            return "invalid_mp4"
    return None


def _verify_signed_artifacts_manifest(
    manifest: dict[str, Any],
    token: str,
    expected_nonce: str | None,
    file_sha256: dict[str, str],
) -> tuple[bool, str | None]:
    """Authenticate HMAC-signed artifacts_manifest and bind archived files + trial_nonce."""
    reported_sha = manifest.get("integrity_sha256")
    reported_hmac = manifest.get("hmac_sha256")
    body = {k: v for k, v in manifest.items() if k not in ("integrity_sha256", "hmac_sha256")}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    exp_sha = hashlib.sha256(canonical).hexdigest()
    if not isinstance(reported_sha, str) or not hmac.compare_digest(reported_sha, exp_sha):
        return False, "manifest_sha256_mismatch"
    exp_hmac = hmac.new(token.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
    if not isinstance(reported_hmac, str) or not hmac.compare_digest(reported_hmac, exp_hmac):
        return False, "manifest_hmac_mismatch"
    m_nonce = manifest.get("trial_nonce")
    if expected_nonce is not None and m_nonce != expected_nonce:
        return False, f"trial_nonce_mismatch:{m_nonce!r}!={expected_nonce!r}"
    signed_shas = manifest.get("artifacts_sha256")
    if not isinstance(signed_shas, dict):
        return False, "missing_artifacts_sha256"
    for req_name in _REQUIRED_DELIVERY_ARTIFACTS:
        exp_file_sha = signed_shas.get(req_name)
        act_file_sha = file_sha256.get(req_name)
        if not isinstance(exp_file_sha, str) or act_file_sha != exp_file_sha:
            return False, f"signed_digest_mismatch:{req_name}"
    return True, None


def _finalize_delivery_check(
    archived: list[str],
    *,
    token: str = "",
    eval_data: dict[str, Any] | None = None,
    manifest_data: dict[str, Any] | None = None,
) -> None:
    """Record delivery artifact completeness without losing a valid reward.txt.

    Preserves reward.txt / reward_details.json while explicitly flagging missing or
    invalid required telemetry/video artifacts in artifacts_check.json and exiting
    non-zero (code 9) by default (can be disabled via VERIFIER_REQUIRE_ARTIFACTS=0).
    """
    archived_set = set(archived)
    missing: list[str] = []
    invalid: dict[str, str] = {}
    file_sha256: dict[str, str] = {}
    file_bytes: dict[str, int] = {}
    for name in sorted(archived_set):
        fpath = LOG_DIR / name
        if fpath.is_file():
            raw = fpath.read_bytes()
            file_sha256[name] = hashlib.sha256(raw).hexdigest()
            file_bytes[name] = len(raw)
    for name in _REQUIRED_DELIVERY_ARTIFACTS:
        if name not in archived_set:
            missing.append(name)
        else:
            err = _validate_delivery_artifact(name, LOG_DIR / name)
            if err is not None:
                invalid[name] = err

    expected_nonce = (eval_data or {}).get("trial_nonce")
    manifest_hmac_verified = False
    if token:
        if manifest_data is None:
            missing.append("artifacts_manifest.json")
        else:
            m_ok, m_err = _verify_signed_artifacts_manifest(manifest_data, token, expected_nonce, file_sha256)
            manifest_hmac_verified = m_ok
            if not m_ok and m_err:
                invalid["artifacts_manifest"] = m_err

    # Cross-check telemetry.json trial_nonce against signed evaluation payload when present
    if expected_nonce is not None and "telemetry.json" in archived_set and "telemetry.json" not in invalid:
        try:
            tel_obj = json.loads((LOG_DIR / "telemetry.json").read_text(encoding="utf-8"))
            tel_nonce = (tel_obj.get("runtime") or {}).get("trial_nonce")
            if tel_nonce != expected_nonce:
                invalid["telemetry.json"] = f"trial_nonce_mismatch:{tel_nonce!r}!={expected_nonce!r}"
        except Exception as exc:
            invalid["telemetry.json"] = f"nonce_read_error:{exc}"

    ok = (len(missing) == 0) and (len(invalid) == 0)
    report: dict[str, Any] = {
        "ok": ok,
        "required": list(_REQUIRED_DELIVERY_ARTIFACTS) + (["artifacts_manifest.json"] if token else []),
        "archived": sorted(archived_set),
        "missing": missing,
        "invalid": invalid,
        "file_sha256": file_sha256,
        "file_bytes": file_bytes,
        "manifest_hmac_verified": manifest_hmac_verified,
    }
    if expected_nonce is not None:
        report["trial_nonce"] = expected_nonce
    _atomic_write_bytes(
        ARTIFACTS_CHECK_PATH,
        (json.dumps(report, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
    )
    if not ok:
        print(
            f"[verifier] ERROR: delivery artifact check failed (reward preserved) "
            f"missing={missing} invalid={invalid}",
            file=sys.stderr,
        )
        if os.environ.get("VERIFIER_REQUIRE_ARTIFACTS", "1").strip().lower() not in ("0", "false", "no"):
            sys.exit(9)


def _format_reward(reward: float) -> str:
    # Prevent sub-1.0 float values (e.g. 0.99995) from rounding up to "1.0000"
    formatted = f"{reward:.4f}"
    if reward < 1.0 and formatted == "1.0000":
        return "0.9999"
    return formatted


def _write_reward_and_details(data: dict[str, Any], reward: float) -> None:
    _atomic_write_bytes(REWARD_PATH, f"{_format_reward(reward)}\n".encode("utf-8"))
    # Strip hmac_sha256 before persisting so reward_details.json cannot be replayed as
    # a signed evaluation.json in another trial; write both Harbor viewer hyphenated name
    # (reward-details.json) and legacy underscore name (reward_details.json).
    public_data = {k: v for k, v in data.items() if k != "hmac_sha256"}
    public_data["hmac_verified"] = True
    encoded = (json.dumps(public_data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _atomic_write_bytes(VIEWER_DETAILS_PATH, encoded)
    _atomic_write_bytes(DETAILS_PATH, encoded)


def _run_bundle_mode(token: str) -> None:
    if os.path.lexists(BUNDLE_DIR) and BUNDLE_DIR.is_symlink():
        print(f"[verifier] ERROR: symlinked bundle dir rejected: {BUNDLE_DIR}", file=sys.stderr)
        sys.exit(3)
    eval_path = BUNDLE_DIR / "evaluation.json"
    if not os.path.lexists(eval_path) or eval_path.is_symlink() or not eval_path.is_file():
        print(f"[verifier] ERROR: missing trusted sidecar evaluation bundle at {eval_path}", file=sys.stderr)
        sys.exit(3)

    data, reward = _parse_and_verify_payload(eval_path.read_bytes(), token)
    _write_reward_and_details(data, reward)
    print(f"[verifier] Verified (separate bundle) reward={_format_reward(reward)} reason={data.get('reason')}")

    archived: list[str] = []
    for name in _BUNDLE_ARTIFACTS:
        src = BUNDLE_DIR / name
        if os.path.lexists(src) and not src.is_symlink() and src.is_file():
            raw_bytes = src.read_bytes()
            if raw_bytes:
                _atomic_write_bytes(LOG_DIR / name, raw_bytes)
                archived.append(name)
                print(f"[verifier] Archived {name} ({len(raw_bytes)} bytes)")
    manifest_data: dict[str, Any] | None = None
    mpath = BUNDLE_DIR / "artifacts_manifest.json"
    if os.path.lexists(mpath) and not mpath.is_symlink() and mpath.is_file():
        try:
            parsed_m = json.loads(mpath.read_text(encoding="utf-8"), object_pairs_hook=_reject_duplicate_keys)
            if isinstance(parsed_m, dict):
                manifest_data = parsed_m
        except Exception:
            manifest_data = {}
    _finalize_delivery_check(archived, token=token, eval_data=data, manifest_data=manifest_data)


def _run_http_mode(token: str) -> None:
    status, body = _http_request("GET", "/verifier/evaluate", token, timeout=90.0)
    if status != 200:
        print(
            f"[verifier] ERROR: runtime evaluation returned HTTP {status}: {body.decode('utf-8', 'replace')}",
            file=sys.stderr,
        )
        sys.exit(4)

    data, reward = _parse_and_verify_payload(body, token)
    _write_reward_and_details(data, reward)
    print(f"[verifier] Verified (http) reward={_format_reward(reward)} reason={data.get('reason')}")

    close_flag = os.environ.get("VERIFIER_CLOSE_BROWSER_ON_FINALIZE", "1")
    fin_status, fin_body = _http_request(
        "POST", f"/verifier/finalize?close_browser={close_flag}", token, timeout=120.0
    )
    archived: list[str] = []
    manifest_data: dict[str, Any] | None = None
    if fin_status == 200:
        try:
            fin_data = json.loads(fin_body.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys)
            if isinstance(fin_data.get("artifacts_manifest"), dict):
                manifest_data = fin_data["artifacts_manifest"]
            for raw_name in (fin_data.get("artifacts") or {}).values():
                artifact_name = _validate_artifact_name(raw_name)
                if not artifact_name:
                    print(f"[verifier] WARN: skipped unsafe artifact name {raw_name!r}", file=sys.stderr)
                    continue
                a_status, a_bytes = _http_request("GET", f"/verifier/artifact/{artifact_name}", token, timeout=60.0)
                if a_status == 200 and a_bytes:
                    _atomic_write_bytes(LOG_DIR / artifact_name, a_bytes)
                    archived.append(artifact_name)
                    print(f"[verifier] Archived {artifact_name} ({len(a_bytes)} bytes)")
        except Exception as exc:
            print(f"[verifier] WARN: failed to archive recordings: {exc}", file=sys.stderr)
    else:
        print(f"[verifier] WARN: finalize returned HTTP {fin_status}", file=sys.stderr)
    _finalize_delivery_check(archived, token=token, eval_data=data, manifest_data=manifest_data)


def main() -> None:
    _prepare_log_dir()
    token = _load_token()
    if VERIFIER_BASE_URL:
        _run_http_mode(token)
    else:
        _run_bundle_mode(token)


if __name__ == "__main__":
    main()
