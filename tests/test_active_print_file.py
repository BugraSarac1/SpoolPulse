"""Aktif baskı dosyası seçimi (FTPS) ve çok plakalı 3MF'de doğru plaka/görsel testleri."""
from __future__ import annotations

import io
import zipfile
from datetime import datetime

import pytest
from PIL import Image

from app.services.ftps_client import RemoteFile, ascii_key, normalize_name, select_active_3mf
from app.services.threemf_parser import parse_3mf, plate_index_from_gcode


# ------------------------------------------------------------------ plaka numarası


@pytest.mark.parametrize(
    "gcode_file,expected",
    [
        ("Metadata/plate_3.gcode", 3),
        ("/data/Metadata/plate_12.gcode", 12),
        ("metadata/PLATE_2.GCODE", 2),
        ("Kutu_plate_4.gcode.3mf", 4),
        ("Kutu.gcode.3mf", None),
        ("", None),
        (None, None),
        ("Metadata/plate_0.gcode", None),
    ],
)
def test_plate_index_from_gcode(gcode_file, expected):
    assert plate_index_from_gcode(gcode_file) == expected


# ------------------------------------------------------------------ çok plakalı 3MF

MULTI_PLATE_SLICE_INFO = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <plate>
    <metadata key="index" value="1"/>
    <metadata key="prediction" value="100"/>
    <metadata key="weight" value="11.00"/>
    <filament id="1" type="PLA" color="#FF0000" used_m="3.00" used_g="11.00" />
  </plate>
  <plate>
    <metadata key="index" value="2"/>
    <metadata key="prediction" value="200"/>
    <metadata key="weight" value="22.00"/>
    <filament id="1" type="PLA" color="#00FF00" used_m="6.00" used_g="22.00" />
  </plate>
  <plate>
    <metadata key="index" value="3"/>
    <metadata key="prediction" value="300"/>
    <metadata key="weight" value="33.50"/>
    <filament id="2" type="PETG" color="#0000FF" used_m="9.00" used_g="33.50" />
  </plate>
</config>
"""

COLORS = {1: (255, 0, 0), 2: (0, 255, 0), 3: (0, 0, 255)}


def _png(rgb) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), rgb).save(buf, format="PNG")
    return buf.getvalue()


def _zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _pixel(png: bytes):
    return Image.open(io.BytesIO(png)).convert("RGB").getpixel((0, 0))


def _multi_plate(with_gcode=(1, 2, 3), with_png=(1, 2, 3)) -> bytes:
    files = {"Metadata/slice_info.config": MULTI_PLATE_SLICE_INFO}
    for n in with_png:
        files[f"Metadata/plate_{n}.png"] = _png(COLORS[n])
    for n in with_gcode:
        files[f"Metadata/plate_{n}.gcode"] = "G28\n"
    return _zip(files)


def test_active_plate_thumbnail_and_weight_from_gcode_file():
    plate = plate_index_from_gcode("Metadata/plate_3.gcode")
    p = parse_3mf(_multi_plate(), plate_index=plate, source_name="/cache/Proje.gcode.3mf")
    assert p.plate_index == 3
    assert p.thumbnail_name == "Metadata/plate_3.png"
    assert _pixel(p.thumbnail_png) == COLORS[3]
    assert p.weight_g == pytest.approx(33.5)
    assert p.prediction_s == 300
    assert [(f.type, f.used_g) for f in p.filaments] == [("PETG", 33.5)]


def test_thumbnail_order_plate_png_then_small_then_any_plate_png():
    # plate_3.png yok, plate_3_small.png var -> small
    blob = _add(_multi_plate(with_png=(1, 2)), {"Metadata/plate_3_small.png": _png(COLORS[3])})
    p = parse_3mf(blob, plate_index=3)
    assert p.thumbnail_name == "Metadata/plate_3_small.png" and _pixel(p.thumbnail_png) == COLORS[3]
    # hiçbiri yok -> ZIP'teki mevcut plate_*.png
    p = parse_3mf(_multi_plate(with_png=(1,)), plate_index=3)
    assert p.thumbnail_name == "Metadata/plate_1.png"
    assert p.plate_index == 3 and p.weight_g == pytest.approx(33.5)  # gramaj yine plaka 3'ün


def _add(blob: bytes, extra: dict) -> bytes:
    src = zipfile.ZipFile(io.BytesIO(blob))
    files = {n: src.read(n) for n in src.namelist()}
    files.update(extra)
    return _zip(files)


def test_plate_from_subtask_name_and_weight_is_sum_of_used_g():
    from app.services.threemf_parser import active_plate_index

    plate = active_plate_index(None, "SOGUTMA FANI_plate_3")
    assert plate == 3
    assert active_plate_index("/data/Metadata/plate_2.gcode", "X_plate_3") == 2  # gcode_file önceliklidir
    info = MULTI_PLATE_SLICE_INFO.replace('value="33.50"/>', 'value="99.00"/>')  # metadata weight yanlış olsa da
    info = info.replace('used_g="33.50"', 'used_g="20.00"').replace(
        '<filament id="2" type="PETG"', '<filament id="3" type="PETG" color="#000000" used_m="1" used_g="3.40" />\n    <filament id="2" type="PETG"'
    )
    p = parse_3mf(_zip({"Metadata/slice_info.config": info}), plate_index=plate)
    assert p.weight_g == pytest.approx(23.4)


def test_plate_inferred_from_sliced_gcode_inside_archive():
    # MQTT plaka söylemezse: arşivde yalnızca plate_2.gcode varsa basılan plaka 2'dir.
    p = parse_3mf(_multi_plate(with_gcode=(2,)), plate_index=None)
    assert p.plate_index == 2
    assert _pixel(p.thumbnail_png) == COLORS[2]
    assert p.weight_g == pytest.approx(22.0)


def test_single_plate_file_with_mismatched_request_uses_its_plate():
    info = MULTI_PLATE_SLICE_INFO.split("<plate>")
    single = info[0] + "<plate>" + info[3]  # yalnızca plaka 3
    blob = _zip({"Metadata/slice_info.config": single, "Metadata/plate_3.png": _png(COLORS[3])})
    p = parse_3mf(blob, plate_index=1)
    assert p.plate_index == 3 and _pixel(p.thumbnail_png) == COLORS[3]


# ------------------------------------------------------------------ FTPS dosya eşleştirme


def _f(path, day):
    return RemoteFile(path=path, size=1, modified=datetime(2026, 12, day, 12, 0, 0))


def test_normalize_name_ignores_turkish_chars_spaces_and_ext():
    assert normalize_name("Kedi Şapkası v2.gcode.3mf") == "kedisapkasiv2"
    assert normalize_name("/cache/kedi_sapkasi-v2.3mf") == "kedisapkasiv2"
    assert normalize_name("Kedi%20%C5%9Eapkas%C4%B1%20v2.3mf") == "kedisapkasiv2"
    # Firmware ASCII dışı karakterleri silmiş olabilir
    assert ascii_key("Kedi Şapkası.3mf") == ascii_key("Kedi_apkas.3mf") == "kediapkas"


def test_select_exact_subtask_match_over_newer_unrelated_file():
    files = [
        _f("/cache/Eski Baskı.gcode.3mf", 1),
        _f("/cache/Telefon Standı.gcode.3mf", 5),
        _f("/cache/Başka Model.gcode.3mf", 9),  # en yeni ama alakasız
    ]
    chosen = select_active_3mf(files, subtask_name="Telefon Standı", gcode_file="Metadata/plate_3.gcode")
    assert chosen.path == "/cache/Telefon Standı.gcode.3mf"


def test_select_handles_turkish_and_space_differences():
    files = [_f("/cache/telefon_standi.gcode.3mf", 3), _f("/x.3mf", 8)]
    assert select_active_3mf(files, subtask_name="Telefon Standı").path == "/cache/telefon_standi.gcode.3mf"
    files = [_f("/Telefon_Stand_.gcode.3mf", 3), _f("/x.3mf", 8)]
    assert select_active_3mf(files, subtask_name="Telefon Standı").path == "/Telefon_Stand_.gcode.3mf"


def test_select_prefers_newest_among_same_name_and_not_substring():
    files = [
        _f("/Kutu.gcode.3mf", 1),
        _f("/cache/Kutu.gcode.3mf", 6),
        _f("/cache/Kutu Kapak.gcode.3mf", 9),  # 'Kutu' alt dizgesi ama farklı dosya
    ]
    assert select_active_3mf(files, subtask_name="Kutu").path == "/cache/Kutu.gcode.3mf"


def test_select_by_gcode_file_path_for_sd_card_prints():
    files = [_f("/cache/Model.gcode.3mf", 2), _f("/Model.gcode.3mf", 1), _f("/z.3mf", 9)]
    chosen = select_active_3mf(files, subtask_name="Model", gcode_file="/sdcard/Model.gcode.3mf")
    assert chosen.path == "/Model.gcode.3mf"


def test_no_name_match_never_attaches_unrelated_file():
    files = [_f("/a.3mf", 3), _f("/cache/b.gcode.3mf", 7), _f("/model/c.3mf", 5), RemoteFile("/d.3mf")]
    assert select_active_3mf(files, subtask_name="Bilinmeyen") is None
    assert select_active_3mf(files) is None
    assert select_active_3mf([]) is None


def test_plate_suffix_stripped_tier_finds_full_project_file():
    files = [_f("/SOĞUTMA FANI.gcode.3mf", 2), _f("/Bed_cleaner.gcode.3mf", 9)]
    chosen = select_active_3mf(files, "SOGUTMA FANI_plate_3", "/data/Metadata/plate_3.gcode")
    assert chosen.path == "/SOĞUTMA FANI.gcode.3mf"


class _FakeFTP:
    """`mlsd` destekleyen sahte FTP; BambuFTPS.list_3mf + find_active_3mf uçtan uca."""

    def __init__(self, tree):
        self.tree = tree

    def mlsd(self, directory, facts=None):
        if directory not in self.tree:
            raise OSError("yok")
        for name, modify in self.tree[directory]:
            yield name, {"type": "file", "size": "10", "modify": modify}


def test_find_active_3mf_end_to_end_with_mlsd():
    from app.services.ftps_client import BambuFTPS

    client = BambuFTPS("127.0.0.1", "x")
    client.ftp = _FakeFTP(
        {
            "/": [("Eski.3mf", "20261201120000"), ("notlar.txt", "20261213120000")],
            "/cache": [("Şövalye Kalkanı.gcode.3mf", "20261210120000"), ("Yeni.gcode.3mf", "20261212120000")],
        }
    )
    assert client.find_active_3mf("Sovalye Kalkani", "Metadata/plate_2.gcode") == "/cache/Şövalye Kalkanı.gcode.3mf"
    assert client.find_active_3mf("Yok Böyle", "") is None


# ------------------------------------------------------------------ gerçek yazıcı senaryosu


def test_real_printer_case_file_not_on_sd_card_returns_none():
    """Gerçek yazıcıda görüldü: dosya SD'de yok, en yenisi 3 hafta önceki alakasız Bed_cleaner."""
    from app.services.ftps_client import BambuFTPS

    client = BambuFTPS("127.0.0.1", "x")
    client.ftp = _FakeFTP({
        "/": [("Bed_cleaner.gcode.3mf", "20261125132618"), ("pink_panther(2)_plate_3.gcode.3mf", "20261124174112")],
    })
    assert client.find_active_3mf("SOGUTMA FANI_plate_3", "/data/Metadata/plate_3.gcode") is None


def test_name_match_works_for_old_file_reprint():
    files = [RemoteFile("/Kutu.gcode.3mf", 1, datetime(2026, 8, 1, 10, 0, 0))]
    assert select_active_3mf(files, "Kutu").path == "/Kutu.gcode.3mf"


# ------------------------------------------------------------------ '_plate_N' eki ve farklı klasörler


PLATE_3 = "/data/Metadata/plate_3.gcode"


@pytest.mark.parametrize("path", [
    "/SOGUTMA FANI.gcode.3mf",
    "/cache/SOGUTMA FANI.3mf",
    "/baska/klasor/SOĞUTMA_FANI.gcode.3mf",
    "/SOGUTMA FANI_plate_3.gcode.3mf",
])
@pytest.mark.parametrize("subtask", ["SOGUTMA FANI_plate_3", "SOGUTMA FANI", "SOGUTMA FANI.gcode.3mf"])
def test_plate_suffix_may_be_missing_on_either_side(path, subtask):
    files = [_f(path, 2), _f("/Bed_cleaner.gcode.3mf", 9)]
    assert select_active_3mf(files, subtask, PLATE_3).path == path


def test_other_plates_file_is_never_selected():
    files = [_f("/SOGUTMA FANI_plate_1.gcode.3mf", 9), _f("/SOGUTMA FANI_plate_13.gcode.3mf", 9)]
    assert select_active_3mf(files, "SOGUTMA FANI_plate_3", PLATE_3) is None
    assert select_active_3mf(files, "SOGUTMA FANI", PLATE_3) is None


class _FakeListFTP:
    """Gerçek yazıcı gibi: MLSD yok, klasörler yalnızca LIST ile görünür."""

    def __init__(self, tree):
        self.tree = tree  # klasör -> (alt klasörler, dosyalar)
        self.listed = []

    def mlsd(self, directory, facts=None):
        raise OSError("500 Unknown command")

    def retrlines(self, cmd, callback):
        directory = cmd.split(" ", 1)[1]
        self.listed.append(directory)
        dirs, files = self.tree[directory]
        for d in dirs:
            callback(f"drwxr-xr-x    2 103      107          4096 Dec 14 07:55 {d}")
        for f in files:
            callback(f"-rw-r--r--    1 103      107          1234 Dec 14 07:55 {f}")

    def nlst(self, directory):
        if directory not in self.tree:
            raise OSError("550")
        return list(self.tree[directory][1])

    def sendcmd(self, cmd):
        return "213 20261214062000"

    def voidcmd(self, cmd):
        return "200"

    def size(self, path):
        return 1234


def test_unknown_folders_are_discovered_via_list_and_media_folders_skipped():
    from app.services.ftps_client import BambuFTPS

    client = BambuFTPS("127.0.0.1", "x")
    client.ftp = _FakeListFTP({
        "/": (["ipcam", "timelapse", "System Volume Information", "Benim Baskilar"], ["Bed_cleaner.gcode.3mf"]),
        "/Benim Baskilar": (["fan"], []),
        "/Benim Baskilar/fan": ([], ["SOGUTMA FANI.gcode.3mf"]),
    })
    found = client.find_active_3mf("SOGUTMA FANI_plate_3", PLATE_3)
    assert found == "/Benim Baskilar/fan/SOGUTMA FANI.gcode.3mf"
    assert client.ftp.listed == ["/", "/Benim Baskilar", "/Benim Baskilar/fan"]
