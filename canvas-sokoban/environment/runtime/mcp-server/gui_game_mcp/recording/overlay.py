"""Visual HUD and action-marker overlay renderer for annotated gameplay videos."""

from __future__ import annotations

import io
import math
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

KEY_GLYPHS = {
    "ArrowUp": "↑ Up",
    "ArrowDown": "↓ Down",
    "ArrowLeft": "← Left",
    "ArrowRight": "→ Right",
    "Enter": "↵ Enter",
    "Space": "␣ Space",
    "Escape": "⎋ Esc",
    "Backspace": "⌫ Back",
}

KIND_COLORS: dict[str, tuple[int, int, int]] = {
    "boot": (92, 112, 142),
    "observe": (45, 168, 178),
    "click": (235, 87, 87),
    "move": (86, 182, 242),
    "drag": (242, 178, 48),
    "scroll": (72, 204, 132),
    "key": (76, 154, 255),
    "wait": (162, 122, 248),
}


@dataclass
class ActionOverlay:
    step: int
    label: str
    kind: str  # "observe" | "click" | "move" | "drag" | "scroll" | "key" | "wait" | "boot"
    x: int | None = None
    y: int | None = None
    end_x: int | None = None
    end_y: int | None = None
    virtual_time_ms: float = 0.0
    progress_hint: str = ""
    phase: float = 0.5  # 0..1 progress along action for animated ripple / arrow


def load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Menlo.ttc",
    ):
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


class OverlayRenderer:
    """Renders 2x-supersampled 44px top HUD bar and 1x canvas cursor/drag/key markers."""

    def __init__(self) -> None:
        self._font_badge_2x = load_font(28)
        self._font_hud_2x = load_font(27)
        self._font_key_1x = load_font(19)
        self._font_tag_1x = load_font(11)

    @staticmethod
    def format_clock(v_ms: float) -> str:
        total_s = max(0.0, v_ms / 1000.0)
        mins = int(total_s // 60)
        secs = total_s - mins * 60
        return f"{mins:02d}:{secs:04.1f}"

    @staticmethod
    def pretty_key_label(raw_label: str) -> str:
        inner = raw_label
        prefix = ""
        if raw_label.startswith("key(") and raw_label.endswith(")"):
            inner = raw_label[4:-1]
        elif raw_label.startswith("key_down(") and raw_label.endswith(")"):
            inner = raw_label[9:-1]
            prefix = "HOLD "
        elif raw_label.startswith("key_up(") and raw_label.endswith(")"):
            inner = raw_label[7:-1]
            prefix = "UP "
        return f"{prefix}{KEY_GLYPHS.get(inner, inner)}"

    def render(self, base: Image.Image, ov: ActionOverlay) -> Image.Image:
        w, h = base.size
        s = 2  # 2x supersampling localized to the 44px top HUD bar
        bar_h_1x = 44
        W_bar, H_bar = w * s, bar_h_1x * s
        hud_2x = Image.new("RGBA", (W_bar, H_bar), (0, 0, 0, 0))
        hud_draw = ImageDraw.Draw(hud_2x)

        accent = KIND_COLORS.get(ov.kind, (86, 156, 214))

        hud_draw.rectangle([(0, 0), (W_bar, H_bar)], fill=(10, 14, 24, 215))
        hud_draw.rectangle([(0, H_bar - 2), (W_bar, H_bar)], fill=(accent[0], accent[1], accent[2], 175))

        step_txt = f"STEP {ov.step:03d}"
        sb = hud_draw.textbbox((0, 0), step_txt, font=self._font_badge_2x)
        pill_w = (sb[2] - sb[0]) + 28 * s
        pill_h = 28 * s
        px0, py0 = 12 * s, (H_bar - pill_h) // 2
        hud_draw.rounded_rectangle(
            [(px0, py0), (px0 + pill_w, py0 + pill_h)],
            radius=8 * s,
            fill=(accent[0], accent[1], accent[2], 235),
        )
        hud_draw.text(
            (px0 + 14 * s, py0 + (pill_h - (sb[3] - sb[1])) // 2 - sb[1]),
            step_txt,
            fill=(10, 14, 22, 255),
            font=self._font_badge_2x,
        )

        act_x = px0 + pill_w + 14 * s
        act_txt = ov.label[:40]
        ab = hud_draw.textbbox((0, 0), act_txt, font=self._font_hud_2x)
        hud_draw.text(
            (act_x, (H_bar - (ab[3] - ab[1])) // 2 - ab[1]),
            act_txt,
            fill=(242, 246, 255, 255),
            font=self._font_hud_2x,
        )

        right_parts = [f"GAME {self.format_clock(ov.virtual_time_ms)}"]
        if ov.progress_hint:
            right_parts.append(ov.progress_hint)
        right_txt = "  |  ".join(right_parts)
        rb = hud_draw.textbbox((0, 0), right_txt, font=self._font_hud_2x)
        rw = rb[2] - rb[0]
        rx = max(act_x + (ab[2] - ab[0]) + 24 * s, W_bar - rw - 16 * s)
        hud_draw.rounded_rectangle(
            [(rx - 10 * s, py0), (W_bar - 10 * s, py0 + pill_h)],
            radius=7 * s,
            fill=(26, 34, 52, 210),
            outline=(90, 120, 170, 130),
            width=2,
        )
        hud_draw.text(
            (rx, (H_bar - (rb[3] - rb[1])) // 2 - rb[1]),
            right_txt,
            fill=(206, 228, 255, 255),
            font=self._font_hud_2x,
        )

        layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        layer.paste(hud_2x.resize((w, bar_h_1x), resample=Image.Resampling.LANCZOS), (0, 0))
        draw = ImageDraw.Draw(layer)

        if ov.kind == "click" and ov.x is not None and ov.y is not None:
            cx, cy = ov.x, ov.y
            p = max(0.0, min(1.0, ov.phase))
            r_glow = int(20 + 22 * p)
            alpha_glow = max(30, int(110 * (1.0 - 0.65 * p)))
            draw.ellipse(
                [(cx - r_glow, cy - r_glow), (cx + r_glow, cy + r_glow)],
                fill=(255, 90, 90, alpha_glow // 2),
                outline=(255, 95, 95, alpha_glow),
                width=2,
            )
            r_ring = int(12 + 16 * p)
            alpha_ring = max(90, int(245 * (1.0 - 0.45 * p)))
            draw.ellipse(
                [(cx - r_ring, cy - r_ring), (cx + r_ring, cy + r_ring)],
                outline=(255, 72, 72, alpha_ring),
                width=3,
            )
            draw.ellipse(
                [(cx - 6, cy - 6), (cx + 6, cy + 6)],
                fill=(255, 232, 92, 250),
                outline=(255, 45, 45, 255),
                width=2,
            )
            coord_txt = f"({ov.x}, {ov.y})"
            cb = draw.textbbox((0, 0), coord_txt, font=self._font_tag_1x)
            tw, th = cb[2] - cb[0], cb[3] - cb[1]
            tx = min(w - tw - 24, cx + 18)
            ty = max(bar_h_1x + 8, cy - 26)
            draw.rounded_rectangle(
                [(tx - 8, ty - 5), (tx + tw + 8, ty + th + 5)],
                radius=6,
                fill=(14, 18, 30, 210),
                outline=(255, 95, 95, 200),
                width=1,
            )
            draw.text((tx, ty - cb[1]), coord_txt, fill=(255, 235, 190, 255), font=self._font_tag_1x)

        elif ov.kind == "move" and ov.x is not None and ov.y is not None:
            cx, cy = ov.x, ov.y
            draw.ellipse(
                [(cx - 9, cy - 9), (cx + 9, cy + 9)],
                fill=(86, 182, 242, 65),
                outline=(96, 216, 255, 240),
                width=3,
            )

        elif (
            ov.kind == "drag"
            and ov.x is not None
            and ov.y is not None
            and ov.end_x is not None
            and ov.end_y is not None
        ):
            sx, sy, ex, ey = ov.x, ov.y, ov.end_x, ov.end_y
            p = max(0.05, min(1.0, ov.phase))
            cx = int(sx + (ex - sx) * p)
            cy = int(sy + (ey - sy) * p)

            draw.line([(sx, sy), (ex, ey)], fill=(0, 0, 0, 130), width=6)
            draw.line([(sx, sy), (ex, ey)], fill=(0, 220, 255, 130), width=3)
            draw.line([(sx, sy), (cx, cy)], fill=(255, 204, 48, 245), width=5)
            draw.ellipse(
                [(sx - 8, sy - 8), (sx + 8, sy + 8)],
                fill=(0, 225, 255, 245),
                outline=(12, 18, 30, 255),
                width=2,
            )
            angle = math.atan2(ey - sy, ex - sx)
            head_len = 18
            left = (ex - head_len * math.cos(angle - math.pi / 6), ey - head_len * math.sin(angle - math.pi / 6))
            right = (ex - head_len * math.cos(angle + math.pi / 6), ey - head_len * math.sin(angle + math.pi / 6))
            draw.polygon([(ex, ey), left, right], fill=(255, 204, 48, 250), outline=(12, 18, 30, 240))
            draw.ellipse(
                [(cx - 14, cy - 14), (cx + 14, cy + 14)],
                fill=(255, 92, 92, 70),
                outline=(255, 84, 84, 245),
                width=3,
            )
            draw.ellipse([(cx - 4, cy - 4), (cx + 4, cy + 4)], fill=(255, 255, 255, 255))

        elif ov.kind == "scroll" and ov.x is not None and ov.y is not None:
            cx, cy = ov.x, ov.y
            draw.ellipse(
                [(cx - 18, cy - 18), (cx + 18, cy + 18)],
                fill=(72, 204, 132, 45),
                outline=(100, 245, 156, 240),
                width=3,
            )

        elif ov.kind == "key":
            badge_text = self.pretty_key_label(ov.label)
            kb = draw.textbbox((0, 0), badge_text, font=self._font_key_1x)
            tw, th = kb[2] - kb[0], kb[3] - kb[1]
            pad_x, pad_y = 22, 12
            bw, bh = tw + 2 * pad_x, th + 2 * pad_y
            bx0, by1 = (w - bw) // 2, h - 20
            by0 = by1 - bh
            draw.rounded_rectangle([(bx0 + 2, by0 + 3), (bx0 + bw + 2, by1 + 3)], radius=12, fill=(0, 0, 0, 140))
            draw.rounded_rectangle(
                [(bx0, by0), (bx0 + bw, by1)],
                radius=12,
                fill=(18, 26, 44, 232),
                outline=(98, 186, 255, 245),
                width=2,
            )
            draw.text((bx0 + pad_x, by0 + pad_y - kb[1]), badge_text, fill=(255, 240, 138, 255), font=self._font_key_1x)

        return Image.alpha_composite(base, layer)


def add_coordinate_grid(png_bytes: bytes, step_px: int = 128) -> bytes:
    """Optional visual coordinate grid overlay for observe(show_grid=True)."""
    img = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
    w, h = img.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = load_font(12)
    for x in range(step_px, w, step_px):
        draw.line([(x, 0), (x, h)], fill=(255, 255, 255, 85), width=1)
        draw.rectangle([(x + 2, 2), (x + 36, 18)], fill=(0, 0, 0, 150))
        draw.text((x + 4, 3), str(x), fill=(255, 255, 0, 230), font=font)
    for y in range(step_px, h, step_px):
        draw.line([(0, y), (w, y)], fill=(255, 255, 255, 85), width=1)
        draw.rectangle([(2, y + 2), (36, y + 18)], fill=(0, 0, 0, 150))
        draw.text((4, y + 3), str(y), fill=(255, 255, 0, 230), font=font)
    out = Image.alpha_composite(img, overlay).convert("RGB")
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()
