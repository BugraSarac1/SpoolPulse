"""Cross-platform launcher, time zone, FTPS and open-source packaging checks."""
from __future__ import annotations

import ftplib
import json
import re
import socket
import sys
from datetime import timezone
from pathlib import Path

import pytest

import run
from app import timeutil
from app.services import ftps_client
from app.services.ftps_client import BambuFTPS, ImplicitFTP_TLS

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {"data", ".venv", "venv", "logs", "build", "dist", "__pycache__", ".pytest_cache", ".git", "node_modules"}
TEXT_SUFFIXES = {".py", ".js", ".html", ".css", ".json", ".md", ".sh", ".bat", ".yml", ".yaml", ".toml", ".txt",
                 ".in", ".swift", ".example", ".cfg", ".ini", ""}


def project_files():
    for p in ROOT.rglob("*"):
        rel = p.relative_to(ROOT)
        if any(part in SKIP_DIRS or part.endswith(".app") for part in rel.parts) or not p.is_file():
            continue
        if p.suffix in TEXT_SUFFIXES or p.name in ("Dockerfile", ".gitignore", ".dockerignore", ".gitattributes"):
            yield p


# ------------------------------------------------------------------ run.py launcher


def test_settings_from_env_defaults_and_overrides():
    assert run.settings_from_env({}) == {"host": "127.0.0.1", "port": 8000, "no_browser": False}
    assert run.settings_from_env({"HOST": "0.0.0.0", "PORT": "8123", "NO_BROWSER": "1"}) == {
        "host": "0.0.0.0", "port": 8123, "no_browser": True}
    assert run.settings_from_env({"PORT": "abc"})["port"] == 8000
    assert run.settings_from_env({"NO_BROWSER": "yes"})["no_browser"] is True


@pytest.mark.parametrize(
    "host, url",
    [("0.0.0.0", "http://127.0.0.1:8000"), ("", "http://127.0.0.1:8000"), ("::", "http://127.0.0.1:8000"),
     ("192.168.1.10", "http://192.168.1.10:8000"), ("::1", "http://[::1]:8000")],
)
def test_browser_url(host, url):
    assert run.browser_url(host, 8000) == url


def test_port_in_use_detects_listener():
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(16)
        port = srv.getsockname()[1]
        assert run.port_in_use("127.0.0.1", port) is True
        assert run.port_in_use("0.0.0.0", port) is True
    assert run.port_in_use("127.0.0.1", port) is False


def test_python_version_supported():
    assert sys.version_info >= run.MIN_PYTHON


# ------------------------------------------------------------------ time zone


def test_detect_local_tz_prefers_env(monkeypatch):
    monkeypatch.setattr(timeutil, "_system_zone_name", lambda: "")
    zone, name = timeutil.detect_local_tz({"BAMBU_TIMEZONE": "America/New_York", "TZ": "Europe/Berlin"})
    assert name == "America/New_York" and getattr(zone, "key", name) == "America/New_York"
    assert timeutil.detect_local_tz({"TZ": ":Europe/Berlin"})[1] == "Europe/Berlin"


def test_detect_local_tz_falls_back_to_system_offset(monkeypatch):
    monkeypatch.setattr(timeutil, "_system_zone_name", lambda: "")
    zone, name = timeutil.detect_local_tz({"BAMBU_TIMEZONE": "Not/AZone"})
    assert name == "" and zone is not None


def test_detect_local_tz_uses_system_name(monkeypatch):
    monkeypatch.setattr(timeutil, "_system_zone_name", lambda: "Asia/Tokyo")
    assert timeutil.detect_local_tz({})[1] == "Asia/Tokyo"


def test_utc_round_trip_is_platform_independent():
    dt = timeutil.parse_iso("2026-12-14T08:10:17Z")
    assert dt.tzinfo is not None and dt.utcoffset() == timezone.utc.utcoffset(None)
    assert timeutil.iso_utc(dt) == "2026-12-14T08:10:17Z"


# ------------------------------------------------------------------ FTPS (Windows-friendly fallbacks)


class _FakeContext:
    def __init__(self):
        self.calls = []

    def wrap_socket(self, sock, **kw):
        self.calls.append(kw)
        return sock


def _ftp_with_control_socket(control):
    ftp = ImplicitFTP_TLS()
    ftp.context = _FakeContext()
    ftp._prot_p = True
    ftp.host = "printer.local"
    ftp._sock = control  # bypass the implicit-TLS setter
    return ftp


def test_data_channel_reuses_tls_session(monkeypatch):
    monkeypatch.setattr(ftplib.FTP, "ntransfercmd", lambda self, cmd, rest=None: ("conn", 42))

    class Control:
        session = "tls-session"

    ftp = _ftp_with_control_socket(Control())
    assert ftp.ntransfercmd("RETR x") == ("conn", 42)
    assert ftp.context.calls == [{"server_hostname": "printer.local", "session": "tls-session"}]


def test_data_channel_without_session_falls_back(monkeypatch):
    monkeypatch.setattr(ftplib.FTP, "ntransfercmd", lambda self, cmd, rest=None: ("conn", None))

    class Control:
        session = None

    ftp = _ftp_with_control_socket(Control())
    assert ftp.ntransfercmd("LIST") == ("conn", None)
    assert ftp.context.calls == [{"server_hostname": "printer.local"}]


def test_ftps_search_order_follows_model(monkeypatch):
    monkeypatch.setattr(BambuFTPS, "_subdirs", lambda self, d: [])
    root_first = BambuFTPS("h", "c", search_dirs=("/", "/cache", "/model"))._search_dirs()
    cache_first = BambuFTPS("h", "c", search_dirs=("/cache", "/", "/model"))._search_dirs()
    default = BambuFTPS("h", "c")._search_dirs()
    assert root_first[:2] == ["/", "/cache"] and cache_first[:2] == ["/cache", "/"]
    assert set(ftps_client.SEARCH_DIRS) <= set(default)


def test_no_external_curl_dependency():
    for p in (ROOT / "app").rglob("*.py"):
        assert "subprocess" not in p.read_text(encoding="utf-8") or p.name == "__init__.py", p


# ------------------------------------------------------------------ repository hygiene


def test_no_hard_coded_home_paths():
    needle = "/" + "Users/"
    offenders = [str(p.relative_to(ROOT)) for p in project_files()
                 if p.parent != ROOT / "macos" and needle in p.read_text(encoding="utf-8", errors="ignore")]
    assert offenders == []


def test_launchers_and_packaging_files_exist():
    for name in ("start.sh", "start.bat", "run.py", "Dockerfile", "docker-compose.yml", "LICENSE", ".env.example",
                 "README.md", "docs/README.tr.md", "requirements.txt", ".dockerignore", ".gitattributes"):
        assert (ROOT / name).is_file(), name
    assert "MIT License" in (ROOT / "LICENSE").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Unofficial community project. Not affiliated with, endorsed by, or sponsored by Bambu Lab." in readme
    for section in ("Supported printers", "Windows", "macOS", "Docker"):
        assert section in readme


def test_start_scripts_set_up_virtualenv():
    sh = (ROOT / "start.sh").read_text(encoding="utf-8")
    bat = (ROOT / "start.bat").read_bytes().decode("utf-8")
    for text in (sh, bat):
        assert ".venv" in text and "requirements.txt" in text and "run.py" in text
    assert "\r\n" in bat, "start.bat must use CRLF line endings"
    assert "\r\n" not in sh
    assert sh.startswith("#!")


def test_docker_files_mount_data_volume():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "./data:/app/data" in compose and "8000:8000" in compose
    assert "BAMBU_DATA_DIR=/app/data" in docker and "run.py" in docker
    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert "data" in ignore and ".env" in ignore


def test_gitignore_keeps_private_data_out():
    lines = {line.strip() for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()}
    for entry in ("data/", "*.db", "*.sqlite*", ".env", "logs/", ".venv/", "__pycache__/", ".DS_Store", "*.app/", "dist/", "build/"):
        assert entry in lines, entry
    assert "!.env.example" in lines or ".env.example" not in lines


def test_env_example_uses_placeholder_values():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    values = dict(re.findall(r"^(BAMBU_[A-Z_]+)=(.*)$", text, re.M))
    assert values["BAMBU_PRINTER_IP"] == "192.168.1.50"
    assert values["BAMBU_SERIAL"] == "01P00A000000000"
    assert values["BAMBU_ACCESS_CODE"] == "12345678"


def test_requirements_cover_windows_time_zones():
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert re.search(r"^tzdata\s*;\s*sys_platform\s*==\s*\"win32\"", req, re.M)


# ------------------------------------------------------------------ i18n


def _en():
    return json.loads((ROOT / "app/static/i18n/en.json").read_text(encoding="utf-8"))


def test_english_dictionary_is_valid():
    data = _en()
    assert data["strings"] and data["patterns"]
    for tr, en in data["strings"].items():
        assert isinstance(en, str) and en.strip(), tr
    for pattern, replacement in data["patterns"]:
        re.compile(pattern)
        groups = re.compile(pattern).groups
        for ref in re.findall(r"\$(\d)", replacement):
            assert 1 <= int(ref) <= groups, (pattern, replacement)


@pytest.mark.parametrize(
    "turkish, english",
    [("3 sa 12 dk", "3 h 12 min"), ("İptal (%40)", "Failed (40%)"), ("Yazıcı modeli tespit edildi: Bambu Lab X2D",
                                                                    "Printer model detected: Bambu Lab X2D")],
)
def test_english_patterns(turkish, english):
    for pattern, replacement in _en()["patterns"]:
        m = re.fullmatch(pattern, turkish)
        if m:
            out = re.sub(r"\$(\d)", lambda g: m.group(int(g.group(1))), replacement)
            assert out == english
            return
    pytest.fail(f"no pattern for {turkish!r}")


def test_static_ui_text_is_translated():
    """Every plain Turkish text node of index.html must have an English entry."""
    from html.parser import HTMLParser

    turkish = re.compile("[ÇĞİÖŞÜçğıöşü]")
    strings = {" ".join(k.split()) for k in _en()["strings"]}

    class Collector(HTMLParser):
        def __init__(self):
            super().__init__()
            self.skip = 0
            self.texts = set()

        def handle_starttag(self, tag, attrs):
            if tag in ("script", "style"):
                self.skip += 1
            for key, value in attrs:
                if key in ("placeholder", "title") and value and turkish.search(value):
                    self.texts.add(" ".join(value.split()))

        def handle_endtag(self, tag):
            if tag in ("script", "style"):
                self.skip -= 1

        def handle_data(self, data):
            text = " ".join(data.split())
            if not self.skip and turkish.search(text):
                self.texts.add(text)

    c = Collector()
    c.feed((ROOT / "app/static/index.html").read_text(encoding="utf-8"))
    missing = sorted(t for t in c.texts if t not in strings)
    assert missing == []


def test_index_loads_i18n_before_app():
    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    assert html.index("/static/i18n.js") < html.index("/static/app.js")
    assert "setLang('en')" in html and "setLang('tr')" in html
    assert "wizard.open" in html
