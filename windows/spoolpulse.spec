# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: SpoolPulse.exe, a one-folder (--onedir) build without a console window (--windowed).

    python -m PyInstaller --noconfirm --clean --distpath dist --workpath build/pyinstaller windows/spoolpulse.spec

Output: dist/SpoolPulse/SpoolPulse.exe (+ its _internal folder). windows/build-installer.ps1 runs this,
then wraps the folder into dist/SpoolPulse-Setup.exe with Inno Setup (windows/installer.iss).
The icon comes from logo.png (windows/make_icon.py); SPOOLPULSE_VERSION (e.g. 1.2.0.0) sets the file version.
"""
import importlib.util
import os
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821  (SPECPATH is set by PyInstaller)
ICON = ROOT / "build" / "windows" / "SpoolPulse.ico"

if not ICON.exists():
    sys.path.insert(0, str(ROOT / "windows"))
    from make_icon import make_icon

    make_icon(ROOT / "logo.png", ICON)

# Web UI (index.html, app.js, i18n/*.json translations, brand images): read from sys._MEIPASS/app/static
datas = [(str(ROOT / "app" / "static"), "app/static")]
HAS_TZDATA = importlib.util.find_spec("tzdata") is not None  # installed on Windows (requirements.txt)
if HAS_TZDATA:
    datas += collect_data_files("tzdata")  # IANA time zones: Windows has no system zoneinfo database
datas += collect_data_files("certifi")  # Bambu Cloud TLS

hiddenimports = (
    collect_submodules("app")
    + collect_submodules("uvicorn")  # uvicorn loads its loop/protocol/lifespan modules by name
    + ["sqlalchemy.dialects.sqlite", "pystray._win32", "python_multipart", "multipart", "zoneinfo"]
    + (collect_submodules("tzdata") if HAS_TZDATA else [])
)


def _version_info():
    """Windows file properties (Details tab): version, product name, copyright."""
    if sys.platform != "win32":
        return None
    from PyInstaller.utils.win32 import versioninfo as vi

    raw = os.environ.get("SPOOLPULSE_VERSION", "")
    if not raw:
        m = re.search(r'version="(\d+(?:\.\d+){0,3})', (ROOT / "app" / "main.py").read_text(encoding="utf-8"))
        raw = m.group(1) if m else "0.0.0"
    nums = tuple((list(int(p) for p in re.findall(r"\d+", raw)[:4]) + [0, 0, 0, 0])[:4])
    text = ".".join(str(n) for n in nums)
    strings = [vi.StringStruct(k, v) for k, v in (
        ("CompanyName", "SpoolPulse contributors"),
        ("FileDescription", "SpoolPulse - filament & print tracker for Bambu Lab printers"),
        ("FileVersion", text), ("InternalName", "SpoolPulse"), ("OriginalFilename", "SpoolPulse.exe"),
        ("ProductName", "SpoolPulse"), ("ProductVersion", text),
        ("LegalCopyright", "MIT License"))]
    info = vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=nums, prodvers=nums),
        kids=[vi.StringFileInfo([vi.StringTable("040904B0", strings)]),
              vi.VarFileInfo([vi.VarStruct("Translation", [1033, 1200])])])
    path = ROOT / "build" / "windows" / "version_info.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(info), encoding="utf-8")
    return str(path)


a = Analysis(
    [str(ROOT / "windows" / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "_pytest", "IPython", "watchfiles"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,  # --onedir
    name="SpoolPulse",
    console=False,  # --windowed: no console window; launcher.py logs to %LOCALAPPDATA%\SpoolPulse\logs
    icon=[str(ICON)],
    version=_version_info(),
    debug=False,
    strip=False,
    upx=False,  # UPX-packed exes trip antivirus heuristics
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="SpoolPulse")
