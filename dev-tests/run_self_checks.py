#!/usr/bin/env python3
"""Dual-End Verifier Self-Check & Cross-Game Validation Harness.

Runs full Dockerized end-to-end checks on an offline (`--internal`) Docker network:
  Suite A (y8-rubiks-cube-3d):
    1. Production anti-cheat checks (401 without token, 404 on /dev/fixture, forged reward.txt wiped).
    2. MCP protocol smoke test & invalid-input resilience.
    3. Zero-progress baseline (Main Menu / irrelevant clicks / camera-only orbit -> reward == 0.0000).
    4. Dev-fixture dual-end positive verification:
         - Intermediate state (1 real GUI drag away from solved) -> 0.0 < reward < 0.90
         - Full solved state (native CubeRubik.TestWin() == true, Creator.state == Win) -> reward == 1.0000
    5. Runtime crash / missing evidence check: verify.py exits non-zero and writes no reward.txt.
    6. Budget exhaustion resilience -> graceful refusal while keeping runtime & verifier healthy.

  Suite B (canvas-sokoban, cross-game verification):
    1. Exact MCP tool schema fingerprint match against y8-rubiks-cube-3d (unchanged schema).
    2. Zero-progress baseline -> reward == 0.0000.
    3. Pure-keyboard BFS oracle solve of Level 1 -> reward == 0.3333.
    4. Pure-keyboard BFS oracle solve of Levels 2 & 3 -> reward == 1.0000 + MP4 recording exported.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from mcp_smoke_test import SimpleMCPClient, run_smoke_test

ROOT = Path(__file__).resolve().parent.parent
USER_PREFIX = os.environ.get("USER", "dev").replace("/", "_")

# Optimal pure-keyboard BFS solutions for Canvas Sokoban 2D levels 1..3
SOKOBAN_LVL1 = ["ArrowRight", "ArrowUp", "ArrowDown", "ArrowRight"]
SOKOBAN_LVL2 = [
    "ArrowLeft", "ArrowLeft", "ArrowUp", "ArrowRight", "ArrowRight", "ArrowRight", "ArrowRight",
    "ArrowLeft", "ArrowLeft", "ArrowDown", "ArrowLeft", "ArrowLeft", "ArrowDown",
    "ArrowRight", "ArrowRight", "ArrowRight", "ArrowRight",
]
SOKOBAN_LVL3 = [
    "ArrowUp", "ArrowRight", "ArrowRight", "ArrowRight", "ArrowUp", "ArrowRight", "ArrowDown",
    "ArrowLeft", "ArrowLeft", "ArrowLeft", "ArrowLeft", "ArrowUp", "ArrowLeft", "ArrowLeft",
    "ArrowDown", "ArrowRight", "ArrowRight", "ArrowRight", "ArrowRight", "ArrowRight",
    "ArrowLeft", "ArrowLeft", "ArrowLeft", "ArrowDown", "ArrowDown", "ArrowRight", "ArrowRight", "ArrowRight",
]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run_cmd(cmd: list[str], check: bool = True, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, check=check, env=env)


def wait_http_ok(url: str, timeout: float = 90.0) -> None:
    deadline = time.time() + timeout
    last_err = ""
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3.0) as resp:
                if resp.status == 200:
                    return
        except Exception as exc:
            last_err = str(exc)
        time.sleep(1.0)
    raise RuntimeError(f"Timed out waiting for {url}: {last_err}")


def http_json(method: str, url: str, token: str | None = None, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    headers = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    elif method == "POST":
        data = b""
    req = urllib.request.Request(url, method=method, headers=headers, data=data)
    try:
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace") if exc.fp else "{}"
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"raw": raw}
        return exc.code, parsed


class RuntimeContainer:
    def __init__(
        self,
        image: str,
        name_suffix: str,
        token: str,
        extra_env: dict[str, str] | None = None,
        inject_token: bool = True,
    ) -> None:
        self.image = image
        self.name = f"{USER_PREFIX}-wgp-{name_suffix}-{secrets.token_hex(3)}"
        self.token = token
        # When False, container uses the baked /etc/game-runtime/verifier.token (production path).
        self.inject_token = inject_token
        self.extra_env = extra_env or {}
        self.mcp_port = free_port()
        self.verifier_port = free_port()

    @property
    def mcp_url(self) -> str:
        return f"http://127.0.0.1:{self.mcp_port}/mcp"

    @property
    def health_url(self) -> str:
        return f"http://127.0.0.1:{self.mcp_port}/health"

    @property
    def verifier_url(self) -> str:
        return f"http://127.0.0.1:{self.verifier_port}"

    def __enter__(self) -> "RuntimeContainer":
        cmd = [
            "docker", "run", "-d",
            "--name", self.name,
            "--shm-size=1g",
            "-p", f"127.0.0.1:{self.mcp_port}:8000",
            "-p", f"127.0.0.1:{self.verifier_port}:8001",
        ]
        if self.inject_token:
            cmd.extend(["-e", f"VERIFIER_TOKEN={self.token}"])
        # Production images default VERIFIER_HOST=127.0.0.1; dev host-port checks opt into 0.0.0.0 explicitly.
        if "VERIFIER_HOST" not in self.extra_env:
            cmd.extend(["-e", "VERIFIER_HOST=0.0.0.0"])
        for k, v in self.extra_env.items():
            cmd.extend(["-e", f"{k}={v}"])
        cmd.append(self.image)
        res = run_cmd(cmd, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"docker run failed: {res.stderr}")
        try:
            wait_http_ok(self.health_url, timeout=90.0)
        except Exception:
            logs = run_cmd(["docker", "logs", self.name], check=False)
            print("=== Container logs on boot failure ===\n" + logs.stdout + "\n" + logs.stderr, file=sys.stderr)
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_exc: Any) -> None:
        run_cmd(["docker", "rm", "-f", self.name], check=False)


def run_verify_script(
    task_dir: Path,
    verifier_url: str,
    token: str | None,
    log_dir: Path,
    close_browser: bool = False,
    extra_env: dict[str, str] | None = None,
    use_shell_entry: bool = False,
) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["VERIFIER_BASE_URL"] = verifier_url
    if token is not None:
        env["VERIFIER_TOKEN"] = token
    else:
        env.pop("VERIFIER_TOKEN", None)
    env["VERIFIER_LOG_DIR"] = str(log_dir)
    env["VERIFIER_CLOSE_BROWSER_ON_FINALIZE"] = "1" if close_browser else "0"
    if extra_env:
        env.update(extra_env)
    cmd = ["bash", str(task_dir / "tests" / "test.sh")] if use_shell_entry else [sys.executable, "-I", "-S", str(task_dir / "tests" / "verify.py")]
    return run_cmd(cmd, check=False, env=env)


def build_image(tag: str, context_dir: Path) -> None:
    print(f"[build] Building {tag} from {context_dir} ...")
    res = subprocess.run(["docker", "build", "-t", tag, str(context_dir)], check=False)
    if res.returncode != 0:
        raise RuntimeError(f"docker build failed for {tag}")


def ensure_tokens() -> None:
    """Generate/validate per-package verifier tokens before building images."""
    res = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "gen_verifier_tokens.py")],
        check=False,
        capture_output=True,
        text=True,
    )
    sys.stdout.write(res.stdout)
    if res.returncode != 0:
        sys.stderr.write(res.stderr)
        raise RuntimeError("verifier tokens are not ready; fix scripts/gen_verifier_tokens.py output first")


def check_production_token_path(image: str, results: dict[str, Any]) -> None:
    """Verify the baked /etc/game-runtime/verifier.token matches tests/verifier.token without env override."""
    print("\n-- Production Token Path --")
    task_dir = ROOT / "y8-rubiks-cube-3d"
    with RuntimeContainer(image, "rubik-token", "", {"ENABLE_DEV_FIXTURES": "0"}, inject_token=False) as c:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            vr = run_verify_script(task_dir, c.verifier_url, None, log_dir, close_browser=False)
            assert vr.returncode == 0, (
                "verify.py failed on the production token path; baked image token may differ from "
                f"tests/verifier.token:\n{vr.stderr}"
            )
            val = float((log_dir / "reward.txt").read_text().strip())
            assert val == 0.0, f"Expected 0.0 on menu baseline via baked token, got {val}"
        st_bad, _ = http_json("GET", f"{c.verifier_url}/verifier/evaluate", token="0" * 64)
        assert st_bad == 401, f"A wrong token must still be rejected, got {st_bad}"
    print("[tokens] Baked-image token matches tests/verifier.token (production path PASSED).")
    results["production_token_path"] = {"status": "passed"}


def check_strict_offline_internal_network(image: str, results: dict[str, Any]) -> None:
    """Verify full cold-start -> gameplay -> snapshot_verifier -> separate bundle verification
    inside a Docker `--internal` network with no public internet route."""
    print("\n-- Strict Offline (--internal) Cold Start --")
    task_dir = ROOT / "y8-rubiks-cube-3d"
    net_name = f"{USER_PREFIX}-wgp-offline-{secrets.token_hex(3)}"
    cname = f"{USER_PREFIX}-wgp-rubik-offline-{secrets.token_hex(3)}"

    driver_py = r"""
import json, socket, subprocess, sys, time, urllib.request
from pathlib import Path

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 1. Wait for runtime health on loopback inside --internal container
deadline = time.time() + 90.0
while time.time() < deadline:
    try:
        with opener.open("http://127.0.0.1:8000/health", timeout=2.0) as r:
            if r.status == 200:
                break
    except Exception:
        time.sleep(1.0)
else:
    raise RuntimeError("Timed out waiting for offline runtime /health")

# 2. Confirm OS-level public internet egress is blocked on the --internal network
for host, port in (("1.1.1.1", 80), ("8.8.8.8", 53)):
    try:
        s = socket.create_connection((host, port), timeout=1.5)
        s.close()
        raise RuntimeError(f"Unexpected public internet egress succeeded to {host}:{port}")
    except OSError:
        pass

# 3. Drive cold-start -> START click -> scramble completion via MCP
req_id = 0
def mcp_post(method, params=None):
    global req_id
    req_id += 1
    body = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        body["params"] = params
    req = urllib.request.Request(
        "http://127.0.0.1:8000/mcp",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
    )
    with opener.open(req, timeout=60.0) as resp:
        raw = resp.read().decode("utf-8")
    if raw.lstrip().startswith(("event:", "data:")):
        for line in raw.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
    return json.loads(raw)

mcp_post("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "offline-check", "version": "1.0"}})
mcp_post("tools/call", {"name": "click", "arguments": {"x": 812, "y": 680, "wait_after_ms": 1200}})

token = Path("/etc/game-runtime/verifier.token").read_text(encoding="utf-8").strip()
entered_gaming = False
for _ in range(25):
    mcp_post("tools/call", {"name": "wait", "arguments": {"duration_ms": 1000}})
    req = urllib.request.Request("http://127.0.0.1:8001/verifier/evaluate", headers={"Authorization": f"Bearer {token}"})
    with opener.open(req, timeout=30.0) as resp:
        ev = json.loads(resp.read().decode("utf-8"))
    if ev.get("healthy") and ev.get("metrics", {}).get("final_game_state") == "Gaming":
        entered_gaming = True
        break
if not entered_gaming:
    raise RuntimeError("Offline Rubik's runtime never transitioned to Gaming state")

# 4. Run the exact production Harbor [[verifier.collect]] snapshotter
subprocess.run(
    [sys.executable, "-m", "gui_game_mcp.snapshot_verifier", "--out-dir", "/var/lib/game-runtime/verifier_bundle"],
    check=True,
)
print("OFFLINE_COLLECT_OK")
"""

    net_res = run_cmd(["docker", "network", "create", "--internal", net_name], check=False)
    if net_res.returncode != 0:
        raise RuntimeError(f"Failed to create --internal Docker network: {net_res.stderr}")
    try:
        run_res = run_cmd(
            [
                "docker", "run", "-d",
                "--name", cname,
                "--network", net_name,
                "--shm-size=1g",
                "-e", "ENABLE_DEV_FIXTURES=0",
                "-e", "GAME_SCRAMBLE_SEED=20260401",
                "-e", "VERIFIER_HOST=127.0.0.1",
                "-e", "http_proxy=",
                "-e", "https_proxy=",
                "-e", "HTTP_PROXY=",
                "-e", "HTTPS_PROXY=",
                image,
            ],
            check=False,
        )
        if run_res.returncode != 0:
            raise RuntimeError(f"Failed to launch --internal offline container: {run_res.stderr}")

        exec_proc = subprocess.run(
            ["docker", "exec", "-i", cname, "python3", "-"],
            input=driver_py,
            capture_output=True,
            text=True,
            timeout=180,
        )
        if exec_proc.returncode != 0 or "OFFLINE_COLLECT_OK" not in exec_proc.stdout:
            logs = run_cmd(["docker", "logs", cname], check=False)
            raise RuntimeError(
                f"Strict offline --internal driver failed (rc={exec_proc.returncode}):\n"
                f"STDOUT:\n{exec_proc.stdout}\nSTDERR:\n{exec_proc.stderr}\nLOGS:\n{logs.stdout}\n{logs.stderr}"
            )

        with tempfile.TemporaryDirectory() as tmp:
            troot = Path(tmp)
            bundle_dir = troot / "verifier_bundle"
            cp_res = run_cmd(["docker", "cp", f"{cname}:/var/lib/game-runtime/verifier_bundle", str(bundle_dir)], check=False)
            assert cp_res.returncode == 0, f"docker cp verifier_bundle failed: {cp_res.stderr}"

            log_dir = troot / "logs"
            log_dir.mkdir()
            vr = run_verify_script(
                task_dir,
                "",
                None,
                log_dir,
                close_browser=False,
                use_shell_entry=True,
                extra_env={"VERIFIER_BUNDLE_DIR": str(bundle_dir), "VERIFIER_REQUIRE_ARTIFACTS": "1"},
            )
            assert vr.returncode == 0, f"Offline bundle verify.py failed (rc={vr.returncode}):\n{vr.stderr}"
            val = float((log_dir / "reward.txt").read_text(encoding="utf-8").strip())
            details = json.loads((log_dir / "reward_details.json").read_text(encoding="utf-8"))
            art_chk = json.loads((log_dir / "artifacts_check.json").read_text(encoding="utf-8"))
            assert val == 0.0, f"Expected 0.0 on offline 0-move Gaming baseline, got {val}"
            assert details["metrics"]["final_game_state"] == "Gaming", details
            assert details["metrics"]["valid_move_count"] == 0, details
            assert details["metrics"]["blocked_external_count"] == 0, details
            assert isinstance(details["metrics"]["baseline_aligned_movable"], int) and 0 <= details["metrics"]["baseline_aligned_movable"] < 48, details
            assert details["metrics"]["baseline_engine_unlocked"] is True, details
            assert details["metrics"]["baseline_saw_post_gaming_unlock"] is True, details
            assert details["metrics"]["baseline_scramble_turns_expected"] == 36, details
            assert details["metrics"]["baseline_loading_locked_frames"] >= 50, details
            assert details["metrics"]["baseline_game_time_sec"] >= 0.075, details
            assert details.get("hmac_verified") is True and "hmac_sha256" not in details, details
            assert (log_dir / "reward-details.json").is_file(), "Missing Harbor viewer reward-details.json"
            assert art_chk.get("ok") is True, art_chk
            offline_tel = json.loads((log_dir / "telemetry.json").read_text(encoding="utf-8"))
            offline_base_hash = (offline_tel.get("adapter_telemetry") or {}).get("baseline", {}).get("state_hash")
            assert offline_base_hash, offline_tel
            print(
                f"[offline] Strict --internal cold-start -> Gaming -> snapshot_verifier -> bundle verify PASSED "
                f"(reward={val:.4f}, baseline={details['metrics']['baseline_aligned_movable']}/48, "
                f"hash={offline_base_hash}, randomInter={details['metrics']['baseline_scramble_turns_expected']}, "
                f"loading_locked_frames={details['metrics']['baseline_loading_locked_frames']}, "
                f"base_gt={details['metrics']['baseline_game_time_sec']:.3f}s, blocked_ext=0, hmac_verified=True, artifacts_ok=True)."
            )
            results["strict_offline_internal_network"] = {
                "status": "passed",
                "reward": val,
                "blocked_external_count": details["metrics"]["blocked_external_count"],
                "baseline_aligned_movable": details["metrics"]["baseline_aligned_movable"],
                "baseline_state_hash": offline_base_hash,
                "baseline_loading_locked_frames": details["metrics"]["baseline_loading_locked_frames"],
                "baseline_game_time_sec": details["metrics"]["baseline_game_time_sec"],
                "artifacts_ok": art_chk["ok"],
            }
    finally:
        run_cmd(["docker", "rm", "-f", cname], check=False)
        run_cmd(["docker", "network", "rm", net_name], check=False)


def suite_rubiks(image: str, results: dict[str, Any]) -> str:
    print("\n-- Suite A: Y8 Rubik's Cube 3D --")
    task_dir = ROOT / "y8-rubiks-cube-3d"
    tok = secrets.token_hex(24)

    # 1. Production mode container: anti-cheat + smoke test + zero-progress baseline + forged reward wipe
    with RuntimeContainer(image, "rubik-prod", tok, {"ENABLE_DEV_FIXTURES": "0", "GAME_SCRAMBLE_SEED": "20260401"}) as c:
        # Anti-cheat: 401 without token or with wrong token
        st_no, _ = http_json("GET", f"{c.verifier_url}/verifier/evaluate")
        st_bad, _ = http_json("GET", f"{c.verifier_url}/verifier/evaluate", token="wrong-token")
        assert st_no == 401 and st_bad == 401, f"Expected 401, got {st_no}, {st_bad}"

        # Dev fixtures are disabled in production images
        st_dev, _ = http_json("POST", f"{c.verifier_url}/dev/fixture", token=tok, body={"mode": "restore_saved_cube"})
        assert st_dev == 404, f"Expected 404 on /dev/fixture in production, got {st_dev}"
        print("[rubiks] Anti-cheat checks PASSED (401 unauth, 404 /dev/fixture).")

        # MCP smoke test
        fp = run_smoke_test(c.mcp_url)

        # Pre-forge reward.txt = 1.0000 and verify test.sh wipes & writes genuine 0.0000 on Menu baseline
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            (log_dir / "reward.txt").write_text("1.0000\n", encoding="utf-8")
            vr = run_verify_script(task_dir, c.verifier_url, tok, log_dir, close_browser=False, use_shell_entry=True)
            assert vr.returncode == 0, f"verify.py failed on menu baseline: {vr.stderr}"
            val = float((log_dir / "reward.txt").read_text().strip())
            assert val == 0.0, f"Expected 0.0 on menu baseline, got {val}"
            print(f"[rubiks] Menu baseline + forged-reward wipe PASSED (reward={val:.4f}).")

        # Adversarial hardening probes: dangling symlink at reward.txt, poisoned PYTHONPATH, poisoned HTTP_PROXY, symlinked LOG_DIR
        with tempfile.TemporaryDirectory() as tmp:
            troot = Path(tmp)
            log_dir = troot / "logs"
            log_dir.mkdir()
            poison_dir = troot / "poison"
            poison_dir.mkdir()
            (poison_dir / "urllib.py").write_text("raise RuntimeError('PYTHONPATH HIJACK SUCCEEDED')\n", encoding="utf-8")
            dangling_target = troot / "should_not_exist.txt"
            os.symlink(str(dangling_target), str(log_dir / "reward.txt"))
            vr = run_verify_script(
                task_dir,
                c.verifier_url,
                tok,
                log_dir,
                close_browser=False,
                use_shell_entry=True,
                extra_env={"PYTHONPATH": str(poison_dir), "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1"},
            )
            assert vr.returncode == 0, f"Hardening probe failed: {vr.stderr}"
            assert not dangling_target.exists(), "Symlink target was written!"
            assert not (log_dir / "reward.txt").is_symlink(), "reward.txt remained a symlink!"
            assert float((log_dir / "reward.txt").read_text().strip()) == 0.0

            # Symlinked LOG_DIR must be rejected fail-closed (non-zero exit)
            sym_log_dir = troot / "sym_logs"
            os.symlink(str(log_dir), str(sym_log_dir))
            vr_sym = run_verify_script(task_dir, c.verifier_url, tok, sym_log_dir, close_browser=False, use_shell_entry=True)
            assert vr_sym.returncode != 0, "Symlinked LOG_DIR should have been rejected!"

            # Separate-bundle mode: forged evaluation.json with valid SHA-256 but invalid HMAC must fail closed
            bundle_dir = troot / "forged_bundle"
            bundle_dir.mkdir()
            forged_body = {"ok": True, "healthy": True, "reward": 1.0, "reason": "forged", "metrics": {}}
            canon = json.dumps(forged_body, sort_keys=True, separators=(",", ":")).encode("utf-8")
            import hashlib
            forged_body["integrity_sha256"] = hashlib.sha256(canon).hexdigest()
            forged_body["hmac_sha256"] = "0" * 64
            (bundle_dir / "evaluation.json").write_text(json.dumps(forged_body), encoding="utf-8")
            log_dir_hmac = troot / "logs_hmac"
            log_dir_hmac.mkdir()
            vr_hmac = run_verify_script(
                task_dir,
                "",
                tok,
                log_dir_hmac,
                close_browser=False,
                use_shell_entry=True,
                extra_env={"VERIFIER_BUNDLE_DIR": str(bundle_dir)},
            )
            assert vr_hmac.returncode == 6, f"Expected HMAC rejection exit 6, got {vr_hmac.returncode}: {vr_hmac.stderr}"
            assert not (log_dir_hmac / "reward.txt").exists(), "Forged HMAC bundle must not write reward.txt"
            print("[rubiks] Adversarial probes PASSED (dangling symlink, PYTHONPATH hijack, HTTP_PROXY poison, symlinked log dir, forged HMAC bundle).")

        # Irrelevant click on menu -> still 0.0
        mcp = SimpleMCPClient(c.mcp_url)
        mcp.initialize()
        mcp.call_tool("click", {"x": 50, "y": 50, "wait_after_ms": 300})
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            vr = run_verify_script(task_dir, c.verifier_url, tok, log_dir, close_browser=False)
            assert vr.returncode == 0, vr.stderr
            val = float((log_dir / "reward.txt").read_text().strip())
            assert val == 0.0, f"Expected 0.0 after irrelevant click, got {val}"
            assert (log_dir / "telemetry.json").is_file()
            print(f"[rubiks] Irrelevant-click baseline PASSED (reward={val:.4f}).")

        # Production Gaming-state do-nothing baseline: enter Gaming via START, wait past 36-turn
        # scramble, perform zero slice moves (+ idle wait/observe), and assert strict 0.0000.
        m_prod_start, _ = mcp.call_tool("click", {"x": 812, "y": 680, "wait_after_ms": 1200})
        assert m_prod_start.get("ok") is True, f"Prod START click failed: {m_prod_start}"
        entered_prod_gaming = False
        for _ in range(20):
            mw, _ = mcp.call_tool("wait", {"duration_ms": 1000})
            assert mw.get("ok") is True, f"Prod wait failed: {mw}"
            _, ev_p = http_json("GET", f"{c.verifier_url}/verifier/evaluate", token=tok)
            if ev_p.get("healthy") is True and ev_p.get("metrics", {}).get("final_game_state") == "Gaming":
                entered_prod_gaming = True
                break
        assert entered_prod_gaming, "Production Rubik's container never entered Gaming state"
        # Do nothing in Gaming (idle wait + observe) and verify exact 0.0000 + 36/36 engine unlock
        mcp.call_tool("wait", {"duration_ms": 2000})
        mcp.call_tool("observe", {"show_grid": False})
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            vr = run_verify_script(task_dir, c.verifier_url, tok, log_dir, close_browser=True)
            assert vr.returncode == 0, vr.stderr
            val = float((log_dir / "reward.txt").read_text().strip())
            details = json.loads((log_dir / "reward_details.json").read_text(encoding="utf-8"))
            assert val == 0.0, f"Expected exact 0.0 for Gaming do-nothing agent, got {val}: {details}"
            assert details["metrics"]["final_game_state"] == "Gaming", details
            assert details["metrics"]["valid_move_count"] == 0, details
            assert details["metrics"]["baseline_engine_unlocked"] is True, details
            assert details["metrics"]["baseline_saw_post_gaming_unlock"] is True, details
            assert details["metrics"]["baseline_scramble_turns_expected"] == 36, details
            assert details["metrics"]["baseline_loading_locked_frames"] >= 50, details
            assert details["metrics"]["baseline_game_time_sec"] >= 0.075, details
            prod_tel = json.loads((log_dir / "telemetry.json").read_text(encoding="utf-8"))
            prod_base_hash = (prod_tel.get("adapter_telemetry") or {}).get("baseline", {}).get("state_hash")
            prod_base_aligned = details["metrics"]["baseline_aligned_movable"]
            assert prod_base_hash, prod_tel
            off_hash = (results.get("strict_offline_internal_network") or {}).get("baseline_state_hash")
            if off_hash:
                assert prod_base_hash == off_hash, (
                    f"Fixed seed 20260401 cold-start non-determinism: prod={prod_base_hash} != offline={off_hash}"
                )
            print(
                f"[rubiks] Production Gaming do-nothing baseline PASSED "
                f"(reward={val:.4f}, hash={prod_base_hash}, baseline={prod_base_aligned}/48, "
                f"randomInter={details['metrics']['baseline_scramble_turns_expected']}, "
                f"loading_locked_frames={details['metrics']['baseline_loading_locked_frames']}, "
                f"base_gt={details['metrics']['baseline_game_time_sec']:.3f}s, valid_moves=0)."
            )

    # 2. Dev-fixture container: Positive Oracle (1.0), Intermediate state, Crash rejection,
    #    and cross-cold-start fixed-seed determinism under a deliberately slower boot (BOOT_WAIT_MS=3500).
    with RuntimeContainer(
        image,
        "rubik-dev",
        tok,
        {"ENABLE_DEV_FIXTURES": "1", "GAME_SCRAMBLE_SEED": "20260401", "MAX_ACTIONS": "50", "BOOT_WAIT_MS": "3500"},
    ) as c:
        mcp = SimpleMCPClient(c.mcp_url)
        mcp.initialize()

        # Arm 1-shot solved-cube capture BEFORE clicking START so the exact pre-scramble
        # constructed cube is snapshotted into Unity's PlayerPrefs("save1_3").
        st_arm, _ = http_json(
            "POST", f"{c.verifier_url}/dev/fixture", token=tok, body={"mode": "arm_solved_capture"}
        )
        assert st_arm == 200

        # Click START button at (812, 680) on the 1024x768 main menu
        m_start, _ = mcp.call_tool("click", {"x": 812, "y": 680, "wait_after_ms": 1200})
        assert m_start.get("ok") is True, f"Start click failed: {m_start}"

        # Wait for 36-move scramble to complete
        for _ in range(20):
            mw, _ = mcp.call_tool("wait", {"duration_ms": 1000})
            assert mw.get("ok") is True, f"wait failed: {mw}"
            _, ev = http_json("GET", f"{c.verifier_url}/verifier/evaluate", token=tok)
            if ev.get("healthy") is True and ev.get("metrics", {}).get("final_game_state") == "Gaming":
                break

        st_c, cap = http_json(
            "POST", f"{c.verifier_url}/dev/fixture", token=tok, body={"mode": "get_solved_capture_status"}
        )
        assert st_c == 200 and cap.get("result", {}).get("captured"), f"Failed to capture solved layout: {st_c} {cap}"
        print(f"[rubiks-dev] Started game via click(812,680) & captured pre-scramble solved state: {cap['result']}")

        # Verify zero-move scrambled baseline == 0.0 and exact 36-turn engine unlock telemetry
        _, ev_base = http_json("GET", f"{c.verifier_url}/verifier/evaluate", token=tok)
        assert ev_base["metrics"]["final_game_state"] == "Gaming", f"Never entered Gaming: {ev_base}"
        assert ev_base["reward"] == 0.0 and ev_base["metrics"]["valid_move_count"] == 0, (
            f"Scrambled 0-move baseline must be 0.0 with 0 valid moves, got {ev_base}"
        )
        assert ev_base["metrics"]["baseline_engine_unlocked"] is True, ev_base
        assert ev_base["metrics"]["baseline_saw_post_gaming_unlock"] is True, ev_base
        assert ev_base["metrics"]["baseline_scramble_turns_expected"] == 36, ev_base
        assert ev_base["metrics"]["baseline_loading_locked_frames"] >= 50, ev_base
        assert ev_base["metrics"]["baseline_game_time_sec"] >= 0.075, ev_base
        dev_base_hash = ev_base["metrics"].get("baseline_state_hash")
        assert dev_base_hash == prod_base_hash, (
            f"Fixed seed 20260401 cold-start non-determinism (BOOT_WAIT_MS=3500): "
            f"dev={dev_base_hash} != prod={prod_base_hash}"
        )
        assert ev_base["metrics"]["baseline_aligned_movable"] == prod_base_aligned, (
            f"Fixed seed 20260401 aligned mismatch: dev={ev_base['metrics']['baseline_aligned_movable']} != prod={prod_base_aligned}"
        )
        print(
            f"[rubiks-dev] Scrambled 0-move baseline & cold-start determinism PASSED: reward=0.0 "
            f"(hash={dev_base_hash} == prod, baseline aligned={ev_base['metrics']['baseline_aligned_movable']}/48, "
            f"solved_faces={ev_base['metrics']['baseline_solved_faces']}/6, "
            f"randomInter={ev_base['metrics']['baseline_scramble_turns_expected']}, "
            f"loading_locked_frames={ev_base['metrics']['baseline_loading_locked_frames']}, "
            f"base_gt={ev_base['metrics']['baseline_game_time_sec']:.3f}s)"
        )

        # Verify wait(2500) advances virtual_time_ms by ~2500ms despite software-WebGL screenshots
        v_before_wait = float(ev_base["metrics"]["virtual_time_ms"])
        m_w25, _ = mcp.call_tool("wait", {"duration_ms": 2500})
        assert m_w25.get("ok") is True, f"wait(2500) failed: {m_w25}"
        _, ev_w25 = http_json("GET", f"{c.verifier_url}/verifier/evaluate", token=tok)
        dv_ms = float(ev_w25["metrics"]["virtual_time_ms"]) - v_before_wait
        assert 2300.0 <= dv_ms <= 2750.0, f"wait(2500) virtual clock drifted: dv={dv_ms:.1f}ms ({ev_w25})"
        print(f"[rubiks-dev] Deterministic virtual clock wait(2500) PASSED (delta_vt={dv_ms:.1f}ms).")

        # Camera-only orbit drag on empty background keeps valid_move_count == 0 and reward == 0.0
        m_orb, _ = mcp.call_tool(
            "drag",
            {"start_x": 150, "start_y": 300, "end_x": 280, "end_y": 300, "duration_ms": 350, "wait_after_ms": 400},
        )
        assert m_orb.get("ok") is True, f"Orbit drag failed: {m_orb}"
        _, ev_orb = http_json("GET", f"{c.verifier_url}/verifier/evaluate", token=tok)
        assert ev_orb["reward"] == 0.0 and ev_orb["metrics"]["valid_move_count"] == 0, (
            f"Camera-only orbit must yield 0.0 and 0 valid moves, got {ev_orb}"
        )
        # Orbit back to default framing before Flip / slice drag checks
        mcp.call_tool(
            "drag",
            {"start_x": 280, "start_y": 300, "end_x": 150, "end_y": 300, "duration_ms": 350, "wait_after_ms": 400},
        )
        print("[rubiks-dev] Camera-only orbit baseline PASSED (reward=0.0, valid_moves=0).")

        # Whole-cube Flip (980, 45) does not increment valid_move_count
        m_flip0, _ = mcp.call_tool("click", {"x": 980, "y": 45, "wait_after_ms": 1000})
        assert m_flip0.get("ok") is True, f"Flip click failed: {m_flip0}"
        _, ev_flip0 = http_json("GET", f"{c.verifier_url}/verifier/evaluate", token=tok)
        assert ev_flip0["reward"] == 0.0 and ev_flip0["metrics"]["valid_move_count"] == 0, (
            f"Whole-cube Flip must NOT count as a valid slice move, got {ev_flip0}"
        )
        print("[rubiks-dev] Whole-cube Flip invariance PASSED (reward=0.0, valid_moves=0).")

        # Restore 1-turn-from-solved cube (slot 98: 36/48 aligned, 2/6 faces, nativeWin=False),
        # click Flip (980, 45) so Unity runs Controll.updateFlip -> UpdateCels() cleanly WITHOUT
        # triggering the Win overlay, then perform a REAL GUI slice drag and assert a genuinely
        # unsolved intermediate board (<48/48, <6 faces, nativeWin=False, valid_move_count >= 1).
        st_l, res_l = http_json(
            "POST",
            f"{c.verifier_url}/dev/fixture",
            token=tok,
            body={"mode": "restore_saved_cube", "slot": 98, "trigger_win_if_solved": False},
        )
        assert st_l == 200 and res_l["result"]["nativeWin"] is False, f"Restore near-solved failed: {res_l}"
        m_flip, _ = mcp.call_tool("click", {"x": 980, "y": 45, "wait_after_ms": 1000})
        assert m_flip.get("ok") is True, f"Flip resync click failed: {m_flip}"

        # Real GUI slice drag twists a slice and yields intermediate partial progress
        # a genuinely unsolved intermediate board (<48/48, <6 faces, nativeWin=False, reward in (0, 0.80))
        ev_mid = None
        for drag_args in (
            {"start_x": 540, "start_y": 410, "end_x": 540, "end_y": 510, "duration_ms": 420, "wait_after_ms": 900},
            {"start_x": 470, "start_y": 410, "end_x": 470, "end_y": 510, "duration_ms": 420, "wait_after_ms": 900},
            {"start_x": 540, "start_y": 410, "end_x": 620, "end_y": 370, "duration_ms": 420, "wait_after_ms": 900},
        ):
            m_drag, _ = mcp.call_tool("drag", drag_args)
            assert m_drag.get("ok") is True, f"Cube drag failed: {m_drag}"
            _, ev_mid = http_json("GET", f"{c.verifier_url}/verifier/evaluate", token=tok)
            if ev_mid.get("healthy") and ev_mid["metrics"]["valid_move_count"] >= 1 and ev_mid["metrics"]["aligned_movable_stickers"] < 48:
                break
        assert ev_mid is not None and ev_mid.get("healthy") is True, f"Unexpected unhealthy after drag: {ev_mid}"
        print(
            f"[rubiks-dev] After REAL GUI slice drag (unsolved intermediate): reward={ev_mid['reward']} "
            f"aligned={ev_mid['metrics']['aligned_movable_stickers']}/48 "
            f"faces={ev_mid['metrics']['native_solved_faces']}/6 "
            f"moves={ev_mid['metrics']['valid_move_count']} "
            f"nativeWin={ev_mid['metrics']['native_test_win']} "
            f"geom_valid={ev_mid['metrics']['geometry_valid']}"
        )
        assert ev_mid["metrics"]["valid_move_count"] >= 1, f"GUI drag did not register a slice turn: {ev_mid}"
        assert ev_mid["metrics"]["aligned_movable_stickers"] < 48, (
            f"Expected genuinely unsolved intermediate cube (<48/48): {ev_mid}"
        )
        assert ev_mid["metrics"]["native_solved_faces"] < 6, (
            f"Expected genuinely unsolved intermediate cube (<6 faces): {ev_mid}"
        )
        assert ev_mid["metrics"]["native_test_win"] is False, f"Intermediate cube must not be solved: {ev_mid}"
        expected_mid = round(
            0.50 * ((ev_mid["metrics"]["aligned_movable_stickers"] - ev_mid["metrics"]["baseline_aligned_movable"]) / 48.0)
            + 0.40 * ((ev_mid["metrics"]["geometry_solved_faces"] - ev_mid["metrics"]["baseline_solved_faces"]) / 6.0),
            4,
        )
        assert ev_mid["reward"] == expected_mid and 0.0 < ev_mid["reward"] < 0.80, (
            f"Intermediate reward mismatch: got {ev_mid['reward']}, expected {expected_mid} ({ev_mid})"
        )

        # Positive Oracle Win check: restore slot 99 (solved 48/48, 6/6 faces) with native Win=2
        st_w, res_w = http_json(
            "POST",
            f"{c.verifier_url}/dev/fixture",
            token=tok,
            body={"mode": "restore_saved_cube", "slot": 99, "trigger_win_if_solved": True},
        )
        assert st_w == 200 and res_w["result"]["nativeWin"] is True, f"Restore solved win failed: {res_w}"
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            vr = run_verify_script(task_dir, c.verifier_url, tok, log_dir, close_browser=False)
            assert vr.returncode == 0, vr.stderr
            val = float((log_dir / "reward.txt").read_text().strip())
            assert val == 1.0, f"Expected 1.0 on solved state, got {val}"
            assert (log_dir / "gameplay_annotated.mp4").is_file(), "Missing gameplay_annotated.mp4"
            print(
                f"[rubiks-dev] Positive Oracle Win verification PASSED "
                f"(reward={val:.4f}, mp4={(log_dir / 'gameplay_annotated.mp4').stat().st_size} bytes)!"
            )

        # Crash / corrupted evidence test: force window.gameInstance = null -> non-zero exit, no reward.txt
        http_json("POST", f"{c.verifier_url}/dev/fixture", token=tok, body={"mode": "force_crash_state"})
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            vr_crash = run_verify_script(task_dir, c.verifier_url, tok, log_dir, close_browser=False)
            assert vr_crash.returncode != 0, "Verifier should exit non-zero on missing/corrupted game evidence"
            assert not (log_dir / "reward.txt").exists(), "Verifier should not write reward.txt on runtime failure"
            print(f"[rubiks-dev] Crash / corrupted-evidence rejection PASSED (exit={vr_crash.returncode}, no reward.txt).")

    # 3. Budget exhaustion resilience check (MAX_ACTIONS=2)
    with RuntimeContainer(image, "rubik-budget", tok, {"MAX_ACTIONS": "2", "ENABLE_DEV_FIXTURES": "0"}) as c:
        mcp = SimpleMCPClient(c.mcp_url)
        mcp.initialize()
        m1, _ = mcp.call_tool("wait", {"duration_ms": 100})
        m2, _ = mcp.call_tool("wait", {"duration_ms": 100})
        m3, _ = mcp.call_tool("wait", {"duration_ms": 100})
        assert m1["ok"] is True and m2["ok"] is True
        assert m3["ok"] is False and m3.get("budget_exhausted") is True
        st_ev, ev = http_json("GET", f"{c.verifier_url}/verifier/evaluate", token=tok)
        assert st_ev == 200 and ev["healthy"] is True and ev["reward"] == 0.0
        print("[rubiks] Budget-exhaustion resilience PASSED.")

    # 4. Seeded Rubik's visual-interaction necessity check (GAME_SCRAMBLE_SEED=20260402).
    #    Prove: (a) seed 20260402 produces a genuinely distinct scramble from default 20260401,
    #    (b) blind-replaying the archived 20260401 oracle's exact GUI actions FAILS on 20260402,
    #    (c) running pure-GUI visual-perception solution/solve.sh live on 20260402 STILL scores 1.0000!
    oracle_tel_path = ROOT / "verification" / "separate_controls" / "y8-rubiks-cube-3d_oracle" / "telemetry.json"
    assert oracle_tel_path.is_file(), f"Missing reference oracle telemetry: {oracle_tel_path}"
    ref_tel = json.loads(oracle_tel_path.read_text(encoding="utf-8"))
    ref_hash = (ref_tel.get("adapter_telemetry") or {}).get("baseline", {}).get("state_hash")
    ref_actions = [a["spec"] for a in ref_tel.get("actions", []) if isinstance(a, dict) and "spec" in a]
    assert ref_hash and len(ref_actions) >= 20, "Invalid reference oracle telemetry"

    with RuntimeContainer(
        image, "rubik-alt-blind", tok, {"ENABLE_DEV_FIXTURES": "0", "GAME_SCRAMBLE_SEED": "20260402"}
    ) as c_blind:
        mcp_b = SimpleMCPClient(c_blind.mcp_url)
        mcp_b.initialize()
        for idx in range(0, len(ref_actions), 5):
            batch = ref_actions[idx : idx + 5]
            mb, _ = mcp_b.call_tool("execute_actions", {"actions": batch})
            assert mb.get("ok") is True, f"Blind replay batch {idx} failed: {mb}"
        _, ev_blind = http_json("GET", f"{c_blind.verifier_url}/verifier/evaluate", token=tok)
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            vr_b = run_verify_script(task_dir, c_blind.verifier_url, tok, log_dir, close_browser=True)
            assert vr_b.returncode == 0, vr_b.stderr
            tel_b = json.loads((log_dir / "telemetry.json").read_text(encoding="utf-8"))
            alt_hash = (tel_b.get("adapter_telemetry") or {}).get("baseline", {}).get("state_hash")
        assert alt_hash and alt_hash != ref_hash, (
            f"GAME_SCRAMBLE_SEED=20260402 produced identical scramble hash {alt_hash} as 20260401!"
        )
        assert ev_blind["healthy"] is True, ev_blind
        assert ev_blind["reward"] < 1.0 and ev_blind["metrics"]["native_test_win"] is False, (
            f"Blind 20260401 oracle replay unexpectedly solved unseen seed 20260402: {ev_blind}"
        )
        print(
            f"[rubiks] Alt seed (20260402) distinct hash ({alt_hash} != {ref_hash}) & blind 20260401 replay "
            f"FAILED as required (reward={ev_blind['reward']:.4f}, nativeWin=False)."
        )

    with RuntimeContainer(
        image, "rubik-alt-visual", tok, {"ENABLE_DEV_FIXTURES": "0", "GAME_SCRAMBLE_SEED": "20260402"}
    ) as c_vis:
        solve_sh = (task_dir / "solution" / "solve.sh").read_text(encoding="utf-8")
        t_vis0 = time.monotonic()
        vis_proc = subprocess.run(
            [
                "docker", "exec", "-i",
                "-e", "MCP_URL=http://127.0.0.1:8000/mcp",
                "-e", "FRAME_PATH=/shared/frames/latest.png",
                c_vis.name,
                "bash", "-s",
            ],
            input=solve_sh,
            capture_output=True,
            text=True,
            timeout=300,
        )
        vis_wall = time.monotonic() - t_vis0
        assert vis_proc.returncode == 0, (
            f"Rubik's Visual Oracle failed on unseen seed 20260402 (rc={vis_proc.returncode}):\n"
            f"STDOUT:\n{vis_proc.stdout}\nSTDERR:\n{vis_proc.stderr}"
        )
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            vr_vis = run_verify_script(task_dir, c_vis.verifier_url, tok, log_dir, close_browser=True)
            assert vr_vis.returncode == 0, f"Alt-seed Rubik's verify failed: {vr_vis.stderr}"
            val_vis = float((log_dir / "reward.txt").read_text(encoding="utf-8").strip())
            det_vis = json.loads((log_dir / "reward_details.json").read_text(encoding="utf-8"))
            tel_vis = json.loads((log_dir / "telemetry.json").read_text(encoding="utf-8"))
            vis_hash = (tel_vis.get("adapter_telemetry") or {}).get("baseline", {}).get("state_hash")
            assert vis_hash == alt_hash, (
                f"Alt seed 20260402 cold-start non-determinism: visual={vis_hash} != blind={alt_hash}"
            )
            assert val_vis == 1.0 and det_vis["metrics"]["native_test_win"] is True, det_vis
            print(
                f"[rubiks] Alt seed (20260402) pure-GUI Visual Oracle & cold-start determinism PASSED "
                f"(hash={vis_hash}, reward={val_vis:.4f}, wall={vis_wall:.1f}s, moves={det_vis['metrics']['valid_move_count']}, "
                f"actions={det_vis['metrics']['actions_used']})."
            )

    results["rubiks_3d"] = {
        "status": "passed",
        "schema_sha256": fp,
        "seed_20260401_deterministic_hash": prod_base_hash,
        "seed_20260401_baseline_aligned": prod_base_aligned,
        "alt_seed_20260402_hash": alt_hash,
        "alt_seed_20260402_blind_reward": ev_blind["reward"],
        "alt_seed_20260402_visual_oracle_reward": val_vis,
        "alt_seed_20260402_visual_oracle_wall_sec": round(vis_wall, 1),
    }
    return fp


def suite_sokoban(image: str, expected_schema_fp: str | None, results: dict[str, Any]) -> None:
    print("\n-- Suite B: Canvas Sokoban 2D --")
    task_dir = ROOT / "canvas-sokoban"
    tok = secrets.token_hex(24)

    with RuntimeContainer(image, "soko-test", tok, {"ENABLE_DEV_FIXTURES": "0", "GAME_SCRAMBLE_SEED": "20260401"}) as c:
        fp = run_smoke_test(c.mcp_url)
        if expected_schema_fp:
            assert fp == expected_schema_fp, f"MCP schema drifted! rubiks={expected_schema_fp} sokoban={fp}"
            print(f"[sokoban] ZERO-CHANGE MCP SCHEMA VERIFIED (exact sha256 match: {fp[:16]})!")

        # 1. Zero-progress baseline on title screen -> 0.0000
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            vr = run_verify_script(task_dir, c.verifier_url, tok, log_dir, close_browser=False)
            assert vr.returncode == 0, vr.stderr
            val = float((log_dir / "reward.txt").read_text().strip())
            assert val == 0.0, f"Expected 0.0 baseline on Sokoban, got {val}"
            print(f"[sokoban] Zero-progress baseline PASSED (reward={val:.4f}).")

        # 2. Pure-keyboard Oracle: Start + Level 1 -> expected 0.3333
        mcp = SimpleMCPClient(c.mcp_url)
        mcp.initialize()
        mcp.call_tool("key_press", {"key": "Enter", "wait_after_ms": 200})
        mcp.call_tool(
            "execute_actions",
            {"actions": [{"type": "key_press", "key": k, "hold_ms": 40, "wait_after_ms": 80} for k in SOKOBAN_LVL1]},
        )
        _, ev1 = http_json("GET", f"{c.verifier_url}/verifier/evaluate", token=tok)
        assert abs(ev1["reward"] - round(1.0 / 3.0, 4)) < 1e-6, f"Expected exact 0.3333 after Level 1, got {ev1}"
        print(f"[sokoban] Level 1 intermediate progress PASSED (reward={ev1['reward']:.4f}).")

        # 2.5 Mid-batch timeout settlement probe: start a 20 x 10s (200s) execute_actions batch while
        # positive progress (0.3333) is already on the board, then invoke verify.py concurrently and
        # prove the verifier preempts the in-flight batch and settles 0.3333 in < 5s.
        import threading

        batch_out: dict[str, Any] = {}

        def _run_long_batch() -> None:
            try:
                meta, _ = mcp.call_tool(
                    "execute_actions",
                    {"actions": [{"type": "wait", "duration_ms": 10000} for _ in range(20)]},
                )
                batch_out["meta"] = meta
            except Exception as exc:
                batch_out["error"] = str(exc)

        bg = threading.Thread(target=_run_long_batch, daemon=True)
        bg.start()
        time.sleep(0.5)
        t_eval0 = time.monotonic()
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            vr_mid = run_verify_script(task_dir, c.verifier_url, tok, log_dir, close_browser=False)
            eval_elapsed = time.monotonic() - t_eval0
            assert vr_mid.returncode == 0, f"Mid-batch verify failed: {vr_mid.stderr}"
            val_mid = float((log_dir / "reward.txt").read_text().strip())
            assert abs(val_mid - (1.0 / 3.0)) < 0.01, f"Expected 0.3333 mid-batch settlement, got {val_mid}"
            assert eval_elapsed < 8.0, f"Mid-batch verify blocked too long: {eval_elapsed:.2f}s"
        bg.join(timeout=8.0)
        assert not bg.is_alive(), "Long batch thread failed to terminate after preemption"
        assert "error" not in batch_out, f"Long batch errored: {batch_out}"
        assert batch_out.get("meta", {}).get("preempted_for_verification") is True, batch_out
        assert batch_out.get("meta", {}).get("executed_count", 99) < 20, batch_out
        print(
            f"[sokoban] Mid-batch timeout settlement PASSED "
            f"(200s batch preempted in {eval_elapsed:.2f}s, reward={val_mid:.4f}, "
            f"executed={batch_out['meta']['executed_count']}/20)."
        )

        # 3. Pure-keyboard Oracle: Level 2 + Level 3 (chunked in batches <= 20) -> expected 1.0000!
        for seq in (SOKOBAN_LVL2, SOKOBAN_LVL3[:15], SOKOBAN_LVL3[15:]):
            mcp.call_tool(
                "execute_actions",
                {"actions": [{"type": "key_press", "key": k, "hold_ms": 40, "wait_after_ms": 80} for k in seq]},
            )
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            vr = run_verify_script(task_dir, c.verifier_url, tok, log_dir, close_browser=True)
            assert vr.returncode == 0, vr.stderr
            val = float((log_dir / "reward.txt").read_text().strip())
            assert val == 1.0, f"Expected 1.0 after clearing all 3 Sokoban levels, got {val}"
            assert (log_dir / "gameplay_annotated.mp4").is_file(), "Missing gameplay_annotated.mp4"
            mp4_size = (log_dir / "gameplay_annotated.mp4").stat().st_size
            print(
                f"[sokoban] Full 3-level pure-keyboard Oracle Win PASSED "
                f"(reward={val:.4f}, annotated_mp4={mp4_size} bytes)!"
            )

    # 4. Seeded dihedral visual-interaction necessity check (GAME_SCRAMBLE_SEED=20260402).
    # Prove blind replay of the 49 canonical keys FAILS on a rotated seed while the pure-GUI
    # Visual-BFS Oracle (solution/solve.sh) reads pixels and still solves all 3 levels for 1.0000.
    with RuntimeContainer(
        image, "soko-rot-blind", tok, {"ENABLE_DEV_FIXTURES": "0", "GAME_SCRAMBLE_SEED": "20260402"}
    ) as c_blind:
        mcp_b = SimpleMCPClient(c_blind.mcp_url)
        mcp_b.initialize()
        mcp_b.call_tool("key_press", {"key": "Enter", "wait_after_ms": 200})
        for seq in (SOKOBAN_LVL1, SOKOBAN_LVL2, SOKOBAN_LVL3[:15], SOKOBAN_LVL3[15:]):
            mcp_b.call_tool(
                "execute_actions",
                {"actions": [{"type": "key_press", "key": k, "hold_ms": 40, "wait_after_ms": 60} for k in seq]},
            )
        _, ev_blind = http_json("GET", f"{c_blind.verifier_url}/verifier/evaluate", token=tok)
        assert ev_blind["healthy"] is True, ev_blind
        assert ev_blind["reward"] < 1.0 and ev_blind["metrics"]["levels_cleared"] == 0, (
            f"Blind canonical 49-move replay unexpectedly cleared rotated seed 20260402: {ev_blind}"
        )
        print(
            f"[sokoban] Rotated seed (20260402) blind 49-move replay FAILED as required "
            f"(reward={ev_blind['reward']:.4f}, cleared={ev_blind['metrics']['levels_cleared']}/3)."
        )

    with RuntimeContainer(
        image, "soko-rot-visual", tok, {"ENABLE_DEV_FIXTURES": "0", "GAME_SCRAMBLE_SEED": "20260402"}
    ) as c_vis:
        solve_sh = (task_dir / "solution" / "solve.sh").read_text(encoding="utf-8")
        vis_proc = subprocess.run(
            [
                "docker", "exec", "-i",
                "-e", "MCP_URL=http://127.0.0.1:8000/mcp",
                "-e", "FRAME_PATH=/shared/frames/latest.png",
                c_vis.name,
                "bash", "-s",
            ],
            input=solve_sh,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert vis_proc.returncode == 0, (
            f"Visual-BFS Oracle failed on rotated seed 20260402 (rc={vis_proc.returncode}):\n"
            f"STDOUT:\n{vis_proc.stdout}\nSTDERR:\n{vis_proc.stderr}"
        )
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            vr_vis = run_verify_script(task_dir, c_vis.verifier_url, tok, log_dir, close_browser=True)
            assert vr_vis.returncode == 0, vr_vis.stderr
            val_vis = float((log_dir / "reward.txt").read_text(encoding="utf-8").strip())
            art_vis = json.loads((log_dir / "artifacts_check.json").read_text(encoding="utf-8"))
            assert val_vis == 1.0 and art_vis.get("ok") is True, (val_vis, art_vis)
            print(
                f"[sokoban] Rotated seed (20260402) pure-GUI Visual-BFS Oracle PASSED "
                f"(reward={val_vis:.4f}, artifacts_ok={art_vis['ok']})."
            )

    results["canvas_sokoban"] = {
        "status": "passed",
        "schema_sha256": fp,
        "rotated_seed_20260402_blind_reward": ev_blind["reward"],
        "rotated_seed_20260402_visual_oracle_reward": 1.0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run dual-end verifier & cross-game self-checks.")
    parser.add_argument("--skip-build", action="store_true", help="Skip docker build step")
    parser.add_argument("--only", choices=["all", "rubiks", "sokoban"], default="all")
    args = parser.parse_args()

    rubiks_img = f"{USER_PREFIX}-wgp-rubiks-runtime:dev"
    soko_img = f"{USER_PREFIX}-wgp-sokoban-runtime:dev"

    ensure_tokens()

    if not args.skip_build:
        if args.only in ("all", "rubiks"):
            build_image(rubiks_img, ROOT / "y8-rubiks-cube-3d" / "environment" / "runtime")
        if args.only in ("all", "sokoban"):
            build_image(soko_img, ROOT / "canvas-sokoban" / "environment" / "runtime")

    results: dict[str, Any] = {}
    rubiks_fp: str | None = None
    if args.only in ("all", "rubiks"):
        check_production_token_path(rubiks_img, results)
        check_strict_offline_internal_network(rubiks_img, results)
        rubiks_fp = suite_rubiks(rubiks_img, results)
    if args.only in ("all", "sokoban"):
        suite_sokoban(soko_img, rubiks_fp, results)

    print("\n-- All Self-Checks Passed --")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
