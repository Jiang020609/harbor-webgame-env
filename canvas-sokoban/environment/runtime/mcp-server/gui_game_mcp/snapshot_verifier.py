"""Sidecar collect-hook helper run inside trusted `game-runtime` by Harbor `[[verifier.collect]]`.

After Harbor stops the untrusted `main` container, this module snapshots the
HMAC-signed evaluation payload and finalizes gameplay videos directly onto
`game-runtime`'s private filesystem so Harbor can transfer the bundle into a
separate, untouched verifier container.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _load_token() -> str:
    env_tok = os.environ.get("VERIFIER_TOKEN", "").strip()
    if env_tok:
        return env_tok
    token_file = Path(os.environ.get("VERIFIER_TOKEN_FILE", "/etc/game-runtime/verifier.token"))
    if not token_file.is_file():
        raise RuntimeError(f"Missing verifier token file: {token_file}")
    tok = token_file.read_text(encoding="utf-8").strip()
    if not tok:
        raise RuntimeError(f"Empty verifier token file: {token_file}")
    return tok


def _req(base_url: str, method: str, path: str, token: str, timeout: float = 60.0) -> tuple[int, bytes]:
    req = urllib.request.Request(
        f"{base_url}{path}",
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
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 0, str(exc).encode("utf-8", "replace")


def main() -> None:
    parser = argparse.ArgumentParser(description="Snapshot trusted game-runtime verifier bundle.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("/var/lib/game-runtime/verifier_bundle"),
    )
    parser.add_argument(
        "--base-url",
        default=f"http://127.0.0.1:{os.environ.get('VERIFIER_PORT', '8001')}",
    )
    args = parser.parse_args()

    out_dir: Path = args.out_dir
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    token = _load_token()
    base_url = args.base_url.rstrip("/")

    # 1. Snapshot signed evaluation payload (preserve 503 unhealthy payloads so separate verifier fails closed)
    status, body = _req(base_url, "GET", "/verifier/evaluate", token, timeout=90.0)
    if status not in (200, 503) or not body:
        print(f"[snapshot_verifier] ERROR: /verifier/evaluate returned HTTP {status}", file=sys.stderr)
        sys.exit(2)
    (out_dir / "evaluation.json").write_bytes(body)

    # 2. Finalize and copy recordings + telemetry directly into bundle
    fin_status, fin_body = _req(base_url, "POST", "/verifier/finalize?close_browser=1", token, timeout=180.0)
    if fin_status == 200 and fin_body:
        try:
            fin_data = json.loads(fin_body.decode("utf-8"))
            if isinstance(fin_data.get("artifacts_manifest"), dict):
                (out_dir / "artifacts_manifest.json").write_text(
                    json.dumps(fin_data["artifacts_manifest"], indent=2) + "\n", encoding="utf-8"
                )
            for raw_name in (fin_data.get("artifacts") or {}).values():
                if not isinstance(raw_name, str) or raw_name != Path(raw_name).name or ".." in raw_name:
                    continue
                a_status, a_bytes = _req(base_url, "GET", f"/verifier/artifact/{raw_name}", token, timeout=60.0)
                if a_status == 200 and a_bytes:
                    (out_dir / raw_name).write_bytes(a_bytes)
        except Exception as exc:
            print(f"[snapshot_verifier] WARN: failed to collect recordings: {exc}", file=sys.stderr)
    else:
        detail = fin_body.decode("utf-8", "replace")[:200] if fin_body else ""
        print(f"[snapshot_verifier] WARN: finalize returned HTTP {fin_status} {detail}".strip(), file=sys.stderr)

    print(f"[snapshot_verifier] Wrote bundle to {out_dir} (eval_http={status})")


if __name__ == "__main__":
    main()
