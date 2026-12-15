"""Generate SpoolPulse brand assets from a logo image.

    python scripts/make_brand_assets.py [SOURCE]      (default SOURCE: ./logo.png)

The source is a square app icon whose rounded-square ("squircle") body touches the
image edges; anything outside the shape (e.g. white JPEG corners) becomes transparent.

Outputs
  logo.png                          2048 px master, transparent corners
  app/static/brand/logo.png         256 px, transparent corners (UI header)
  app/static/brand/favicon-32.png   32 px favicon
  app/static/brand/favicon-64.png   64 px favicon (high-dpi)
  app/static/brand/apple-touch-icon.png  180 px, opaque (iOS rounds it itself)
  macos/AppIcon-1024.png            1024 px macOS icon: 824 px body + 100 px margins + soft shadow
                                    (Apple's icon grid). build-app.sh turns it into .icns with sips + iconutil.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
MASTER = 2048
CORNER_RATIO = 478 / 2048  # measured from the original artwork (rounded square, ~23.3 %)
SUPERSAMPLE = 4
BAND = 14  # px: width of the outer edge band that is un-mixed from the white background
BODY_DARKEST = 21  # darkest channel of the blue body near the edge (measured: 11-21)

# Apple macOS icon grid (1024 canvas)
MAC_CANVAS, MAC_BODY = 1024, 824
SHADOW_OFFSET, SHADOW_BLUR, SHADOW_ALPHA = 10, 12, 0.32


def shape_mask(size: int, inset: float = 0.0) -> Image.Image:
    """Anti-aliased rounded-square mask (L mode)."""
    big = size * SUPERSAMPLE
    pad = inset * SUPERSAMPLE
    m = Image.new("L", (big, big), 0)
    ImageDraw.Draw(m).rounded_rectangle(
        (pad, pad, big - 1 - pad, big - 1 - pad), radius=(size - 2 * inset) * CORNER_RATIO * SUPERSAMPLE, fill=255)
    return m.resize((size, size), Image.LANCZOS)


def master_from(source: Path) -> Image.Image:
    img = Image.open(source)
    if img.mode == "RGBA" and img.getextrema()[3][0] < 255:
        rgba = img.convert("RGBA")  # already transparent: keep its alpha, just normalise the size
        return rgba.resize((MASTER, MASTER), Image.LANCZOS) if rgba.size != (MASTER, MASTER) else rgba
    rgb = img.convert("RGB")
    w, h = rgb.size
    side = min(w, h)
    rgb = rgb.crop(((w - side) // 2, (h - side) // 2, (w - side) // 2 + side, (h - side) // 2 + side))
    rgb = rgb.resize((MASTER, MASTER), Image.LANCZOS)
    out = rgb.convert("RGBA")
    outer = shape_mask(MASTER, inset=0)
    inner = shape_mask(MASTER, inset=BAND)
    alpha = outer.copy()
    # Edge band: the artwork was anti-aliased against white. Un-mix each pixel from white
    # (p = a*c + (1-a)*255) using the darkest channel, so no white hairline is left.
    px, a_px, in_px = out.load(), alpha.load(), inner.load()
    for y in range(MASTER):
        for x in range(MASTER):
            if in_px[x, y] == 255:
                continue
            r, g, b, _ = px[x, y]
            lo = min(r, g, b)
            a = max(0.0, min(1.0, (255 - lo) / (255 - BODY_DARKEST)))
            a = min(a, a_px[x, y] / 255)
            a_px[x, y] = int(round(a * 255))
            if a > 0:
                px[x, y] = tuple(max(0, min(255, int(round((v - (1 - a) * 255) / a)))) for v in (r, g, b)) + (255,)
    out.putalpha(alpha)
    return out


def resized(master: Image.Image, size: int) -> Image.Image:
    return master.resize((size, size), Image.LANCZOS)


def opaque_touch_icon(master: Image.Image, size: int = 180) -> Image.Image:
    """iOS masks the icon itself: fill the corners with the artwork's own edge colours."""
    top = master.getpixel((MASTER // 2, 24))[:3]
    bottom = master.getpixel((MASTER // 2, MASTER - 24))[:3]
    bg = Image.new("RGB", (1, 2))
    bg.putpixel((0, 0), top)
    bg.putpixel((0, 1), bottom)
    bg = bg.resize((MASTER, MASTER), Image.BILINEAR).convert("RGBA")
    bg.alpha_composite(master)
    return bg.convert("RGB").resize((size, size), Image.LANCZOS)


def mac_icon(master: Image.Image) -> Image.Image:
    body = resized(master, MAC_BODY)
    margin = (MAC_CANVAS - MAC_BODY) // 2
    canvas = Image.new("RGBA", (MAC_CANVAS, MAC_CANVAS), (0, 0, 0, 0))
    shadow_alpha = Image.new("L", (MAC_CANVAS, MAC_CANVAS), 0)
    shadow_alpha.paste(body.getchannel("A"), (margin, margin + SHADOW_OFFSET))
    shadow_alpha = shadow_alpha.filter(ImageFilter.GaussianBlur(SHADOW_BLUR))
    shadow_alpha = shadow_alpha.point(lambda v: int(v * SHADOW_ALPHA))
    shadow = Image.new("RGBA", (MAC_CANVAS, MAC_CANVAS), (0, 0, 0, 255))
    shadow.putalpha(shadow_alpha)
    canvas.alpha_composite(shadow)
    canvas.alpha_composite(body, (margin, margin))
    return canvas


def main(argv) -> int:
    source = Path(argv[1]).expanduser() if len(argv) > 1 else ROOT / "logo.png"
    if not source.is_file():
        print(f"source not found: {source}", file=sys.stderr)
        return 1
    master = master_from(source)
    brand = ROOT / "app" / "static" / "brand"
    brand.mkdir(parents=True, exist_ok=True)
    outputs = {
        ROOT / "logo.png": master,
        brand / "logo.png": resized(master, 256),
        brand / "favicon-32.png": resized(master, 32),
        brand / "favicon-64.png": resized(master, 64),
        brand / "apple-touch-icon.png": opaque_touch_icon(master),
        ROOT / "macos" / "AppIcon-1024.png": mac_icon(master),
    }
    for path, image in outputs.items():
        image.save(path, optimize=True)
        print(f"✓ {path.relative_to(ROOT)}  {image.size[0]}×{image.size[1]}")
    # sanity: corners transparent, centre opaque
    assert master.getpixel((2, 2))[3] == 0 and master.getpixel((MASTER // 2, MASTER // 2))[3] == 255
    assert not ImageChops.difference(master.getchannel("A"), master.getchannel("A")).getbbox()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
