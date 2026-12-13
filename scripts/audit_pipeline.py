#!/usr/bin/env python3
"""Static, asset-integrity, dedup, anti-cheat, and trajectory QA gate for WebGamePlay tasks.

Runs offline without Docker and checks:
  1. Asset manifest SHA-256 and size verification.
  2. Trust-boundary static checks (internal:true offline net, :ro frames mount,
     ENABLE_DEV_FIXTURES=0, python3 -I -S verifier entrypoint, ProxyHandler({})).
  3. Exact sync parity between canonical mcp-server/ and every task's bundled copy.
  4. Pairwise instruction 5-gram Jaccard similarity (< 0.60 dedup gate).
  5. Visual-interaction static pre-filter (<canvas>/WebGL presence; dynamic blind-replay runs in dev-tests/run_self_checks.py).
  6. Archived run trajectory QA (JSON parse, integrity_sha256 recomputation, reward parity,
     exact call/result ID match, MP4 moov/ffprobe validation, MCP tool error rate, secret leak scan).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CORE_BENCHMARK_TASKS = ("y8-rubiks-cube-3d", "canvas-sokoban")


def discover_tasks(root: Path | None = None) -> list[str]:
    """Auto-discover all Harbor WebGame task directories under `root`."""
    base = root if root is not None else ROOT
    found: list[str] = []
    if not base.is_dir():
        return found
    for child in sorted(base.iterdir()):
        if not child.is_dir():
            continue
        if (child / "task.toml").is_file() and (child / "environment" / "docker-compose.yaml").is_file():
            found.append(child.name)
    return found


def discover_task_adapters(root: Path | None = None) -> dict[str, str]:
    """Read `GAME_ADAPTER=<name>` from each discovered task's docker-compose.yaml."""
    base = root if root is not None else ROOT
    out: dict[str, str] = {}
    for task in discover_tasks(base):
        compose_path = base / task / "environment" / "docker-compose.yaml"
        if compose_path.is_file():
            txt = compose_path.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"GAME_ADAPTER\s*=\s*([A-Za-z0-9_]+)", txt)
            if m:
                out[task] = m.group(1)
    return out


TASK_DIRS = discover_tasks(ROOT)
EXPECTED_TASK_ADAPTERS = discover_task_adapters(ROOT)

LEAK_PATTERNS = [
    r"sk-(?!ant-\.\.\.)[a-zA-Z0-9_-]{8,}",
    r"sbtunnel",
    r"xiaoaojianghu",
    r"10\.0\.0\.",
    r"101\.43\.106",
    r"woa\.com",
    r"einsia",
    r"moonshot",
    r"iwiki",
    r"jiayijiang",
    r"ANTHROPIC_AUTH_TOKEN",
    r":3128",
]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _dir_tree_digest(base: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(base.rglob("*")):
        if not p.is_file():
            continue
        if "__pycache__" in p.parts or p.suffix == ".pyc" or p.name in ("verifier.token", ".DS_Store"):
            continue
        out[p.relative_to(base).as_posix()] = _sha256_file(p)
    return out


def _tokens_5gram(text: str) -> set[tuple[str, ...]]:
    toks = re.findall(r"[a-z0-9_]+", text.lower())
    if len(toks) < 5:
        return {tuple(toks)}
    return {tuple(toks[i : i + 5]) for i in range(len(toks) - 4)}


def check_task(task_name: str, root: Path | None = None) -> dict[str, Any]:
    base = root if root is not None else ROOT
    tdir = base / task_name
    errors: list[str] = []
    info: dict[str, Any] = {"task": task_name}

    # Required files
    required = [
        "instruction.md",
        "task.toml",
        "environment/Dockerfile",
        "environment/docker-compose.yaml",
        "environment/runtime/Dockerfile",
        "environment/runtime/game-assets/index.html",
        "tests/Dockerfile",
        "tests/test.sh",
        "tests/verify.py",
    ]
    for rel in required:
        if not (tdir / rel).is_file():
            errors.append(f"missing required file: {rel}")

    # Trust-boundary static checks
    compose = (tdir / "environment/docker-compose.yaml").read_text(encoding="utf-8")
    if "internal: true" not in compose:
        errors.append("docker-compose.yaml missing internal: true offline network")
    if "/frames:ro" not in compose:
        errors.append("docker-compose.yaml missing read-only /frames:ro mount in main")
    if "ENABLE_DEV_FIXTURES=0" not in compose:
        errors.append("docker-compose.yaml missing ENABLE_DEV_FIXTURES=0")
    if "VERIFIER_HOST=127.0.0.1" not in compose:
        errors.append("docker-compose.yaml missing loopback-only VERIFIER_HOST=127.0.0.1")

    task_toml = (tdir / "task.toml").read_text(encoding="utf-8")
    if 'environment_mode = "separate"' not in task_toml:
        errors.append("task.toml missing verifier environment_mode = \"separate\"")
    if 'user = "agent"' not in task_toml:
        errors.append("task.toml missing non-root agent user = \"agent\"")
    if "[[verifier.collect]]" not in task_toml:
        errors.append("task.toml missing [[verifier.collect]] sidecar collector")

    test_sh = (tdir / "tests/test.sh").read_text(encoding="utf-8")
    if "-I -S" not in test_sh:
        errors.append("tests/test.sh must invoke python3 with -I -S isolation flags")

    verify_py = (tdir / "tests/verify.py").read_text(encoding="utf-8")
    if "ProxyHandler({})" not in verify_py:
        errors.append("tests/verify.py missing ProxyHandler({}) direct opener")
    if "os.path.lexists" not in verify_py or "os.replace" not in verify_py:
        errors.append("tests/verify.py missing symlink-safe atomic write guards")
    if "hmac_sha256" not in verify_py or "hmac.compare_digest" not in verify_py:
        errors.append("tests/verify.py missing HMAC-SHA256 bundle authentication")

    # Token hygiene: verifier.token is gitignored and generated via scripts/gen_verifier_tokens.py.
    # If generated locally on disk, both copies must exist, match byte-for-byte, and be 0600.
    tok_tests_path = tdir / "tests/verifier.token"
    tok_rt_path = tdir / "environment/runtime/verifier.token"
    if tok_tests_path.exists() or tok_rt_path.exists():
        if not (tok_tests_path.is_file() and tok_rt_path.is_file()):
            errors.append("partial verifier.token pair on disk (run scripts/gen_verifier_tokens.py)")
        else:
            tok_tests = tok_tests_path.read_text(encoding="utf-8").strip()
            tok_rt = tok_rt_path.read_text(encoding="utf-8").strip()
            if not tok_tests or tok_tests != tok_rt:
                errors.append("verifier.token mismatch between tests/ and environment/runtime/")
            for tp in (tok_tests_path, tok_rt_path):
                if (tp.stat().st_mode & 0o077) != 0:
                    errors.append(
                        f"{tp.relative_to(tdir)} mode {oct(tp.stat().st_mode & 0o777)} is group/other readable (expected 0o600)"
                    )

    # Resource envelope check: declared task.toml [environment] must cover compose main + game-runtime limits.
    env_sec = task_toml.split("[environment]", 1)[-1].split("[", 1)[0] if "[environment]" in task_toml else ""
    m_env_cpu = re.search(r"^\s*cpus\s*=\s*([0-9.]+)", env_sec, re.M)
    m_env_mem = re.search(r"^\s*memory_mb\s*=\s*([0-9]+)", env_sec, re.M)
    compose_cpus = sum(float(x) for x in re.findall(r"^\s*cpus:\s*([0-9.]+)", compose, re.M))
    compose_mem_mb = 0
    for val, unit in re.findall(r"^\s*(?:mem_limit|shm_size):\s*\"?([0-9.]+)\s*([mMgG])b?\"?", compose, re.M):
        compose_mem_mb += int(float(val) * (1024 if unit.lower() == "g" else 1))
    if m_env_cpu and compose_cpus > float(m_env_cpu.group(1)) + 1e-6:
        errors.append(
            f"compose total cpus ({compose_cpus}) exceeds task.toml [environment] cpus ({m_env_cpu.group(1)})"
        )
    if m_env_mem and compose_mem_mb > int(m_env_mem.group(1)):
        errors.append(
            f"compose total mem_limit+shm_size ({compose_mem_mb} MiB) exceeds task.toml [environment] memory_mb ({m_env_mem.group(1)} MiB)"
        )

    # Visual-interaction necessity: canvas or WebGL entry
    index_html = (tdir / "environment/runtime/game-assets/index.html").read_text(encoding="utf-8", errors="ignore")
    has_canvas = ("<canvas" in index_html.lower()) or ("unityloader" in index_html.lower())
    info["visual_canvas_present"] = has_canvas
    if not has_canvas:
        errors.append("index.html lacks <canvas> or WebGL loader")

    # Asset manifest verification if present
    manifest_path = tdir / "environment/runtime/game-assets/ASSET_MANIFEST.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = list(manifest.get("assets", []))
        for sec in ("upstream_files", "local_offline_files"):
            entries.extend(manifest.get(sec, []))
        verified = 0
        for entry in entries:
            fp = manifest_path.parent / entry["path"]
            if not fp.is_file():
                errors.append(f"manifest file missing: {entry['path']}")
                continue
            if fp.stat().st_size != entry["size_bytes"] or _sha256_file(fp) != entry["sha256"]:
                errors.append(f"manifest hash/size mismatch: {entry['path']}")
            verified += 1
        info["manifest_files_verified"] = verified
        if verified == 0:
            errors.append("ASSET_MANIFEST.json has zero verified asset entries")

    # MCP copy sync parity: every canonical mcp-server/ file must match byte-for-byte;
    # a task may additionally contain its own task-local adapter file (`gui_game_mcp/adapters/<adapter>.py`).
    canon = _dir_tree_digest(base / "mcp-server")
    bundled = _dir_tree_digest(tdir / "environment/runtime/mcp-server")
    task_adapter_m = re.search(r"GAME_ADAPTER\s*=\s*([A-Za-z0-9_]+)", compose)
    allowed_extra = (
        {f"gui_game_mcp/adapters/{task_adapter_m.group(1)}.py"} if task_adapter_m else set()
    )
    extra_keys = set(bundled.keys()) - set(canon.keys())
    unexpected_extra = extra_keys - allowed_extra
    missing_or_diff = [k for k, digest in canon.items() if bundled.get(k) != digest]
    sync_ok = (len(missing_or_diff) == 0) and (len(unexpected_extra) == 0)
    info["mcp_sync_ok"] = sync_ok
    if not sync_ok:
        errors.append("bundled mcp-server copy differs from canonical mcp-server/")

    info["has_oracle_solve_sh"] = (tdir / "solution/solve.sh").is_file()
    info["task_tree_sha256"] = hashlib.sha256(
        json.dumps(_dir_tree_digest(tdir), sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    info["errors"] = errors
    return info


def check_dedup(root: Path | None = None) -> list[dict[str, Any]]:
    base = root if root is not None else ROOT
    tasks = discover_tasks(base)
    pairs = []
    grams = {
        t: _tokens_5gram((base / t / "instruction.md").read_text(encoding="utf-8"))
        for t in tasks
    }
    for i in range(len(tasks)):
        for j in range(i + 1, len(tasks)):
            a, b = tasks[i], tasks[j]
            inter = len(grams[a] & grams[b])
            union = max(1, len(grams[a] | grams[b]))
            sim = round(inter / union, 4)
            pairs.append({"pair": [a, b], "jaccard_5gram": sim, "pass": sim < 0.60})
    return pairs


_AUDIT_KEY_ALIASES = {
    "up": "ArrowUp",
    "down": "ArrowDown",
    "left": "ArrowLeft",
    "right": "ArrowRight",
    "arrowup": "ArrowUp",
    "arrowdown": "ArrowDown",
    "arrowleft": "ArrowLeft",
    "arrowright": "ArrowRight",
    "enter": "Enter",
    "return": "Enter",
    "space": " ",
    "spacebar": " ",
    "esc": "Escape",
    "escape": "Escape",
    "tab": "Tab",
    "backspace": "Backspace",
    "delete": "Delete",
    "ctrl": "Control",
    "control": "Control",
    "shift": "Shift",
    "alt": "Alt",
    "meta": "Meta",
}


def _norm_key(raw: Any) -> str:
    s = str(raw or "")
    return _AUDIT_KEY_ALIASES.get(s.lower(), s)


def _normalize_action_sig(kind: Any, params: Any) -> tuple[Any, ...]:
    """Normalize an MCP action into a comparable (type, core_params) signature."""
    k = str(kind or "").lower()
    p = params if isinstance(params, dict) else {}
    try:
        if k == "click":
            return (
                "click",
                int(round(float(p.get("x", 0)))),
                int(round(float(p.get("y", 0)))),
                str(p.get("button", "left")).lower(),
                int(p.get("clicks", 1)),
            )
        if k == "drag":
            return (
                "drag",
                int(round(float(p.get("start_x", 0)))),
                int(round(float(p.get("start_y", 0)))),
                int(round(float(p.get("end_x", 0)))),
                int(round(float(p.get("end_y", 0)))),
                str(p.get("button", "left")).lower(),
            )
        if k == "move":
            return ("move", int(round(float(p.get("x", 0)))), int(round(float(p.get("y", 0)))))
        if k == "scroll":
            return (
                "scroll",
                int(round(float(p.get("x", 0)))),
                int(round(float(p.get("y", 0)))),
                int(round(float(p.get("delta_x", 0)))),
                int(round(float(p.get("delta_y", 0)))),
            )
        if k == "key_press":
            mods = tuple(sorted(_norm_key(m) for m in (p.get("modifiers") or [])))
            return ("key_press", _norm_key(p.get("key")), mods)
        if k in ("key_down", "key_up"):
            return (k, _norm_key(p.get("key")))
        if k == "wait":
            return ("wait", int(round(float(p.get("duration_ms", 0)))))
    except Exception:
        return (k, "malformed")
    return (k,)


def _parse_mp4_header_info(raw: bytes) -> tuple[float | None, int | None, int | None]:
    """Parse duration (sec) and display dimensions (w, h) from MP4 mvhd/tkhd atoms."""
    dur_sec: float | None = None
    width: int | None = None
    height: int | None = None
    mi = raw.find(b"mvhd")
    if mi != -1 and mi + 36 <= len(raw):
        ver = raw[mi + 4]
        try:
            if ver == 0 and mi + 24 <= len(raw):
                ts, dur = struct.unpack(">II", raw[mi + 16 : mi + 24])
            elif ver == 1 and mi + 36 <= len(raw):
                ts, dur = struct.unpack(">IQ", raw[mi + 24 : mi + 36])
            else:
                ts, dur = 0, 0
            if ts > 0:
                dur_sec = round(dur / ts, 3)
        except Exception:
            dur_sec = None
    ti = raw.find(b"tkhd")
    if ti != -1 and ti + 100 <= len(raw):
        ver = raw[ti + 4]
        off = ti + (80 if ver == 0 else 92)
        if off + 8 <= len(raw):
            try:
                w_fx, h_fx = struct.unpack(">II", raw[off : off + 8])
                width, height = (w_fx >> 16), (h_fx >> 16)
            except Exception:
                width = height = None
    return dur_sec, width, height


def _check_video_integrity(
    rdir: Path,
    tel: dict[str, Any],
    art_chk: dict[str, Any] | None,
    manifest_entry: dict[str, Any] | None,
    expected_viewport: tuple[int, int] = (1024, 768),
) -> tuple[str | None, list[str]]:
    """Verify gameplay_annotated.mp4 integrity against telemetry, artifacts_check, and archive manifest."""
    errs: list[str] = []
    mp4_path = rdir / "gameplay_annotated.mp4"
    if not mp4_path.is_file():
        return None, ["missing gameplay_annotated.mp4"]
    raw = mp4_path.read_bytes()
    actual_sha = hashlib.sha256(raw).hexdigest()
    actual_bytes = len(raw)

    dur_sec, w, h = _parse_mp4_header_info(raw)
    if dur_sec is None or dur_sec <= 0.0:
        errs.append(f"gameplay_annotated.mp4 invalid duration ({dur_sec!r})")
    if w is not None and h is not None and (w, h) != expected_viewport:
        errs.append(f"gameplay_annotated.mp4 dimensions {w}x{h} != expected {expected_viewport[0]}x{expected_viewport[1]}")

    rt = tel.get("runtime") or {}
    if isinstance(rt, dict):
        exp_sha = rt.get("annotated_video_sha256")
        if exp_sha is not None and exp_sha != actual_sha:
            errs.append(
                f"gameplay_annotated.mp4 sha256 ({actual_sha[:12]}) != telemetry.runtime.annotated_video_sha256 ({str(exp_sha)[:12]})"
            )
        exp_bytes = rt.get("annotated_video_bytes")
        if exp_bytes is not None and exp_bytes != actual_bytes:
            errs.append(
                f"gameplay_annotated.mp4 bytes ({actual_bytes}) != telemetry.runtime.annotated_video_bytes ({exp_bytes})"
            )

    if isinstance(art_chk, dict):
        f_shas = art_chk.get("file_sha256")
        if isinstance(f_shas, dict) and "gameplay_annotated.mp4" in f_shas:
            if f_shas["gameplay_annotated.mp4"] != actual_sha:
                errs.append("gameplay_annotated.mp4 sha256 disagrees with artifacts_check.json")
        f_bytes = art_chk.get("file_bytes")
        if isinstance(f_bytes, dict) and "gameplay_annotated.mp4" in f_bytes:
            if f_bytes["gameplay_annotated.mp4"] != actual_bytes:
                errs.append("gameplay_annotated.mp4 bytes disagrees with artifacts_check.json")

    if isinstance(manifest_entry, dict):
        m_sha = manifest_entry.get("annotated_mp4_sha256")
        m_bytes = manifest_entry.get("annotated_mp4_bytes")
        if m_sha and m_sha != actual_sha:
            errs.append(
                f"gameplay_annotated.mp4 sha256 ({actual_sha[:12]}) != ARCHIVE_MANIFEST ({str(m_sha)[:12]})"
            )
        if m_bytes is not None and m_bytes != actual_bytes:
            errs.append(
                f"gameplay_annotated.mp4 bytes ({actual_bytes}) != ARCHIVE_MANIFEST ({m_bytes})"
            )

    return actual_sha, errs


def _load_archive_manifest(parent_dir: Path) -> dict[str, dict[str, Any]] | None:
    mpath = parent_dir / "ARCHIVE_MANIFEST.json"
    if not mpath.is_file():
        return None
    try:
        data = json.loads(mpath.read_text(encoding="utf-8"))
        entries = data.get("entries")
        if isinstance(entries, dict):
            return entries
    except Exception:
        return {}
    return {}


def _validate_mp4(path: Path) -> str | None:
    if not path.is_file():
        return f"missing {path.name}"
    size = path.stat().st_size
    if size < 1024:
        return f"{path.name} too small ({size} bytes)"
    raw = path.read_bytes()
    if b"ftyp" not in raw[:64]:
        return f"{path.name} missing MP4 ftyp header"
    if b"moov" not in raw:
        return f"{path.name} missing MP4 moov atom (corrupted or stub file)"
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name,width,height",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            return f"{path.name} failed ffprobe decode check"
        try:
            streams = json.loads(proc.stdout).get("streams") or []
        except Exception:
            streams = []
        if not streams:
            return f"{path.name} contains no decodable video stream"
    return None


def _verify_integrity_sha256(rd: dict[str, Any]) -> str | None:
    reported = rd.get("integrity_sha256")
    if not isinstance(reported, str) or len(reported) != 64:
        return "missing or malformed integrity_sha256 in reward_details.json"
    body = {k: v for k, v in rd.items() if k not in ("integrity_sha256", "hmac_sha256", "hmac_verified")}
    expected = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    if reported != expected:
        return f"integrity_sha256 mismatch (expected {expected[:12]}, got {reported[:12]})"
    return None


def _validate_telemetry(path: Path) -> str | None:
    if not path.is_file():
        return "missing telemetry.json"
    try:
        tel = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return f"corrupted telemetry.json: {exc}"
    if not isinstance(tel, dict):
        return "telemetry.json root must be a JSON object"
    for req_key in ("config", "runtime", "adapter_telemetry", "actions"):
        if req_key not in tel:
            return f"telemetry.json missing key '{req_key}'"
    if not isinstance(tel["actions"], list):
        return "telemetry.json 'actions' must be a list"
    return None


def _parse_iso_ts(raw: Any) -> float | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return datetime.fromisoformat(raw.strip().replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def audit_run_dir(rdir: Path, task_adapters: dict[str, str] | None = None) -> dict[str, Any]:
    """Validate one archived LLM run directory strictly (JSON integrity, reward parity,
    exact tool_call_id -> source_call_id matching, trajectory-to-telemetry/result binding,
    telemetry JSON, MP4 header, artifacts_check)."""
    adapters_map = task_adapters if task_adapters is not None else discover_task_adapters(ROOT)
    rec: dict[str, Any] = {"run": rdir.name, "errors": []}
    for fn in ("reward.txt", "reward_details.json", "harbor_result.json", "telemetry.json", "trajectory.json"):
        if not (rdir / fn).is_file():
            rec["errors"].append(f"missing {fn}")
    mp4_err = _validate_mp4(rdir / "gameplay_annotated.mp4")
    if mp4_err:
        rec["errors"].append(mp4_err)
    tel_err = _validate_telemetry(rdir / "telemetry.json")
    if tel_err:
        rec["errors"].append(tel_err)

    art_chk_path = rdir / "artifacts_check.json"
    art_chk: dict[str, Any] | None = None
    if art_chk_path.is_file():
        try:
            art_chk = json.loads(art_chk_path.read_text(encoding="utf-8"))
            if art_chk.get("ok") is not True:
                rec["errors"].append(f"artifacts_check.json reported missing media: {art_chk.get('missing')}")
        except Exception as exc:
            rec["errors"].append(f"corrupted artifacts_check.json: {exc}")

    if rec["errors"]:
        return rec

    try:
        tr = json.loads((rdir / "trajectory.json").read_text(encoding="utf-8"))
        rd = json.loads((rdir / "reward_details.json").read_text(encoding="utf-8"))
        hr = json.loads((rdir / "harbor_result.json").read_text(encoding="utf-8"))
        tel = json.loads((rdir / "telemetry.json").read_text(encoding="utf-8"))
    except Exception as exc:
        rec["errors"].append(f"corrupted JSON in run archive: {exc}")
        return rec

    if not isinstance(tr, dict) or not isinstance(rd, dict) or not isinstance(hr, dict):
        rec["errors"].append("trajectory.json, reward_details.json, and harbor_result.json must be JSON objects")
        return rec

    # Recompute integrity_sha256 so consistent 3-file score forgery is caught
    sha_err = _verify_integrity_sha256(rd)
    if sha_err:
        rec["errors"].append(sha_err)

    # Cross-check reward.txt == reward_details.json["reward"] == harbor_result.json reward
    try:
        rw_txt = float((rdir / "reward.txt").read_text(encoding="utf-8").strip())
    except Exception as exc:
        rec["errors"].append(f"invalid reward.txt: {exc}")
        rw_txt = None
    rd_rew = rd.get("reward")
    hr_rew = ((hr.get("verifier_result") or {}).get("rewards") or {}).get("reward")
    if rw_txt is None or not isinstance(rd_rew, (int, float)) or isinstance(rd_rew, bool):
        rec["errors"].append("missing or non-numeric reward in reward.txt / reward_details.json")
    else:
        if abs(float(rd_rew) - rw_txt) > 1e-4:
            rec["errors"].append(f"reward.txt ({rw_txt}) != reward_details.json ({rd_rew})")
        if hr_rew is None or isinstance(hr_rew, bool) or abs(float(hr_rew) - rw_txt) > 1e-4:
            rec["errors"].append(f"reward.txt ({rw_txt}) != harbor_result.json ({hr_rew})")

    # Cross-check run directory label, task_name, adapter, and agent identity
    task_name = hr.get("task_name")
    agent_name = ((hr.get("agent_info") or {}).get("name"))
    adapter_name = ((tel.get("adapter_telemetry") or {}).get("adapter"))
    mode = hr.get("verifier_environment_mode")
    actions = tel.get("actions") or []
    if not isinstance(task_name, str) or not task_name:
        rec["errors"].append("missing task_name in harbor_result.json")
    else:
        for known_task, exp_adp in adapters_map.items():
            if rdir.name == known_task or rdir.name.startswith(f"{known_task}_"):
                if task_name != known_task:
                    rec["errors"].append(f"run dir prefix {known_task!r} disagrees with task_name={task_name!r}")
                if adapter_name != exp_adp:
                    rec["errors"].append(f"task {known_task!r} expects adapter {exp_adp!r}, got {adapter_name!r}")
                break
        if task_name in adapters_map and adapter_name != adapters_map[task_name]:
            rec["errors"].append(f"task_name {task_name!r} disagrees with telemetry adapter {adapter_name!r}")
    if not isinstance(agent_name, str) or not agent_name:
        rec["errors"].append("missing agent_info.name in harbor_result.json")
    elif agent_name in ("nop", "oracle"):
        rec["errors"].append(f"control agent {agent_name!r} archived under LLM runs/")
    if mode == "separate":
        if rd.get("hmac_verified") is not True:
            rec["errors"].append("separate-mode run missing hmac_verified=True in reward_details.json")
        if not art_chk_path.is_file():
            rec["errors"].append("separate-mode run missing artifacts_check.json")
    if rw_txt is not None and rw_txt > 0.0 and len(actions) == 0:
        rec["errors"].append("positive reward with zero actions in telemetry.json")

    # Strict non-empty trajectory, tool_call_id -> source_call_id matching, and cross-file
    # binding against harbor_result.json (model + timestamp window) and telemetry.json (action sequence).
    steps = tr.get("steps")
    if not isinstance(steps, list) or len(steps) == 0:
        rec["errors"].append("empty or missing 'steps' in trajectory.json")
        steps = []

    hr_model = ((hr.get("agent_info") or {}).get("model_info") or {}).get("name")
    tr_model = (tr.get("agent") or {}).get("model_name") if isinstance(tr.get("agent"), dict) else None
    if isinstance(hr_model, str) and isinstance(tr_model, str) and hr_model and tr_model and hr_model != tr_model:
        rec["errors"].append(f"trajectory model_name {tr_model!r} disagrees with harbor_result model {hr_model!r}")

    hr_t0 = _parse_iso_ts(hr.get("started_at"))
    hr_t1 = _parse_iso_ts(hr.get("finished_at"))
    checked_timestamps = 0
    out_of_window_ts = 0

    agent_steps = calls = matched = mcp_errors = 0
    traj_action_sigs: list[tuple[Any, ...]] = []
    last_call_action_count = 0
    for s in steps:
        if not isinstance(s, dict):
            rec["errors"].append("non-object step entry in trajectory.json")
            continue
        step_ts = _parse_iso_ts(s.get("timestamp"))
        if step_ts is not None and hr_t0 is not None and hr_t1 is not None:
            checked_timestamps += 1
            if not (hr_t0 - 15.0 <= step_ts <= hr_t1 + 15.0):
                out_of_window_ts += 1
        if s.get("source") != "agent":
            continue
        agent_steps += 1
        tcs = s.get("tool_calls") or []
        res = (s.get("observation") or {}).get("results") or []
        if not isinstance(tcs, list) or not isinstance(res, list):
            rec["errors"].append("malformed tool_calls or observation.results in trajectory.json")
            continue
        res_by_id = {
            r.get("source_call_id"): str(r.get("content", ""))
            for r in res
            if isinstance(r, dict) and isinstance(r.get("source_call_id"), str) and r.get("source_call_id")
        }
        res_ids = set(res_by_id.keys())
        seen_tc_ids: set[str] = set()
        for tc in tcs:
            if not isinstance(tc, dict):
                rec["errors"].append("non-object tool_call entry in trajectory.json")
                continue
            calls += 1
            tc_id = tc.get("tool_call_id")
            if isinstance(tc_id, str) and tc_id:
                if tc_id in seen_tc_ids:
                    rec["errors"].append(f"duplicate tool_call_id {tc_id!r} in trajectory.json")
                seen_tc_ids.add(tc_id)
                if tc_id in res_ids:
                    matched += 1
            fn_name = tc.get("function_name")
            if isinstance(fn_name, str) and fn_name.startswith("mcp__gui-game__"):
                res_txt = res_by_id.get(tc_id, "").lower() if isinstance(tc_id, str) else ""
                if '"ok": false' not in res_txt:
                    short_fn = fn_name.split("__")[-1]
                    args_obj = tc.get("arguments") or {}
                    if short_fn == "execute_actions":
                        if isinstance(args_obj, dict) and isinstance(args_obj.get("actions"), list):
                            batch_sigs = [
                                _normalize_action_sig(sub.get("type"), sub)
                                for sub in args_obj["actions"]
                                if isinstance(sub, dict)
                            ]
                            traj_action_sigs.extend(batch_sigs)
                            last_call_action_count = len(batch_sigs)
                    elif short_fn != "observe":
                        traj_action_sigs.append(_normalize_action_sig(short_fn, args_obj))
                        last_call_action_count = 1
        for r in res:
            if isinstance(r, dict) and '"ok": false' in str(r.get("content", "")).lower() and "mcp__" in str(tcs):
                mcp_errors += 1

    if hr_t0 is not None and hr_t1 is not None:
        if checked_timestamps == 0:
            rec["errors"].append("trajectory.json steps have no timestamps to bind against harbor_result.json")
        elif out_of_window_ts > 0:
            rec["errors"].append(
                f"trajectory.json has {out_of_window_ts}/{checked_timestamps} step timestamps outside "
                "harbor_result.json [started_at, finished_at] window (possible swapped trajectory)"
            )

    tel_action_sigs = [
        _normalize_action_sig((a.get("spec") or {}).get("type"), a.get("spec") or {})
        for a in actions
        if isinstance(a, dict)
    ]
    # Verify action sequence integrity: non-truncated against sealed reward_details & telemetry runtime counters,
    # monotonic step numbering 1..N, and exact parameter-level (coordinates/keys/durations) parity with trajectory.
    rd_metrics = rd.get("metrics") or {}
    tel_rt = tel.get("runtime") or {}
    rd_steps = rd_metrics.get("step_count")
    rd_actions_used = rd_metrics.get("actions_used")
    tel_steps = tel_rt.get("step_count")
    if isinstance(rd_steps, int) and not isinstance(rd_steps, bool) and len(actions) != rd_steps:
        rec["errors"].append(
            f"telemetry.json actions count ({len(actions)}) != reward_details.metrics.step_count ({rd_steps}) "
            "(possible truncated action log)"
        )
    if isinstance(tel_steps, int) and not isinstance(tel_steps, bool) and len(actions) != tel_steps:
        rec["errors"].append(
            f"telemetry.json actions count ({len(actions)}) != telemetry.runtime.step_count ({tel_steps})"
        )
    if isinstance(rd_actions_used, int) and not isinstance(rd_actions_used, bool) and len(actions) < rd_actions_used:
        rec["errors"].append(
            f"telemetry.json actions count ({len(actions)}) < reward_details.metrics.actions_used ({rd_actions_used})"
        )
    step_nums = [a.get("step") for a in actions if isinstance(a, dict)]
    if step_nums != list(range(1, len(actions) + 1)):
        rec["errors"].append("telemetry.json action step numbers are not contiguous 1..N")

    is_timeout_exc = isinstance(hr.get("exception_info"), dict) and "Timeout" in str(
        hr["exception_info"].get("exception_type", "")
    )
    max_uncommitted = max(1, last_call_action_count) if is_timeout_exc else 0
    seq_matches = (traj_action_sigs == tel_action_sigs) or (
        is_timeout_exc
        and len(tel_action_sigs) > 0
        and 0 < (len(traj_action_sigs) - len(tel_action_sigs)) <= max_uncommitted
        and traj_action_sigs[: len(tel_action_sigs)] == tel_action_sigs
    )
    if not seq_matches:
        rec["errors"].append(
            f"trajectory MCP action sequence/parameters ({len(traj_action_sigs)} actions) disagrees with "
            f"telemetry.json ({len(tel_action_sigs)} actions) (possible tampered coordinates/params or swapped/truncated log)"
        )

    manifest_map = _load_archive_manifest(rdir.parent)
    manifest_entry = manifest_map.get(rdir.name) if isinstance(manifest_map, dict) else None
    if isinstance(manifest_map, dict) and manifest_entry is None:
        rec["errors"].append(f"run {rdir.name!r} missing from {rdir.parent.name}/ARCHIVE_MANIFEST.json")
    vp = tel.get("config", {}).get("viewport")
    exp_vp = (int(vp[0]), int(vp[1])) if isinstance(vp, list) and len(vp) == 2 else (1024, 768)
    mp4_sha, vid_errs = _check_video_integrity(rdir, tel, art_chk, manifest_entry, expected_viewport=exp_vp)
    rec["annotated_mp4_sha256"] = mp4_sha
    rec["errors"].extend(vid_errs)

    rec["verifier_environment_mode"] = mode
    rec["has_hmac_verified"] = rd.get("hmac_verified") is True
    rec["reward"] = rd_rew
    rec["task_checksum"] = hr.get("task_checksum")
    rec["model"] = ((hr.get("agent_info") or {}).get("model_info") or {}).get("name")
    rec["agent_steps"] = agent_steps
    rec["tool_calls"] = calls
    rec["matched_tool_calls"] = matched
    rec["call_result_match_rate"] = round(matched / max(1, calls), 4)
    rec["mcp_tool_errors"] = mcp_errors
    rec["blocked_external_count"] = (rd.get("metrics") or {}).get("blocked_external_count")
    if agent_steps == 0:
        rec["errors"].append("trajectory.json has zero agent steps")
    if calls == 0:
        rec["errors"].append("trajectory.json has zero tool calls")
    elif matched != calls:
        rec["errors"].append(f"unmatched tool_call_id in trajectory ({matched}/{calls})")
    if rec["blocked_external_count"] not in (0, None):
        rec["errors"].append("non-zero blocked external requests")
    return rec


def check_runs(runs_dir: Path | None = None, root: Path | None = None) -> list[dict[str, Any]]:
    out = []
    repo_root = root if root is not None else ROOT
    base = runs_dir if runs_dir is not None else (repo_root / "runs")
    if not base.is_dir():
        return out
    adapters_map = discover_task_adapters(repo_root)
    seen_mp4_shas: dict[str, str] = {}
    for rdir in sorted(base.iterdir()):
        if not rdir.is_dir():
            continue
        item = audit_run_dir(rdir, task_adapters=adapters_map)
        sha = item.get("annotated_mp4_sha256")
        if isinstance(sha, str) and sha:
            if sha in seen_mp4_shas:
                item["errors"].append(
                    f"duplicate gameplay_annotated.mp4 sha256 matches {seen_mp4_shas[sha]!r} (possible replaced video)"
                )
            else:
                seen_mp4_shas[sha] = rdir.name
        out.append(item)
    return out


def check_separate_controls(ctrl_dir: Path | None = None, root: Path | None = None) -> list[dict[str, Any]]:
    out = []
    repo_root = root if root is not None else ROOT
    base = ctrl_dir if ctrl_dir is not None else (repo_root / "verification" / "separate_controls")
    if not base.is_dir():
        if ctrl_dir is None:
            return [{"control": "verification/separate_controls", "errors": ["missing verification/separate_controls directory"]}]
        return out
    adapters_map = discover_task_adapters(repo_root)
    seen_controls: set[str] = set()
    for rdir in sorted(base.iterdir()):
        if not rdir.is_dir():
            continue
        seen_controls.add(rdir.name)
        rec: dict[str, Any] = {"control": rdir.name, "errors": []}
        for fn in (
            "harbor_result.json",
            "reward.txt",
            "reward_details.json",
            "telemetry.json",
            "test-stdout.txt",
            "artifacts_check.json",
        ):
            if not (rdir / fn).is_file():
                rec["errors"].append(f"missing {fn}")
        mp4_err = _validate_mp4(rdir / "gameplay_annotated.mp4")
        if mp4_err:
            rec["errors"].append(mp4_err)
        tel_err = _validate_telemetry(rdir / "telemetry.json")
        if tel_err:
            rec["errors"].append(tel_err)
        art_chk_path = rdir / "artifacts_check.json"
        art_chk: dict[str, Any] | None = None
        if art_chk_path.is_file():
            try:
                art_chk = json.loads(art_chk_path.read_text(encoding="utf-8"))
                if art_chk.get("ok") is not True:
                    rec["errors"].append(f"artifacts_check.json failed: {art_chk.get('missing')}")
            except Exception as exc:
                rec["errors"].append(f"corrupted artifacts_check.json: {exc}")
        if rec["errors"]:
            out.append(rec)
            continue
        try:
            hr = json.loads((rdir / "harbor_result.json").read_text(encoding="utf-8"))
            rd = json.loads((rdir / "reward_details.json").read_text(encoding="utf-8"))
            tel = json.loads((rdir / "telemetry.json").read_text(encoding="utf-8"))
            rw_txt = float((rdir / "reward.txt").read_text(encoding="utf-8").strip())
        except Exception as exc:
            rec["errors"].append(f"corrupted control archive file: {exc}")
            out.append(rec)
            continue
        mode = hr.get("verifier_environment_mode")
        exc = hr.get("exception_info")
        hr_rew = ((hr.get("verifier_result") or {}).get("rewards") or {}).get("reward")
        task_name = hr.get("task_name")
        agent_name = (hr.get("agent_info") or {}).get("name")
        adapter_name = (tel.get("adapter_telemetry") or {}).get("adapter")
        actions = tel.get("actions") or []
        rec["verifier_environment_mode"] = mode
        rec["task_name"] = task_name
        rec["agent"] = agent_name
        rec["actions"] = len(actions)
        rec["reward"] = rd.get("reward")
        rec["task_checksum"] = hr.get("task_checksum")
        rec["has_hmac_verified"] = (rd.get("hmac_verified") is True) or (
            isinstance(rd.get("hmac_sha256"), str) and len(rd["hmac_sha256"]) == 64
        )
        rec["has_integrity_sha256"] = _verify_integrity_sha256(rd) is None
        rec["blocked_external_count"] = (rd.get("metrics") or {}).get("blocked_external_count")
        if mode != "separate":
            rec["errors"].append(f"expected separate mode, got {mode!r}")
        if exc is not None:
            rec["errors"].append(f"unexpected exception_info: {exc}")
        sha_err = _verify_integrity_sha256(rd)
        if sha_err:
            rec["errors"].append(sha_err)
        if not rec["has_hmac_verified"]:
            rec["errors"].append("missing hmac_verified / hmac_sha256 proof")
        if (
            hr_rew is None
            or isinstance(hr_rew, bool)
            or isinstance(rd.get("reward"), bool)
            or not isinstance(rd.get("reward"), (int, float))
            or abs(float(hr_rew) - rw_txt) > 1e-6
            or abs(float(rd["reward"]) - rw_txt) > 1e-6
        ):
            rec["errors"].append(f"reward mismatch: harbor={hr_rew} details={rd.get('reward')} txt={rw_txt}")
        if rec["blocked_external_count"] not in (0, None):
            rec["errors"].append("non-zero blocked external requests")

        # Strict semantic validation of control label vs task_name, adapter, agent_name, reward, and actions
        if rdir.name.endswith("_oracle"):
            expected_task = rdir.name[: -len("_oracle")]
            control_kind = "oracle"
        elif rdir.name.endswith("_nop"):
            expected_task = rdir.name[: -len("_nop")]
            control_kind = "nop"
        else:
            expected_task = ""
            control_kind = ""
            rec["errors"].append(f"unrecognized control label {rdir.name!r} (expected <task>_oracle or <task>_nop)")

        if expected_task:
            if task_name != expected_task:
                rec["errors"].append(f"control label task {expected_task!r} disagrees with task_name={task_name!r}")
            if expected_task in adapters_map and adapter_name != adapters_map[expected_task]:
                rec["errors"].append(
                    f"control task {expected_task!r} expects adapter {adapters_map[expected_task]!r}, "
                    f"got {adapter_name!r}"
                )
        if control_kind == "oracle":
            if agent_name != "oracle":
                rec["errors"].append(f"oracle control expects agent_info.name='oracle', got {agent_name!r}")
            if abs(rw_txt - 1.0) > 1e-6:
                rec["errors"].append(f"oracle control expects reward=1.0, got {rw_txt}")
            if len(actions) < 1:
                rec["errors"].append("oracle control has zero recorded actions in telemetry.json")
        elif control_kind == "nop":
            if agent_name != "nop":
                rec["errors"].append(f"nop control expects agent_info.name='nop', got {agent_name!r}")
            if abs(rw_txt) > 1e-6:
                rec["errors"].append(f"nop control expects reward=0.0, got {rw_txt}")
            if len(actions) != 0:
                rec["errors"].append(f"nop control expects 0 recorded actions, got {len(actions)}")

        # Action count parity & video integrity checks for controls
        rd_metrics = rd.get("metrics") or {}
        tel_rt = tel.get("runtime") or {}
        rd_steps = rd_metrics.get("step_count")
        tel_steps = tel_rt.get("step_count")
        if isinstance(rd_steps, int) and not isinstance(rd_steps, bool) and len(actions) != rd_steps:
            rec["errors"].append(f"control actions ({len(actions)}) != reward_details.metrics.step_count ({rd_steps})")
        if isinstance(tel_steps, int) and not isinstance(tel_steps, bool) and len(actions) != tel_steps:
            rec["errors"].append(f"control actions ({len(actions)}) != telemetry.runtime.step_count ({tel_steps})")
        ctrl_manifest = _load_archive_manifest(base)
        ctrl_entry = ctrl_manifest.get(rdir.name) if isinstance(ctrl_manifest, dict) else None
        if isinstance(ctrl_manifest, dict) and ctrl_entry is None:
            rec["errors"].append(f"control {rdir.name!r} missing from separate_controls/ARCHIVE_MANIFEST.json")
        vp = tel.get("config", {}).get("viewport")
        exp_vp = (int(vp[0]), int(vp[1])) if isinstance(vp, list) and len(vp) == 2 else (1024, 768)
        mp4_sha, vid_errs = _check_video_integrity(rdir, tel, art_chk, ctrl_entry, expected_viewport=exp_vp)
        rec["annotated_mp4_sha256"] = mp4_sha
        rec["errors"].extend(vid_errs)

        out.append(rec)

    if ctrl_dir is None:
        required_tasks = [t for t in CORE_BENCHMARK_TASKS if (repo_root / t / "task.toml").is_file()]
        for task in required_tasks:
            for suffix in ("nop", "oracle"):
                expected_name = f"{task}_{suffix}"
                if expected_name not in seen_controls:
                    out.append({"control": expected_name, "errors": [f"missing required control archive {expected_name}"]})
    return out


def check_leaks(root: Path | None = None) -> list[dict[str, Any]]:
    base = root if root is not None else ROOT
    rx = re.compile("|".join(LEAK_PATTERNS), re.IGNORECASE)
    binary_ext = {".mp4", ".png", ".jpg", ".wasm", ".data", ".unityweb", ".wav", ".ogg", ".ico", ".gif", ".pyc"}
    hits = []
    for cur_root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for f in files:
            p = Path(cur_root) / f
            if p.suffix.lower() in binary_ext or p.name == "audit_pipeline.py":
                continue
            txt = p.read_text(encoding="utf-8", errors="ignore")
            for lineno, line in enumerate(txt.splitlines(), 1):
                m = rx.search(line)
                if m:
                    hits.append({"file": p.relative_to(base).as_posix(), "line": lineno, "match": m.group(0)})
    return hits


def main() -> None:
    parser = argparse.ArgumentParser(description="Run offline QA and anti-cheat audit across WebGamePlay tasks.")
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root to audit (auto-discovers all tasks).")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional path to write JSON audit report.")
    args = parser.parse_args()
    repo_root = args.root.resolve()
    tasks = discover_tasks(repo_root)

    report = {
        "tasks": [check_task(t, root=repo_root) for t in tasks],
        "instruction_dedup": check_dedup(root=repo_root),
        "runs_qa": check_runs(root=repo_root),
        "separate_controls_qa": check_separate_controls(root=repo_root),
        "secret_and_hygiene_leaks": check_leaks(root=repo_root),
    }

    # Cross-archive MP4 uniqueness across runs/ and verification/separate_controls/
    seen_all_mp4: dict[str, str] = {}
    for bucket, key in ((report["runs_qa"], "run"), (report["separate_controls_qa"], "control")):
        for entry in bucket:
            sha = entry.get("annotated_mp4_sha256")
            label = f"{key}:{entry.get(key)}"
            if isinstance(sha, str) and sha:
                if sha in seen_all_mp4:
                    entry["errors"].append(
                        f"gameplay_annotated.mp4 sha256 duplicates {seen_all_mp4[sha]} (possible replaced video)"
                    )
                else:
                    seen_all_mp4[sha] = label

    all_errors = (
        [e for t in report["tasks"] for e in t["errors"]]
        + [f"dedup failed: {p}" for p in report["instruction_dedup"] if not p["pass"]]
        + [e for r in report["runs_qa"] for e in r["errors"]]
        + [e for c in report["separate_controls_qa"] for e in c["errors"]]
        + [f"leak: {h}" for h in report["secret_and_hygiene_leaks"]]
    )
    report["ok"] = len(all_errors) == 0

    rendered = json.dumps(report, indent=2)
    if args.json_out:
        args.json_out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    sys.exit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
