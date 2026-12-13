"""FFmpeg encoding helpers for annotated and raw gameplay videos."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def encode_annotated_mp4(frames_dir: Path, recording_dir: Path, fps: int, frame_count: int) -> Path | None:
    """Encode captured idle-free annotated frames to H.264 MP4; remove partial output on failure."""
    if frame_count <= 0:
        return None
    out_path = recording_dir / "gameplay_annotated.mp4"
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    cmd = [
        ffmpeg,
        "-y",
        "-framerate",
        str(fps),
        "-i",
        str(frames_dir / "frame_%06d.jpg"),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(out_path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=90)
    except subprocess.TimeoutExpired:
        out_path.unlink(missing_ok=True)
        return None
    if res.returncode != 0 or not out_path.is_file():
        out_path.unlink(missing_ok=True)
        return None
    return out_path


def export_raw_video(raw_webm_path: Path | None, recording_dir: Path) -> Path | None:
    """Convert Playwright raw WebM to H.264 MP4 with bounded timeout (falls back to raw WebM)."""
    if not raw_webm_path or not raw_webm_path.is_file():
        return None
    out_mp4 = recording_dir / "gameplay_raw.mp4"
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        cmd = [
            ffmpeg,
            "-y",
            "-i",
            str(raw_webm_path),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "24",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=45)
            if res.returncode == 0 and out_mp4.is_file():
                return out_mp4
            out_mp4.unlink(missing_ok=True)
        except subprocess.TimeoutExpired:
            out_mp4.unlink(missing_ok=True)
    fallback = recording_dir / "gameplay_raw.webm"
    if raw_webm_path != fallback:
        shutil.copyfile(raw_webm_path, fallback)
    return fallback
