"""`.3mf` ayrıştırma ve thumbnail testleri."""
from __future__ import annotations

import io
import zipfile

import pytest
from PIL import Image

from app.services.threemf_builder import FilamentSpec, build_3mf
from app.services.threemf_parser import ThreeMFError, normalize_hex, parse_3mf, save_thumbnail

REAL_SLICE_INFO = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <header>
    <header_item key="X-BBL-Client-Type" value="slicer"/>
    <header_item key="X-BBL-Client-Version" value="01.09.00.70"/>
  </header>
  <plate>
    <metadata key="index" value="1"/>
    <metadata key="prediction" value="1111"/>
    <metadata key="weight" value="5.00"/>
    <filament id="1" tray_info_idx="GFL99" type="PLA" color="#FFFFFF" used_m="1.00" used_g="5.00" />
  </plate>
  <plate>
    <metadata key="index" value="2"/>
    <metadata key="printer_model_id" value="C12"/>
    <metadata key="prediction" value="5025"/>
    <metadata key="weight" value="39.57"/>
    <object identify_id="123" name="Benchy.stl" skipped="false" />
    <filament id="1" tray_info_idx="GFL99" type="PLA" color="#00ae42ff" used_m="12.95" used_g="38.62" />
    <filament id="3" tray_info_idx="GFG99" type="PETG" color="#000000" used_m="0.32" used_g="0.95" />
  </plate>
</config>
"""


def _png(color=(255, 0, 0)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="PNG")
    return buf.getvalue()


def _zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_parse_generated_3mf_filaments_and_thumbnail():
    blob = build_3mf(
        "Telefon Standı",
        [
            FilamentSpec(type="PLA", color="#ff6a13", used_g=42.5, used_m=14.2),
            FilamentSpec(type="PETG", color="#000000", used_g=7.25, used_m=2.3),
        ],
        prediction_s=4321,
    )
    p = parse_3mf(blob)
    assert p.name == "Telefon Standı"
    assert p.plate_index == 1
    assert p.prediction_s == 4321
    assert p.weight_g == pytest.approx(49.75)
    assert len(p.filaments) == 2
    f1, f2 = p.filaments
    assert (f1.id, f1.type, f1.color, f1.used_g, f1.used_m) == (1, "PLA", "#FF6A13", 42.5, 14.2)
    assert (f2.id, f2.type, f2.color, f2.used_g) == (2, "PETG", "#000000", 7.25)
    assert p.total_g == pytest.approx(49.75)
    assert p.thumbnail_name == "Metadata/plate_1.png"
    img = Image.open(io.BytesIO(p.thumbnail_png))
    assert img.format == "PNG"


def test_parse_real_format_multi_plate_and_selection():
    blob = _zip({"Metadata/slice_info.config": REAL_SLICE_INFO, "Metadata/plate_2.png": _png()})
    # plaka verilmezse filamentli ilk plaka (1)
    p1 = parse_3mf(blob, source_name="Benchy.gcode.3mf")
    assert p1.plate_index == 1
    # plaka 2 seçimi
    p2 = parse_3mf(blob, plate_index=2, source_name="/cache/Benchy.gcode.3mf")
    assert p2.plate_index == 2
    assert p2.prediction_s == 5025
    assert p2.printer_model == "C12"
    assert [f.id for f in p2.filaments] == [1, 3]
    assert p2.filaments[0].color == "#00AE42"  # RGBA -> RGB
    assert p2.filaments[0].used_g == pytest.approx(38.62)
    assert p2.filaments[1].type == "PETG"
    assert p2.thumbnail_name == "Metadata/plate_2.png"
    assert p2.name == "Benchy"  # dosya adından (.gcode.3mf atılarak)


def test_save_thumbnail_writes_png(tmp_path):
    blob = build_3mf("X", [FilamentSpec(type="PLA", color="#1E5AC8", used_g=1)])
    parsed = parse_3mf(blob)
    name = save_thumbnail(parsed.thumbnail_png, tmp_path / "thumbs")
    assert name.endswith(".png")
    saved = tmp_path / "thumbs" / name
    assert saved.exists()
    assert Image.open(saved).size[0] <= 512
    assert save_thumbnail(None, tmp_path) == ""
    assert save_thumbnail(b"not an image", tmp_path) == ""


def test_parse_from_path(tmp_path):
    path = tmp_path / "Kutu.gcode.3mf"
    path.write_bytes(build_3mf("Kutu", [FilamentSpec(type="PLA", color="#FFFFFF", used_g=3)], with_thumbnail=False))
    p = parse_3mf(path)
    assert p.source_name == "Kutu.gcode.3mf"
    assert p.thumbnail_png is None
    assert p.filaments[0].used_g == 3


def test_invalid_files_raise():
    with pytest.raises(ThreeMFError):
        parse_3mf(b"bu bir zip degil")
    with pytest.raises(ThreeMFError):
        parse_3mf(_zip({"3D/3dmodel.model": "<model/>"}))  # dilimlenmemiş proje
    with pytest.raises(ThreeMFError):
        parse_3mf(_zip({"Metadata/slice_info.config": "<config><broken"}))


@pytest.mark.parametrize(
    "raw,expected",
    [("#ff00aa", "#FF00AA"), ("FF00AAFF", "#FF00AA"), ("fff", "#FFFFFF"), ("", "#FFFFFF"), ("zzzzzz", "#FFFFFF")],
)
def test_normalize_hex(raw, expected):
    assert normalize_hex(raw) == expected
