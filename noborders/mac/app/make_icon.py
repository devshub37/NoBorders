"""Generate the Obsidian/Ivory/Bronze Concept A macOS AppIcon.icns and Windows .ico for NoBorders."""

from __future__ import annotations

import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

_MASTER_PATH = Path(__file__).resolve().with_name("icon_master.png")


def _squircle_mask(size: int, n: float = 4.6) -> Image.Image:
    """Return a crisp supersampled Apple-style continuous squircle mask."""
    ss = 4
    sw = size * ss
    c = (sw - 1) / 2.0
    r = sw * 0.496
    pts = []
    steps = 720
    for i in range(steps):
        t = 2.0 * math.pi * i / steps
        ct, st = math.cos(t), math.sin(t)
        pts.append(
            (
                c + math.copysign(abs(ct) ** (2.0 / n), ct) * r,
                c + math.copysign(abs(st) ** (2.0 / n), st) * r,
            )
        )
    mask = Image.new("L", (sw, sw), 0)
    ImageDraw.Draw(mask).polygon(pts, fill=255)
    return mask.resize((size, size), Image.Resampling.LANCZOS)


def _draw_fallback_icon(size: int = 1024) -> Image.Image:
    """Fallback Concept A Dissolving Bridge icon if icon_master.png is unavailable."""
    img = Image.new("RGB", (size, size), (17, 15, 13))
    draw = ImageDraw.Draw(img)
    s = size / 128.0
    draw.rounded_rectangle([22 * s, 37 * s, 68 * s, 91 * s], radius=11 * s, fill=(246, 240, 230))
    draw.rounded_rectangle(
        [65 * s, 24 * s, 105 * s, 104 * s],
        radius=13 * s,
        fill=(125, 78, 45),
        outline=(198, 154, 114),
        width=max(2, int(round(2 * s))),
    )
    draw.rounded_rectangle([46 * s, 56 * s, 82 * s, 72 * s], radius=8 * s, fill=(251, 246, 238))
    for cx in (54 * s, 74 * s):
        draw.ellipse([cx - 3.6 * s, 64 * s - 3.6 * s, cx + 3.6 * s, 64 * s + 3.6 * s], fill=(255, 255, 255))
    return img


def _load_master(size: int = 1024) -> Image.Image:
    if _MASTER_PATH.is_file():
        src = Image.open(_MASTER_PATH).convert("RGBA")
        if src.size != (size, size):
            src = src.resize((size, size), Image.Resampling.LANCZOS)
        return src
    return _draw_fallback_icon(size).convert("RGBA")


def _draw_master_icon(size: int = 1024, *, inset_ratio: float = 0.088, drop_shadow: bool = True) -> Image.Image:
    """Mask the canonical 1024x1024 master into a macOS/Windows continuous squircle."""
    raw = _load_master(size)
    inner = max(1, int(round(size * (1.0 - 2.0 * inset_ratio))))
    off = (size - inner) // 2
    sq = raw.resize((inner, inner), Image.Resampling.LANCZOS)
    mask = _squircle_mask(inner)

    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    if drop_shadow and inset_ratio >= 0.04:
        sh = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        sh_off_y = max(1, int(round(size * 0.012)))
        sh.paste(Image.new("RGBA", (inner, inner), (0, 0, 0, 110)), (off, off + sh_off_y), mask)
        sh = sh.filter(ImageFilter.GaussianBlur(max(1.0, size * 0.022)))
        out.alpha_composite(sh)

    fg = Image.new("RGBA", (inner, inner), (0, 0, 0, 0))
    fg.paste(sq, (0, 0), mask)
    out.alpha_composite(fg, (off, off))
    return out


def build_icns(output_icns: Path) -> None:
    master = _draw_master_icon(1024, inset_ratio=0.088, drop_shadow=True)
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "AppIcon.iconset"
        iconset.mkdir(parents=True, exist_ok=True)
        specs = [
            ("icon_16x16.png", 16),
            ("icon_16x16@2x.png", 32),
            ("icon_32x32.png", 32),
            ("icon_32x32@2x.png", 64),
            ("icon_128x128.png", 128),
            ("icon_128x128@2x.png", 256),
            ("icon_256x256.png", 256),
            ("icon_256x256@2x.png", 512),
            ("icon_512x512.png", 512),
            ("icon_512x512@2x.png", 1024),
        ]
        for fname, px in specs:
            resized = master.resize((px, px), Image.Resampling.LANCZOS)
            resized.save(iconset / fname, format="PNG")

        output_icns.parent.mkdir(parents=True, exist_ok=True)
        if shutil.which("iconutil"):
            subprocess.run(
                ["iconutil", "-c", "icns", str(iconset), "-o", str(output_icns)],
                check=True,
            )


def build_ico(output_ico: Path) -> None:
    """Generate a multi-resolution Windows .ico icon for NoBorders."""
    master = _draw_master_icon(512, inset_ratio=0.024, drop_shadow=False)
    output_ico.parent.mkdir(parents=True, exist_ok=True)
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    master.save(output_ico, format="ICO", sizes=sizes)


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("AppIcon.icns")
    if out.suffix.lower() == ".ico":
        build_ico(out)
    else:
        build_icns(out)
