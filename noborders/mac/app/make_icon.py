"""Generate the Obsidian/White/Brown macOS AppIcon.icns for NoBorders.app."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw


def _draw_master_icon(size: int = 1024) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    margin = int(size * 0.08)
    radius = int(size * 0.22)
    box = [margin, margin, size - margin, size - margin]

    # Obsidian Black rounded squircle background with subtle warm border
    draw.rounded_rectangle(box, radius=radius, fill=(17, 15, 13, 255), outline=(62, 48, 36, 255), width=12)

    # Inner subtle warm ring
    inset = margin + 26
    draw.rounded_rectangle(
        [inset, inset, size - inset, size - inset],
        radius=radius - 20,
        outline=(125, 78, 45, 90),
        width=4,
    )

    # Left crisp white device card
    l_box = [int(size * 0.22), int(size * 0.30), int(size * 0.56), int(size * 0.66)]
    draw.rounded_rectangle(l_box, radius=44, fill=(255, 255, 255, 255))

    # Right saddle brown phone/device card overlapping seamlessly (NoBorders bridge)
    r_box = [int(size * 0.44), int(size * 0.34), int(size * 0.78), int(size * 0.70)]
    draw.rounded_rectangle(r_box, radius=44, fill=(125, 78, 45, 255), outline=(17, 15, 13, 255), width=10)

    # Center bridge arrows / dots in pure white + warm ivory
    cx, cy = size // 2, size // 2
    draw.rounded_rectangle([cx - 64, cy - 20, cx + 64, cy + 20], radius=20, fill=(248, 245, 240, 255))
    draw.ellipse([cx - 46, cy - 10, cx - 26, cy + 10], fill=(17, 15, 13, 255))
    draw.ellipse([cx + 26, cy - 10, cx + 46, cy + 10], fill=(125, 78, 45, 255))

    return img


def build_icns(output_icns: Path) -> None:
    master = _draw_master_icon(1024)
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
    master = _draw_master_icon(512)
    output_ico.parent.mkdir(parents=True, exist_ok=True)
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    master.save(output_ico, format="ICO", sizes=sizes)


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("AppIcon.icns")
    if out.suffix.lower() == ".ico":
        build_ico(out)
    else:
        build_icns(out)
