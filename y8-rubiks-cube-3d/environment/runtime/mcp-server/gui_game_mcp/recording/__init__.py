"""Dual-track gameplay recording package (overlay rendering, FFmpeg encoding, frame management)."""

from .encoder import encode_annotated_mp4, export_raw_video
from .overlay import ActionOverlay, OverlayRenderer, add_coordinate_grid, load_font
from .recorder import GameplayRecorder

__all__ = [
    "ActionOverlay",
    "OverlayRenderer",
    "GameplayRecorder",
    "add_coordinate_grid",
    "load_font",
    "encode_annotated_mp4",
    "export_raw_video",
]
