"""Turn logo.png into a multi-size Windows icon (16-256 px) for SpoolPulse.exe and the installer.

    python windows/make_icon.py [SOURCE] [DEST]
    (defaults: logo.png -> build/windows/SpoolPulse.ico)
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SOURCE = ROOT / "logo.png"
DEFAULT_DEST = ROOT / "build" / "windows" / "SpoolPulse.ico"
SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)


def make_icon(source: Path = DEFAULT_SOURCE, dest: Path = DEFAULT_DEST) -> Path:
    img = Image.open(source).convert("RGBA")
    side = max(img.size)
    if img.width != img.height:  # centre a non-square logo on a transparent square
        canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        canvas.paste(img, ((side - img.width) // 2, (side - img.height) // 2))
        img = canvas
    img = img.resize((256, 256), Image.LANCZOS)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    img.save(dest, format="ICO", sizes=[(s, s) for s in SIZES])
    return dest


if __name__ == "__main__":
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SOURCE
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_DEST
    print(f"Icon: {make_icon(src, out)}")
