"""Gerçek Bambu formatında örnek `.gcode.3mf` üretir (simülasyon ve testler için)."""
from __future__ import annotations

import io
import math
import zipfile
from dataclasses import dataclass
from typing import List, Optional, Sequence
from xml.sax.saxutils import quoteattr

from PIL import Image, ImageDraw


@dataclass
class FilamentSpec:
    type: str
    color: str  # #RRGGBB
    used_g: float
    used_m: float = 0.0
    filament_id: Optional[int] = None  # projedeki filament numarası; yoksa sırası (1, 2, …)
    tray_info_idx: str = "GFL99"


def _hex_to_rgb(color: str):
    c = color.lstrip("#")[:6]
    return tuple(int(c[i : i + 2], 16) for i in (0, 2, 4))


def _shade(rgb, factor: float):
    return tuple(max(0, min(255, int(v * factor))) for v in rgb)


def render_plate_png(colors: Sequence[str], size: int = 256) -> bytes:
    """Koyu baskı tablası üzerinde izometrik bir model çizer (Bambu önizleme benzeri)."""
    img = Image.new("RGBA", (size, size), (46, 50, 56, 255))
    d = ImageDraw.Draw(img)
    # tabla ızgarası
    for i in range(0, size, 16):
        d.line([(i, 0), (i, size)], fill=(58, 62, 69, 255))
        d.line([(0, i), (size, i)], fill=(58, 62, 69, 255))
    cols = list(colors) or ["#00AE42"]
    n = len(cols)
    cx, cy = size / 2, size / 2 + 10
    w = size * (0.36 if n == 1 else min(0.24, 0.8 / (n * 1.15)))
    for idx, col in enumerate(cols):
        rgb = _hex_to_rgb(col)
        # koyu filamentlerde kenarlar açık, açık renklerde koyu çizgi
        edge = (150, 156, 165, 255) if sum(rgb) < 200 else (0, 0, 0, 110)
        if sum(rgb) < 120:
            rgb = tuple(max(v, 34) for v in rgb)
        ox = cx + (idx - (n - 1) / 2) * w * 1.15
        h = size * 0.30 * (1 - 0.15 * idx)
        top = [(ox, cy - h - w / 2), (ox + w / 2 * math.sqrt(3) / 1.2, cy - h), (ox, cy - h + w / 2), (ox - w / 2 * math.sqrt(3) / 1.2, cy - h)]
        left = [top[3], top[2], (top[2][0], top[2][1] + h), (top[3][0], top[3][1] + h)]
        right = [top[2], top[1], (top[1][0], top[1][1] + h), (top[2][0], top[2][1] + h)]
        d.polygon(left, fill=_shade(rgb, 0.75) + (255,), outline=edge)
        d.polygon(right, fill=_shade(rgb, 0.55) + (255,), outline=edge)
        d.polygon(top, fill=_shade(rgb, 1.0) + (255,), outline=edge)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_slice_info(plate_index: int, prediction_s: int, filaments: List[FilamentSpec], object_name: str) -> str:
    weight = round(sum(f.used_g for f in filaments), 2)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<config>",
        "  <header>",
        '    <header_item key="X-BBL-Client-Type" value="slicer"/>',
        '    <header_item key="X-BBL-Client-Version" value="02.00.00.95"/>',
        "  </header>",
        "  <plate>",
        f'    <metadata key="index" value="{plate_index}"/>',
        '    <metadata key="printer_model_id" value="C12"/>',
        '    <metadata key="nozzle_diameters" value="0.4"/>',
        f'    <metadata key="prediction" value="{int(prediction_s)}"/>',
        f'    <metadata key="weight" value="{weight:.2f}"/>',
        '    <metadata key="outside" value="false"/>',
        '    <metadata key="support_used" value="false"/>',
        f"    <object identify_id=\"101\" name={quoteattr(object_name + '.stl')} skipped=\"false\"/>",
    ]
    for i, f in enumerate(filaments, start=1):
        used_m = f.used_m or round(f.used_g / 2.98, 2)  # ~1.75mm PLA: 2.98 g/m
        lines.append(
            f'    <filament id="{f.filament_id or i}" tray_info_idx={quoteattr(f.tray_info_idx)} type={quoteattr(f.type)} '
            f'color="{f.color.upper()}" used_m="{used_m:.2f}" used_g="{f.used_g:.2f}"/>'
        )
    lines += ["  </plate>", "</config>", ""]
    return "\n".join(lines)


def build_3mf(
    name: str,
    filaments: List[FilamentSpec],
    prediction_s: int = 3600,
    plate_index: int = 1,
    with_thumbnail: bool = True,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
            '<Default Extension="png" ContentType="image/png"/>'
            '<Default Extension="gcode" ContentType="text/x.gcode"/></Types>',
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel-1" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>',
        )
        zf.writestr(
            "3D/3dmodel.model",
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
            f"<metadata name=\"Title\">{name}</metadata>"
            '<metadata name="Application">BambuStudio-02.00.00.95</metadata>'
            "<resources/><build/></model>",
        )
        zf.writestr("Metadata/slice_info.config", build_slice_info(plate_index, prediction_s, filaments, name))
        zf.writestr(f"Metadata/plate_{plate_index}.gcode", "; HEADER_BLOCK_START\n; generated by simulator\nG28\n")
        if with_thumbnail:
            zf.writestr(f"Metadata/plate_{plate_index}.png", render_plate_png([f.color for f in filaments]))
    return buf.getvalue()
