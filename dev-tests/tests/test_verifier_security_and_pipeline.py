"""Domain tests: Verifier security (HMAC signatures, artifacts_manifest, trial_nonce, 0600 tokens),
delivery checks, scaffolding + multi-game discovery, README hygiene, and archive tamper auditing."""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from ._helpers import ROOT


def _load_audit_pipeline() -> object:
    spec = importlib.util.spec_from_file_location("audit_pipeline", str(ROOT / "scripts" / "audit_pipeline.py"))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_verifier_delivery_check_and_hmac_manifest_binding() -> None:
    """Missing/corrupted media preserves reward.txt while failing delivery (exit 9);
    HMAC-signed artifacts_manifest + trial_nonce detects post-signing MP4 tampering."""
    token = "test-delivery-token-0123456789abcdef"
    payload = {
        "ok": True,
        "healthy": True,
        "reward": 0.8222,
        "reason": "partial_level_progress",
        "metrics": {"levels_cleared": 2, "boxes_on_goals": 2, "total_boxes": 3},
    }
    canon = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signed = {
        **payload,
        "integrity_sha256": hashlib.sha256(canon).hexdigest(),
        "hmac_sha256": hmac.new(token.encode("utf-8"), canon, hashlib.sha256).hexdigest(),
    }

    for task_name in ("canvas-sokoban", "y8-rubiks-cube-3d"):
        verify_py = ROOT / task_name / "tests" / "verify.py"
        with tempfile.TemporaryDirectory() as tmp:
            troot = Path(tmp)
            bundle = troot / "bundle"
            bundle.mkdir()
            (bundle / "evaluation.json").write_text(json.dumps(signed), encoding="utf-8")

            env = {k: v for k, v in os.environ.items() if k not in ("VERIFIER_BASE_URL", "VERIFIER_REQUIRE_ARTIFACTS")}
            env["VERIFIER_BUNDLE_DIR"] = str(bundle)
            env["VERIFIER_TOKEN"] = token

            # Missing media + missing manifest -> reward preserved, exit 9, artifacts_check ok=False
            logs_missing = troot / "logs_missing"
            env["VERIFIER_LOG_DIR"] = str(logs_missing)
            res = subprocess.run([sys.executable, "-I", "-S", str(verify_py)], env=env, capture_output=True, text=True)
            assert res.returncode == 9 and (logs_missing / "reward.txt").read_text(encoding="utf-8").strip() == "0.8222"
            chk = json.loads((logs_missing / "artifacts_check.json").read_text(encoding="utf-8"))
            assert chk["ok"] is False and set(chk["missing"]) == {"telemetry.json", "gameplay_annotated.mp4", "artifacts_manifest.json"}, chk

            # Corrupted telemetry + tiny non-MP4 -> exit 9
            (bundle / "telemetry.json").write_text("{truncated", encoding="utf-8")
            (bundle / "gameplay_annotated.mp4").write_bytes(b"not-an-mp4")
            logs_bad = troot / "logs_bad"
            env["VERIFIER_LOG_DIR"] = str(logs_bad)
            res_bad = subprocess.run([sys.executable, "-I", "-S", str(verify_py)], env=env, capture_output=True, text=True)
            assert res_bad.returncode == 9 and (logs_bad / "reward.txt").read_text(encoding="utf-8").strip() == "0.8222"
            chk_bad = json.loads((logs_bad / "artifacts_check.json").read_text(encoding="utf-8"))
            assert chk_bad["ok"] is False and "telemetry.json" in chk_bad["invalid"] and "gameplay_annotated.mp4" in chk_bad["invalid"]

            # Valid telemetry + MP4 without artifacts_manifest.json fails delivery check (exit 9)
            tel_bytes_ok = json.dumps({"config": {}, "runtime": {}, "adapter_telemetry": {}, "actions": []}).encode("utf-8")
            mp4_bytes_ok = b"\x00\x00\x00\x18ftypisom" + (b"\x00" * 2048) + b"\x00\x00\x00\x08moov"
            (bundle / "telemetry.json").write_bytes(tel_bytes_ok)
            (bundle / "gameplay_annotated.mp4").write_bytes(mp4_bytes_ok)
            logs_nomani = troot / "logs_nomani"
            env["VERIFIER_LOG_DIR"] = str(logs_nomani)
            res_nomani = subprocess.run([sys.executable, "-I", "-S", str(verify_py)], env=env, capture_output=True, text=True)
            assert res_nomani.returncode == 9, f"{task_name}: missing artifacts_manifest.json returned {res_nomani.returncode}"
            chk_nm = json.loads((logs_nomani / "artifacts_check.json").read_text(encoding="utf-8"))
            assert chk_nm["ok"] is False and "artifacts_manifest.json" in chk_nm["missing"] and chk_nm["manifest_hmac_verified"] is False

            def _write_manifest(t_bytes: bytes, m_bytes: bytes) -> None:
                mb: dict[str, object] = {
                    "artifacts_sha256": {
                        "telemetry.json": hashlib.sha256(t_bytes).hexdigest(),
                        "gameplay_annotated.mp4": hashlib.sha256(m_bytes).hexdigest(),
                    }
                }
                mc_b = json.dumps(mb, sort_keys=True, separators=(",", ":")).encode("utf-8")
                mb["integrity_sha256"] = hashlib.sha256(mc_b).hexdigest()
                mb["hmac_sha256"] = hmac.new(token.encode("utf-8"), mc_b, hashlib.sha256).hexdigest()
                (bundle / "artifacts_manifest.json").write_text(json.dumps(mb), encoding="utf-8")

            # Valid telemetry + MP4 + HMAC-signed artifacts_manifest.json -> exit 0, stale reward.json wiped
            _write_manifest(tel_bytes_ok, mp4_bytes_ok)
            logs_ok = troot / "logs_ok"
            logs_ok.mkdir()
            (logs_ok / "reward.json").write_text('{"reward": 1.0}\n', encoding="utf-8")
            env["VERIFIER_LOG_DIR"] = str(logs_ok)
            res_ok = subprocess.run([sys.executable, "-I", "-S", str(verify_py)], env=env, capture_output=True, text=True)
            assert res_ok.returncode == 0 and not (logs_ok / "reward.json").exists(), res_ok.stderr
            assert (logs_ok / "reward.txt").read_text(encoding="utf-8").strip() == "0.8222"
            rd = json.loads((logs_ok / "reward_details.json").read_text(encoding="utf-8"))
            assert "hmac_sha256" not in rd and rd.get("hmac_verified") is True
            chk_ok = json.loads((logs_ok / "artifacts_check.json").read_text(encoding="utf-8"))
            assert chk_ok["ok"] is True and chk_ok["manifest_hmac_verified"] is True

            # ftyp-only fake MP4 without moov -> exit 9 (even if manifest is re-signed for the fake MP4)
            fake_mp4 = b"\x00\x00\x00\x18ftypisom" + (b"\x00" * 2048)
            (bundle / "gameplay_annotated.mp4").write_bytes(fake_mp4)
            _write_manifest(tel_bytes_ok, fake_mp4)
            env["VERIFIER_LOG_DIR"] = str(troot / "logs_nomoov")
            assert subprocess.run([sys.executable, "-I", "-S", str(verify_py)], env=env, capture_output=True, text=True).returncode == 9

            # Sub-1.0 float 0.99995 never rounds up to 1.0000
            p_edge = {**payload, "reward": 0.99995}
            c_edge = json.dumps(p_edge, sort_keys=True, separators=(",", ":")).encode("utf-8")
            s_edge = {
                **p_edge,
                "integrity_sha256": hashlib.sha256(c_edge).hexdigest(),
                "hmac_sha256": hmac.new(token.encode("utf-8"), c_edge, hashlib.sha256).hexdigest(),
            }
            (bundle / "evaluation.json").write_text(json.dumps(s_edge), encoding="utf-8")
            (bundle / "gameplay_annotated.mp4").write_bytes(mp4_bytes_ok)
            _write_manifest(tel_bytes_ok, mp4_bytes_ok)
            logs_edge = troot / "logs_edge"
            env["VERIFIER_LOG_DIR"] = str(logs_edge)
            assert subprocess.run([sys.executable, "-I", "-S", str(verify_py)], env=env, capture_output=True, text=True).returncode == 0
            assert (logs_edge / "reward.txt").read_text(encoding="utf-8").strip() == "0.9999"

    # HMAC-signed artifacts_manifest.json + trial_nonce binding
    with tempfile.TemporaryDirectory() as tmp:
        troot = Path(tmp)
        bdir, ldir = troot / "bundle", troot / "logs"
        bdir.mkdir()
        ldir.mkdir()
        tok = "a" * 64
        nonce = "deadbeef0123456789abcdef01234567"
        tel_bytes = json.dumps({"config": {}, "runtime": {"trial_nonce": nonce}, "adapter_telemetry": {}, "actions": []}).encode("utf-8")
        mp4_bytes = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1024 + b"moov" + b"\x00" * 64
        (bdir / "telemetry.json").write_bytes(tel_bytes)
        (bdir / "gameplay_annotated.mp4").write_bytes(mp4_bytes)

        eval_body = {"ok": True, "healthy": True, "reward": 0.5, "reason": "ok", "trial_nonce": nonce, "metrics": {"trial_nonce": nonce}}
        ec = json.dumps(eval_body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        eval_body["integrity_sha256"] = hashlib.sha256(ec).hexdigest()
        eval_body["hmac_sha256"] = hmac.new(tok.encode(), ec, hashlib.sha256).hexdigest()
        (bdir / "evaluation.json").write_text(json.dumps(eval_body), encoding="utf-8")

        m_body = {
            "trial_nonce": nonce,
            "artifacts_sha256": {
                "telemetry.json": hashlib.sha256(tel_bytes).hexdigest(),
                "gameplay_annotated.mp4": hashlib.sha256(mp4_bytes).hexdigest(),
            },
        }
        mc = json.dumps(m_body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        m_body["integrity_sha256"] = hashlib.sha256(mc).hexdigest()
        m_body["hmac_sha256"] = hmac.new(tok.encode(), mc, hashlib.sha256).hexdigest()
        (bdir / "artifacts_manifest.json").write_text(json.dumps(m_body), encoding="utf-8")

        env_v = {**os.environ, "VERIFIER_TOKEN": tok, "VERIFIER_BUNDLE_DIR": str(bdir), "VERIFIER_LOG_DIR": str(ldir)}
        verify_py = ROOT / "y8-rubiks-cube-3d" / "tests" / "verify.py"
        assert subprocess.run([sys.executable, str(verify_py)], env=env_v, capture_output=True, text=True).returncode == 0
        ac_ok = json.loads((ldir / "artifacts_check.json").read_text(encoding="utf-8"))
        assert ac_ok["ok"] is True and ac_ok["manifest_hmac_verified"] is True and ac_ok["trial_nonce"] == nonce

        (bdir / "gameplay_annotated.mp4").write_bytes(mp4_bytes + b"tampered")
        assert subprocess.run([sys.executable, str(verify_py)], env=env_v, capture_output=True, text=True).returncode == 9
        ac_bad = json.loads((ldir / "artifacts_check.json").read_text(encoding="utf-8"))
        assert ac_bad["ok"] is False and ac_bad["manifest_hmac_verified"] is False

        # Stripping trial_nonce from telemetry.json while evaluation.json carries trial_nonce fails (exit 9)
        (bdir / "gameplay_annotated.mp4").write_bytes(mp4_bytes)
        tel_no_nonce = json.dumps({"config": {}, "runtime": {}, "adapter_telemetry": {}, "actions": []}).encode("utf-8")
        (bdir / "telemetry.json").write_bytes(tel_no_nonce)
        m_body2 = {
            "trial_nonce": nonce,
            "artifacts_sha256": {
                "telemetry.json": hashlib.sha256(tel_no_nonce).hexdigest(),
                "gameplay_annotated.mp4": hashlib.sha256(mp4_bytes).hexdigest(),
            },
        }
        mc2 = json.dumps(m_body2, sort_keys=True, separators=(",", ":")).encode("utf-8")
        m_body2["integrity_sha256"] = hashlib.sha256(mc2).hexdigest()
        m_body2["hmac_sha256"] = hmac.new(tok.encode(), mc2, hashlib.sha256).hexdigest()
        (bdir / "artifacts_manifest.json").write_text(json.dumps(m_body2), encoding="utf-8")
        assert subprocess.run([sys.executable, str(verify_py)], env=env_v, capture_output=True, text=True).returncode == 9


def test_repo_build_ci_tokens_and_readme_hygiene() -> None:
    """build.sh executable, CI workflow present, non-leaking instruction.md, 0600 token check
    with distinct mtime_ns, and no stale README statements."""
    build_sh = ROOT / "scripts" / "build.sh"
    assert build_sh.is_file() and os.access(build_sh, os.X_OK)
    assert (ROOT / ".github" / "workflows" / "ci.yml").is_file()
    instr = (ROOT / "y8-rubiks-cube-3d" / "instruction.md").read_text(encoding="utf-8")
    for leaked in ("duration_ms=450", "wait_after_ms=700", "(980, 45)", "(40, 40)", "150–180px"):
        assert leaked not in instr

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for stale in ("5af59307ffdb30a7", "orbited 21x", "After 21 camera orbits", "37k-58k extra tokens", "unique deterministic offsets"):
        assert stale not in readme

    with tempfile.TemporaryDirectory() as tmp:
        tdir = Path(tmp) / "fake-task"
        (tdir / "environment" / "runtime").mkdir(parents=True)
        (tdir / "tests").mkdir(parents=True)
        (tdir / "task.toml").write_text('version = "1.0"\n', encoding="utf-8")
        (tdir / "environment" / "runtime" / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
        tok = "a" * 64 + "\n"
        for p in (tdir / "environment" / "runtime" / "verifier.token", tdir / "tests" / "verifier.token"):
            p.write_text(tok, encoding="utf-8")
            p.chmod(0o644)

        gen = str(ROOT / "scripts" / "gen_verifier_tokens.py")
        chk_bad = subprocess.run([sys.executable, gen, "--check", "--task-dir", str(tdir)], capture_output=True, text=True)
        assert chk_bad.returncode != 0 and "0o644" in chk_bad.stderr
        assert subprocess.run([sys.executable, gen, "--force", "--task-dir", str(tdir)], capture_output=True, text=True).returncode == 0
        for p in (tdir / "environment" / "runtime" / "verifier.token", tdir / "tests" / "verifier.token"):
            assert (stat.S_IMODE(p.stat().st_mode) & 0o077) == 0
        assert subprocess.run([sys.executable, gen, "--check", "--task-dir", str(tdir)], capture_output=True, text=True).returncode == 0

        tdir2 = Path(tmp) / "fake-task-2"
        (tdir2 / "environment" / "runtime").mkdir(parents=True)
        (tdir2 / "tests").mkdir(parents=True)
        (tdir2 / "task.toml").write_text('version = "1.0"\n', encoding="utf-8")
        (tdir2 / "environment" / "runtime" / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
        assert subprocess.run([sys.executable, gen, "--force", "--task-dir", str(tdir), "--task-dir", str(tdir2)], capture_output=True, text=True).returncode == 0
        assert (tdir / "environment" / "runtime" / "verifier.token").stat().st_mtime_ns != (tdir2 / "environment" / "runtime" / "verifier.token").stat().st_mtime_ns


def test_scaffold_and_dynamic_game_discovery() -> None:
    """scaffold_game.py produces a runnable task with 64-hex 0600 token, .dockerignore,
    auto-discoverable adapter, and auto-discovery in sync_mcp.sh + audit_pipeline.py."""
    ap: Any = _load_audit_pipeline()

    with tempfile.TemporaryDirectory() as tmp:
        out_dir = Path(tmp) / "demo-game"
        res = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "scaffold_game.py"), "--task-id", "demo-game", "--adapter", "demo_game", "--out-dir", str(out_dir)],
            capture_output=True, text=True,
        )
        assert res.returncode == 0, res.stderr
        assert subprocess.run([sys.executable, str(ROOT / "scripts" / "gen_verifier_tokens.py"), "--check", "--task-dir", str(out_dir)], capture_output=True, text=True).returncode == 0
        assert "runtime/" in (out_dir / "environment" / ".dockerignore").read_text(encoding="utf-8")
        bundled_mcp = out_dir / "environment" / "runtime" / "mcp-server"
        assert (bundled_mcp / "gui_game_mcp" / "adapters" / "demo_game.py").is_file()
        load_chk = subprocess.run(
            [
                sys.executable, "-c",
                f"import sys; sys.path.insert(0, {str(bundled_mcp)!r}); "
                "from pathlib import Path; from gui_game_mcp.config import RuntimeConfig; "
                "from gui_game_mcp.games import create_adapter; "
                "a = create_adapter(RuntimeConfig(game_assets_dir=Path('/tmp'), game_adapter='demo_game')); "
                "assert a.name == 'demo_game'",
            ],
            capture_output=True, text=True,
        )
        assert load_chk.returncode == 0, load_chk.stderr

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "repo"
        ws.mkdir()
        shutil.copytree(ROOT / "mcp-server", ws / "mcp-server", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copytree(ROOT / "scripts", ws / "scripts", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for core_t in ("y8-rubiks-cube-3d", "canvas-sokoban"):
            shutil.copytree(ROOT / core_t, ws / core_t, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "verifier.token"))
        sc_res = subprocess.run(
            [sys.executable, str(ws / "scripts" / "scaffold_game.py"), "--task-id", "third-game", "--adapter", "third_game", "--out-dir", str(ws / "third-game")],
            capture_output=True, text=True,
        )
        assert sc_res.returncode == 0, sc_res.stderr
        sync_res = subprocess.run(["bash", str(ws / "scripts" / "sync_mcp.sh")], capture_output=True, text=True)
        assert sync_res.returncode == 0 and "third-game" in sync_res.stdout
        assert (ws / "third-game" / "environment" / "runtime" / "mcp-server" / "gui_game_mcp" / "adapters" / "third_game.py").is_file()
        assert ap.discover_tasks(ws) == ["canvas-sokoban", "third-game", "y8-rubiks-cube-3d"]
        assert ap.discover_task_adapters(ws).get("third-game") == "third_game"
        chk3 = ap.check_task("third-game", root=ws)
        assert chk3["mcp_sync_ok"] is True and not chk3["errors"]
        dedup3 = ap.check_dedup(root=ws)
        assert len(dedup3) == 3 and all(p["pass"] for p in dedup3)


def test_audit_pipeline_detects_tampered_and_corrupted_archives() -> None:
    """audit_pipeline catches tampered scores/IDs/coords/actions/videos, empty trajectories,
    swapped trajectories, and mislabeled Oracle/NOP controls."""
    ap: Any = _load_audit_pipeline()

    with tempfile.TemporaryDirectory() as tmp:
        troot = Path(tmp)
        base_run = troot / "base"
        shutil.copytree(ROOT / "runs" / "canvas-sokoban_claude-opus-4-6", base_run)

        clean = troot / "clean"
        shutil.copytree(base_run, clean)
        res_clean = ap.audit_run_dir(clean)
        assert res_clean["errors"] == [] and res_clean["matched_tool_calls"] == res_clean["tool_calls"] > 0

        # 1. Tampered reward.txt
        m1 = troot / "m1_reward"
        shutil.copytree(base_run, m1)
        (m1 / "reward.txt").write_text("0.9999\n", encoding="utf-8")
        assert any("reward.txt" in e for e in ap.audit_run_dir(m1)["errors"])

        # 2. Truncated telemetry.json
        m2 = troot / "m2_tel"
        shutil.copytree(base_run, m2)
        (m2 / "telemetry.json").write_text('{"config": {', encoding="utf-8")
        assert any("telemetry.json" in e for e in ap.audit_run_dir(m2)["errors"])

        # 3. Bogus source_call_id
        m3 = troot / "m3_ids"
        shutil.copytree(base_run, m3)
        tr = json.loads((m3 / "trajectory.json").read_text(encoding="utf-8"))
        for idx, s in enumerate(tr.get("steps", [])):
            for j, res_item in enumerate(((s.get("observation") or {}).get("results") or [])):
                if "source_call_id" in res_item:
                    res_item["source_call_id"] = f"bogus_{idx}_{j}"
        (m3 / "trajectory.json").write_text(json.dumps(tr), encoding="utf-8")
        r3 = ap.audit_run_dir(m3)
        assert r3["matched_tool_calls"] == 0 and any("unmatched tool_call_id" in e for e in r3["errors"])

        # 4. Truncated & fake ftyp-only MP4
        for name, content in (("m4_mp4", b"short"), ("m7_fakemp4", b"\x00\x00\x00\x18ftypisom" + (b"\x00" * 4096))):
            md = troot / name
            shutil.copytree(base_run, md)
            (md / "gameplay_annotated.mp4").write_bytes(content)
            assert any("gameplay_annotated.mp4" in e for e in ap.audit_run_dir(md)["errors"])

        # 5. Failed artifacts_check.json
        m5 = troot / "m5_artchk"
        shutil.copytree(base_run, m5)
        (m5 / "artifacts_check.json").write_text(json.dumps({"ok": False, "missing": ["gameplay_annotated.mp4"]}), encoding="utf-8")
        assert any("artifacts_check.json" in e for e in ap.audit_run_dir(m5)["errors"])

        # 6. Consistent 3-file score forgery (integrity_sha256 stale)
        m6 = troot / "m6_forged3"
        shutil.copytree(base_run, m6)
        (m6 / "reward.txt").write_text("0.9500\n", encoding="utf-8")
        rd6 = json.loads((m6 / "reward_details.json").read_text(encoding="utf-8"))
        rd6["reward"] = 0.95
        (m6 / "reward_details.json").write_text(json.dumps(rd6), encoding="utf-8")
        hr6 = json.loads((m6 / "harbor_result.json").read_text(encoding="utf-8"))
        hr6["verifier_result"]["rewards"]["reward"] = 0.95
        (m6 / "harbor_result.json").write_text(json.dumps(hr6), encoding="utf-8")
        assert any("integrity_sha256" in e for e in ap.audit_run_dir(m6)["errors"])

        # 7. Empty trajectories & control agent inside runs/
        src_r1 = ROOT / "runs" / "y8-rubiks-cube-3d_claude-opus-5-5_run1"
        for label, bad_traj in (
            ("empty_obj", {}),
            ("empty_steps", {"steps": []}),
            ("zero_agent_steps", {"steps": [{"source": "user", "message": "go"}]}),
            ("zero_tool_calls", {"steps": [{"source": "agent", "message": "thinking"}]}),
        ):
            rc = troot / f"y8-rubiks-cube-3d_{label}"
            shutil.copytree(src_r1, rc)
            (rc / "trajectory.json").write_text(json.dumps(bad_traj), encoding="utf-8")
            assert ap.audit_run_dir(rc)["errors"], label

        r_ctrl = troot / "y8-rubiks-cube-3d_bad_agent"
        shutil.copytree(src_r1, r_ctrl)
        hr_c = json.loads((r_ctrl / "harbor_result.json").read_text(encoding="utf-8"))
        hr_c["agent_info"]["name"] = "oracle"
        (r_ctrl / "harbor_result.json").write_text(json.dumps(hr_c), encoding="utf-8")
        assert ap.audit_run_dir(r_ctrl)["errors"]

        # 8. Mislabeled Oracle/NOP controls
        src_oracle = ROOT / "verification" / "separate_controls" / "y8-rubiks-cube-3d_oracle"
        src_nop = ROOT / "verification" / "separate_controls" / "y8-rubiks-cube-3d_nop"
        for cname, src, dst_name in (
            ("c1", src_nop, "y8-rubiks-cube-3d_oracle"),
            ("c2", src_oracle, "y8-rubiks-cube-3d_nop"),
            ("c3", src_oracle, "canvas-sokoban_oracle"),
            ("c5", src_oracle, "y8-rubiks-cube-3d_custom"),
        ):
            cdir = troot / cname
            shutil.copytree(src, cdir / dst_name)
            assert ap.check_separate_controls(cdir)[0]["errors"], cname

        c4 = troot / "c4"
        shutil.copytree(src_oracle, c4 / "y8-rubiks-cube-3d_oracle")
        tel4 = json.loads((c4 / "y8-rubiks-cube-3d_oracle" / "telemetry.json").read_text(encoding="utf-8"))
        tel4["actions"] = []
        (c4 / "y8-rubiks-cube-3d_oracle" / "telemetry.json").write_text(json.dumps(tel4), encoding="utf-8")
        assert ap.check_separate_controls(c4)[0]["errors"]

        # 9. Swapped trajectories between runs
        sw1 = troot / "y8-rubiks-cube-3d_claude-opus-5-5_run1"
        shutil.copytree(src_r1, sw1)
        shutil.copyfile(ROOT / "runs" / "y8-rubiks-cube-3d_claude-opus-5-5_run2" / "trajectory.json", sw1 / "trajectory.json")
        assert ap.audit_run_dir(sw1)["errors"]

        sw2 = troot / "canvas-sokoban_claude-opus-4-6"
        shutil.copytree(ROOT / "runs" / "canvas-sokoban_claude-opus-4-6", sw2)
        shutil.copyfile(ROOT / "runs" / "canvas-sokoban_claude-opus-4-6_20m" / "trajectory.json", sw2 / "trajectory.json")
        assert ap.audit_run_dir(sw2)["errors"]

        # 10. Tampered click coordinates, truncated actions, and replaced MP4 videos
        runs_box = troot / "runs_box"
        runs_box.mkdir()
        shutil.copyfile(ROOT / "runs" / "ARCHIVE_MANIFEST.json", runs_box / "ARCHIVE_MANIFEST.json")
        src_sep = ROOT / "runs" / "y8-rubiks-cube-3d_claude-opus-5-5_separate"

        r_coord = runs_box / src_sep.name
        shutil.copytree(src_sep, r_coord)
        tel_p = r_coord / "telemetry.json"
        tel_d = json.loads(tel_p.read_text(encoding="utf-8"))
        for act in tel_d["actions"]:
            if (act.get("spec") or {}).get("type") == "click":
                act["spec"]["x"] = int(act["spec"]["x"]) + 15
                break
        tel_p.write_text(json.dumps(tel_d), encoding="utf-8")
        assert ap.audit_run_dir(r_coord)["errors"]
        shutil.rmtree(r_coord)

        r_trunc = runs_box / src_sep.name
        shutil.copytree(src_sep, r_trunc)
        tel_p = r_trunc / "telemetry.json"
        tel_d = json.loads(tel_p.read_text(encoding="utf-8"))
        tel_d["actions"] = tel_d["actions"][:-2]
        tel_p.write_text(json.dumps(tel_d), encoding="utf-8")
        assert ap.audit_run_dir(r_trunc)["errors"]
        shutil.rmtree(r_trunc)

        r_vid = runs_box / src_sep.name
        shutil.copytree(src_sep, r_vid)
        shutil.copyfile(src_r1 / "gameplay_annotated.mp4", r_vid / "gameplay_annotated.mp4")
        assert ap.audit_run_dir(r_vid)["errors"]

        (runs_box / "ARCHIVE_MANIFEST.json").unlink()
        tel_p = r_vid / "telemetry.json"
        tel_d = json.loads(tel_p.read_text(encoding="utf-8"))
        tel_d["runtime"]["annotated_video_sha256"] = "0" * 64
        tel_p.write_text(json.dumps(tel_d), encoding="utf-8")
        assert any("annotated_video_sha256" in e for e in ap.audit_run_dir(r_vid)["errors"])


def run_all() -> int:
    tests = [
        test_verifier_delivery_check_and_hmac_manifest_binding,
        test_repo_build_ci_tokens_and_readme_hygiene,
        test_scaffold_and_dynamic_game_discovery,
        test_audit_pipeline_detects_tampered_and_corrupted_archives,
    ]
    for fn in tests:
        fn()
    return len(tests)


if __name__ == "__main__":
    n = run_all()
    print(f"test_verifier_security_and_pipeline: {n}/{n} passed")
