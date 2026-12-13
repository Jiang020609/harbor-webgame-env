"""Bounded idle-free annotated frame recorder with hard-linked repeats and atomic final frame."""

from __future__ import annotations

import io
import os
import shutil
from pathlib import Path

from PIL import Image

from .encoder import encode_annotated_mp4 as _encode_annotated_mp4
from .encoder import export_raw_video as _export_raw_video
from .overlay import ActionOverlay, OverlayRenderer, load_font


class GameplayRecorder:
    def __init__(self, recording_dir: Path, fps: int = 15, max_frames: int | None = None) -> None:
        self.recording_dir = recording_dir
        self.frames_dir = recording_dir / "annotated_frames"
        self.raw_dir = recording_dir / "raw_playwright"
        self.fps = max(5, min(fps, 30))
        if max_frames is None:
            try:
                max_frames = int(os.environ.get("MAX_ANNOTATED_FRAMES", "9000"))
            except ValueError:
                max_frames = 9000
        self.max_frames = max(30, max_frames)
        self.frame_index = 0
        self.frames_dropped = 0
        self.recording_dir.mkdir(parents=True, exist_ok=True)
        self.frames_dir.mkdir(parents=True, exist_ok=True)
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self._renderer = OverlayRenderer()

    @staticmethod
    def _load_font(size: int):
        return load_font(size)

    def add_frame(
        self,
        image_bytes: bytes,
        overlay: ActionOverlay,
        repeat: int = 1,
        *,
        force_final: bool = False,
    ) -> None:
        """Annotate a single captured frame and write it (bounded by max_frames, hard-linked repeats)."""
        repeat = max(1, min(repeat, 30))
        if self.frame_index >= self.max_frames:
            if not force_final:
                self.frames_dropped += repeat
                return
            img = Image.open(io.BytesIO(image_bytes)).convert("RGBA")
            annotated = self._renderer.render(img, overlay).convert("RGB")
            final_slot = self.frames_dir / f"frame_{self.max_frames - 1:06d}.jpg"
            # Write to a fresh temp inode then os.replace() so hard-linked earlier frames are never mutated.
            tmp_slot = self.frames_dir / f".final_tmp_{os.getpid()}.jpg"
            try:
                annotated.save(tmp_slot, format="JPEG", quality=85, subsampling=2)
                os.replace(tmp_slot, final_slot)
            except Exception:
                tmp_slot.unlink(missing_ok=True)
                raise
            return

        allowed = min(repeat, self.max_frames - self.frame_index)
        if allowed < repeat:
            self.frames_dropped += repeat - allowed
        img = Image.open(io.BytesIO(image_bytes)).convert("RGBA")
        annotated = self._renderer.render(img, overlay).convert("RGB")
        first_path = self.frames_dir / f"frame_{self.frame_index:06d}.jpg"
        annotated.save(first_path, format="JPEG", quality=85, subsampling=2)
        self.frame_index += 1
        for _ in range(allowed - 1):
            dup_path = self.frames_dir / f"frame_{self.frame_index:06d}.jpg"
            try:
                os.link(first_path, dup_path)
            except OSError:
                shutil.copyfile(first_path, dup_path)
            self.frame_index += 1

    def encode_annotated_mp4(self) -> Path | None:
        return _encode_annotated_mp4(self.frames_dir, self.recording_dir, self.fps, self.frame_index)

    def export_raw_video(self, raw_webm_path: Path | None) -> Path | None:
        return _export_raw_video(raw_webm_path, self.recording_dir)
