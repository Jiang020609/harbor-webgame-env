#!/usr/bin/env python3
"""Generate fresh per-package Verifier tokens (build artifacts; never commit them).

Why this exists
---------------
`tests/verify.py` authenticates to the trusted `game-runtime:8001` Verifier API with a
bearer token. The same value must be present in two places:

  * `tests/verifier.token`                    -> handed to the grader only AFTER the agent exits
  * `environment/runtime/verifier.token`      -> baked into the trusted sidecar image

Committing those files turns the token into a permanent public constant (it stays in git
history forever and never rotates). They are therefore gitignored and generated here,
once per package build. Run this before `docker build` / `harbor run`; use `--force`
to rotate.

Usage:
    python3 scripts/gen_verifier_tokens.py            # generate if missing/mismatched
    python3 scripts/gen_verifier_tokens.py --force    # rotate every task
    python3 scripts/gen_verifier_tokens.py --check    # CI: exit 1 if not ready
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELATIVE_PATHS = ("environment/runtime/verifier.token", "tests/verifier.token")
TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")


def discover_tasks(root: Path = ROOT) -> list[Path]:
    """Auto-discover Harbor WebGame task directories (including newly scaffolded tasks)."""
    tasks: list[Path] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        if (child / "task.toml").is_file() and (child / "environment" / "runtime" / "Dockerfile").is_file():
            tasks.append(child)
    return tasks


def token_paths(task_dir: Path) -> list[Path]:
    return [task_dir / rel for rel in RELATIVE_PATHS]


def read_token(path: Path) -> str | None:
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8").strip()


def task_ready(task_dir: Path) -> tuple[bool, str]:
    paths = token_paths(task_dir)
    tokens = [read_token(p) for p in paths]
    if any(t is None for t in tokens):
        missing = [str(p.relative_to(task_dir)) for p, t in zip(paths, tokens) if t is None]
        return False, f"missing: {', '.join(missing)}"
    if any(not TOKEN_RE.match(t) for t in tokens):
        return False, "token is not 64 lowercase hex chars"
    if len(set(tokens)) != 1:
        return False, "the two copies differ (runtime image would reject the tests-side token)"
    for p in paths:
        mode = stat.S_IMODE(p.stat().st_mode)
        if (mode & 0o077) != 0:
            return False, f"{p.relative_to(task_dir)} has overly permissive mode {oct(mode)} (expected 0o600)"
    return True, "ok"


def write_token(task_dir: Path) -> str:
    token = secrets.token_hex(32)
    payload = (token + "\n").encode("utf-8")
    # Set a deterministic per-token mtime within the past hour so Linux coarse kernel
    # timestamps (4ms jiffies) cannot give two tasks identical (name, size, mode, mtime)
    # and trigger a Docker BuildKit filesync cache collision across sequential task builds.
    now_sec = int(time.time())
    sec_offset = (int(token[:8], 16) % 3599) + 1
    nsec_part = int(token[8:16], 16) % 1_000_000_000
    unique_mtime_ns = (now_sec - sec_offset) * 1_000_000_000 + nsec_part
    for path in token_paths(task_dir):
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() or path.is_symlink():
            path.unlink()
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        os.chmod(path, 0o600)
        os.utime(path, ns=(unique_mtime_ns, unique_mtime_ns))
    return token


def tracked_token_files() -> list[str]:
    """Report token files that are still tracked by git (a leak waiting to happen)."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "*verifier.token"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return []
    return [line for line in out.stdout.splitlines() if line.strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="Rotate every task even if already valid")
    parser.add_argument("--check", action="store_true", help="Only validate; exit 1 if anything is missing")
    parser.add_argument("--task-dir", type=Path, action="append", default=None, help="Explicit task dir(s) to check/generate")
    args = parser.parse_args()

    task_dirs = [p.resolve() for p in args.task_dir] if args.task_dir else discover_tasks(ROOT)
    if not task_dirs:
        print("[tokens] ERROR: no Harbor tasks discovered", file=sys.stderr)
        return 1

    problems: list[str] = []
    for task_dir in task_dirs:
        ready, why = task_ready(task_dir)
        if args.check:
            if not ready:
                problems.append(f"{task_dir.name}: {why}")
            continue
        if ready and not args.force:
            print(f"[tokens] {task_dir.name}: reusing existing token ({why})")
            continue
        write_token(task_dir)
        print(f"[tokens] {task_dir.name}: wrote new token to {', '.join(str(p.relative_to(task_dir)) for p in token_paths(task_dir))}")

    tracked = tracked_token_files()
    if tracked:
        problems.append(
            "still tracked by git (run `git rm --cached <file>`): " + ", ".join(tracked)
        )

    if problems:
        for p in problems:
            print(f"[tokens] ERROR: {p}", file=sys.stderr)
        return 1

    print(f"[tokens] OK: all {len(task_dirs)} discovered task(s) have a consistent, untracked token.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
