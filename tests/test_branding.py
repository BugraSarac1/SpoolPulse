"""SpoolPulse branding, model → printer icon mapping and full translation coverage."""
from __future__ import annotations

import json
import plistlib
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from PIL import Image

from app.services import printer_models as pm

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"
TAGLINE = "Unofficial open-source filament & print tracker for Bambu Lab printers"
README_DISCLAIMER = "Unofficial community project. Not affiliated with, endorsed by, or sponsored by Bambu Lab."


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ------------------------------------------------------------------ model → icon


@pytest.mark.parametrize("key", ["A1", "A1MINI"])
def test_a_series_is_open_frame(key):
    assert pm.MODELS[key].form_factor == pm.FORM_OPEN
    assert pm.MODELS[key].as_dict()["form_factor"] == "open"


@pytest.mark.parametrize("key", ["X1", "X1C", "X1E", "X2D", "P1P", "P1S", "P2S", "H2D", "H2DPRO", "H2C", "H2S"])
def test_x_p_h_series_are_enclosed(key):
    assert pm.MODELS[key].form_factor == pm.FORM_ENCLOSED


@pytest.mark.parametrize("name, form", [("Bambu Lab A2", "open"), ("A2 mini", "open"), ("Bambu Lab Z9", "enclosed"),
                                        ("Bambu Lab H3X", "enclosed")])
def test_unknown_models_get_an_icon_too(name, form):
    assert pm.from_name(name).form_factor == form


def test_detection_without_model_defaults_to_enclosed():
    assert pm.detect().as_dict()["form_factor"] == "enclosed"


def test_snapshot_exposes_form_factor(ctx):
    from app.services import settings_service

    m = ctx.manager
    m.mode = "real"
    with ctx.session() as s:
        settings_service.set_value(s, "printer_model", "A1MINI")
    m.refresh_model()
    assert m.snapshot()["model"]["form_factor"] == "open"
    with ctx.session() as s:
        settings_service.set_value(s, "printer_model", "X2D")
    m.refresh_model()
    assert m.snapshot()["model"]["form_factor"] == "enclosed"


def test_web_ui_uses_model_printer_icons_not_paper_printers():
    js, html = read("app/static/app.js"), read("app/static/index.html")
    assert 'data-printer-icon="open"' in js and 'data-printer-icon="enclosed"' in js
    assert html.count("printerIcon(") >= 2
    for text in (js, html):
        assert "🖨" not in text
        assert 'data-lucide="printer"' not in text


def test_macos_menu_bar_draws_template_printer_glyphs():
    swift = read("macos/SpoolPulse/main.swift")
    assert "enum PrinterGlyph" in swift and "case open" in swift and "case enclosed" in swift
    assert "NSBezierPath" in swift and "isTemplate = true" in swift
    assert "🖨" not in swift and 'systemSymbolName: "printer"' not in swift
    assert '"Bağlantı: Bambu Cloud"' in swift and '"Bağlantı: Yerel Ağ"' in swift
    assert 'form_factor' in swift


# ------------------------------------------------------------------ brand assets


def test_index_uses_spoolpulse_brand_and_icons():
    html = read("app/static/index.html")
    assert "<title>SpoolPulse</title>" in html
    assert "data:image/svg+xml" not in html  # old inline favicon removed
    assert 'data-lucide="disc-3" class="w-5 h-5 text-white"' not in html  # old header logo removed
    for href in ("/static/brand/favicon-32.png", "/static/brand/favicon-64.png", "/static/brand/apple-touch-icon.png",
                 "/static/brand/logo.png"):
        assert href in html
        assert (ROOT / "app" / href.lstrip("/")).is_file(), href
    assert 'rel="apple-touch-icon"' in html
    assert TAGLINE.replace("&", "&amp;") in html
    assert "Bambu Tracker" not in html and "Filament Takip<" not in html


def test_master_logo_has_transparent_corners():
    img = Image.open(ROOT / "logo.png")
    assert img.mode == "RGBA" and img.size == (2048, 2048)
    w, h = img.size
    for x, y in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1), (60, 60)):
        assert img.getpixel((x, y))[3] == 0, (x, y)
    assert img.getpixel((w // 2, h // 2))[3] == 255
    assert img.getpixel((w // 2, 8))[3] == 255  # the shape still reaches the edges


def test_macos_icon_follows_apple_grid():
    img = Image.open(ROOT / "macos" / "AppIcon-1024.png")
    assert img.mode == "RGBA" and img.size == (1024, 1024)
    assert img.getpixel((60, 512))[3] == 0          # inside the 100 px margin
    assert img.getpixel((512, 512))[3] == 255        # body
    assert img.getpixel((110, 512))[3] == 255        # body starts at ~100 px
    assert img.getpixel((105, 105))[3] < 40          # rounded corner


def test_web_icons_sizes():
    assert Image.open(STATIC / "brand" / "favicon-32.png").size == (32, 32)
    touch = Image.open(STATIC / "brand" / "apple-touch-icon.png")
    assert touch.size == (180, 180) and touch.mode == "RGB"  # opaque: iOS rounds it itself


def test_favicon_routes(client):
    for url in ("/favicon.ico", "/apple-touch-icon.png"):
        r = client.get(url)
        assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_docs_and_app_are_renamed():
    readme, tr = read("README.md"), read("docs/README.tr.md")
    for text in (readme, tr):
        assert "SpoolPulse" in text and README_DISCLAIMER in text and "Bambu Tracker" not in text
    info = plistlib.loads((ROOT / "macos/SpoolPulse/Info.plist").read_bytes())
    assert info["CFBundleName"] == info["CFBundleDisplayName"] == "SpoolPulse"
    assert info["CFBundleExecutable"] == "SpoolPulse" and info["CFBundleIconFile"] == "AppIcon"
    build = read("macos/build-app.sh")
    assert 'DEST="/Applications/$NAME.app"' in build and 'NAME="SpoolPulse"' in build
    assert "sips" in build and "iconutil -c icns" in build and "Bambu Tracker.app" in build  # legacy cleanup
    assert not (ROOT / "macos" / "BambuTracker").exists()


def test_service_label_and_database_name_are_unchanged():
    """Renaming must not orphan the running LaunchAgent or the user's database."""
    from app.config import AppConfig

    assert "com.bambu-tracker.server" in read("macos/com.bambu-tracker.server.plist.in")
    assert 'kAgentLabel = "com.bambu-tracker.server"' in read("macos/SpoolPulse/main.swift")
    assert AppConfig.__dataclass_fields__["db_filename"].default == "bambu_tracker.db"


# ------------------------------------------------------------------ translation coverage

ALLOW = {"TR", "EN", "AMS", "SpoolPulse", "Access Code", "LAN Only Mode", "Sim", "Slot", "JSON", "SQLite", "SN", "W",
         "PLA", "English", "Türkçe", "#RRGGBB"}


def _en():
    data = json.loads(read("app/static/i18n/en.json"))
    strings = {" ".join(k.split()) for k in data["strings"]}
    patterns = [re.compile(p) for p, _ in data["patterns"]]
    return lambda t: t in strings or any(p.fullmatch(t) for p in patterns)


def test_every_visible_ui_text_has_an_english_entry():
    """Static text, tooltips/placeholders and string literals in x-text / :title expressions."""
    known = _en()
    letters = re.compile("[A-Za-zÇĞİÖŞÜçğıöşüâ]{2,}")

    class Collector(HTMLParser):
        def __init__(self):
            super().__init__()
            self.skip = 0
            self.texts = []

        def handle_starttag(self, tag, attrs):
            if tag in ("script", "style"):
                self.skip += 1
            for key, value in attrs:
                if not value:
                    continue
                if key in ("placeholder", "title", "alt", "aria-label") and letters.search(value):
                    self.texts.append(" ".join(value.split()))
                if key in ("x-text", ":title", ":placeholder"):
                    for lit in re.findall(r"'([^'\n]*)'", value):
                        if re.search("[A-Za-zÇĞİÖŞÜçğıöşü]{3,}", lit) and not re.fullmatch(r"[a-z0-9\-\[\]:/.!% ]+", lit):
                            self.texts.append(" ".join(lit.split()))

        def handle_endtag(self, tag):
            if tag in ("script", "style"):
                self.skip -= 1

        def handle_data(self, data):
            text = " ".join(data.split())
            if not self.skip and letters.search(text):
                self.texts.append(text)

    c = Collector()
    c.feed(read("app/static/index.html"))
    missing = sorted({t for t in c.texts if t not in ALLOW and not known(t)})
    assert missing == []


def test_app_js_messages_have_english_entries():
    """toast(...) / confirm(...) / label literals in app.js."""
    known = _en()
    js = read("app/static/app.js")
    literals = re.findall(r'(?:toast|confirm)\(\s*"([^"]+)"', js)
    literals += re.findall(r'label: "([^"]+)"', js)
    literals += re.findall(r'\{ month: "([^"]+)", "30d": "([^"]+)", all: "([^"]+)" \}', js)[0]
    missing = sorted({t for t in literals if not re.fullmatch(r"[a-z_]+", t) and not known(t)})
    assert missing == []


@pytest.mark.parametrize(
    "turkish, english",
    [("3 baskı 'Figürler' projesine eklendi.", "3 prints added to project 'Figürler'."),
     ("(%40)", "(40%)"),
     ("(₺2,50/sa)", "(₺2,50/h)")],
)
def test_project_patterns(turkish, english):
    data = json.loads(read("app/static/i18n/en.json"))
    for pattern, replacement in data["patterns"]:
        m = re.fullmatch(pattern, turkish)
        if m:
            assert re.sub(r"\$(\d)", lambda g: m.group(int(g.group(1))), replacement) == english
            return
    pytest.fail(turkish)
