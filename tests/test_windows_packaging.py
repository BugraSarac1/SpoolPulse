"""Windows installer: frozen-mode paths, the tray launcher and the packaging / CI files."""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from app import config as app_config

ROOT = Path(__file__).resolve().parent.parent
WIN = ROOT / "windows"


def _load_launcher():
    spec = importlib.util.spec_from_file_location("spoolpulse_launcher", WIN / "launcher.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


launcher = _load_launcher()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ------------------------------------------------------------------ data / bundle directories


def test_source_mode_keeps_project_data_dir():
    assert app_config.user_home_dir({}, frozen=False) == app_config.SOURCE_ROOT
    assert app_config.default_data_dir({}, frozen=False) == ROOT / "data"
    assert app_config.bundle_dir(frozen=False) == ROOT
    assert app_config.STATIC_DIR == ROOT / "app" / "static"
    assert (app_config.STATIC_DIR / "index.html").is_file()


def test_source_mode_load_config_unchanged(monkeypatch):
    for var in ("BAMBU_DATA_DIR", "SPOOLPULSE_HOME"):
        monkeypatch.delenv(var, raising=False)
    cfg = app_config.load_config()
    assert cfg.data_dir == ROOT / "data"
    assert cfg.db_path == ROOT / "data" / "bambu_tracker.db"
    assert cfg.env_path == ROOT / ".env"


def test_frozen_windows_uses_localappdata():
    env = {"LOCALAPPDATA": r"C:\Users\me\AppData\Local"}
    home = app_config.user_home_dir(env, frozen=True, platform="win32")
    assert home == Path(r"C:\Users\me\AppData\Local") / "SpoolPulse"
    assert app_config.default_data_dir(env, frozen=True, platform="win32") == home / "data"


def test_frozen_windows_without_localappdata_falls_back_to_profile():
    home = app_config.user_home_dir({}, frozen=True, platform="win32")
    assert home == Path.home() / "AppData" / "Local" / "SpoolPulse"


@pytest.mark.parametrize("platform, expected", [
    ("darwin", Path.home() / "Library" / "Application Support" / "SpoolPulse"),
    ("linux", Path.home() / ".local" / "share" / "SpoolPulse"),
])
def test_frozen_other_platforms(platform, expected):
    assert app_config.user_home_dir({}, frozen=True, platform=platform) == expected


def test_env_overrides_win_in_both_modes(tmp_path):
    for frozen in (True, False):
        env = {"SPOOLPULSE_HOME": str(tmp_path / "home"), "LOCALAPPDATA": "C:/x"}
        assert app_config.user_home_dir(env, frozen=frozen, platform="win32") == tmp_path / "home"
        assert app_config.default_data_dir(env, frozen=frozen, platform="win32") == tmp_path / "home" / "data"
        env["BAMBU_DATA_DIR"] = str(tmp_path / "db")
        assert app_config.default_data_dir(env, frozen=frozen, platform="win32") == tmp_path / "db"


def test_frozen_bundle_dir_is_meipass(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert app_config.bundle_dir(frozen=True) == tmp_path


def test_frozen_load_config_uses_user_home(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("SPOOLPULSE_HOME", str(tmp_path))
    monkeypatch.delenv("BAMBU_DATA_DIR", raising=False)
    assert app_config.is_frozen()
    assert app_config.load_config().data_dir == tmp_path / "data"


def test_health_identifies_spoolpulse(client):
    body = client.get("/api/health").json()
    assert body["ok"] is True and body["app"] == "SpoolPulse"
    assert launcher.looks_like_spoolpulse(body)


# ------------------------------------------------------------------ launcher logic


def test_recognises_old_and_foreign_servers():
    assert launcher.looks_like_spoolpulse({"ok": True, "mode": "real", "connection": "lan"})  # before "app" existed
    assert not launcher.looks_like_spoolpulse({"status": "ok"})
    assert not launcher.looks_like_spoolpulse(None)


def test_choose_port_prefers_8000_then_next_free():
    assert launcher.choose_port("127.0.0.1", 8000, in_use=lambda h, p: False) == 8000
    busy = {8000, 8001}
    assert launcher.choose_port("127.0.0.1", 8000, in_use=lambda h, p: p in busy) == 8002
    port = launcher.choose_port("127.0.0.1", 8000, scan=3, in_use=lambda h, p: True)
    assert port not in (8000, 8001, 8002, 8003) and 0 < port < 65536


def test_find_running_only_accepts_spoolpulse():
    healthy = {"ok": True, "app": "SpoolPulse"}
    found = launcher.find_running("127.0.0.1", [8001, 8000], in_use=lambda h, p: True,
                                  health=lambda url: healthy if url.endswith(":8000") else {"other": 1})
    assert found == "http://127.0.0.1:8000"
    assert launcher.find_running("127.0.0.1", [8000], in_use=lambda h, p: False, health=lambda u: healthy) is None
    assert launcher.find_running("127.0.0.1", [8000], in_use=lambda h, p: True, health=lambda u: None) is None


def test_candidate_ports_remembered_first_without_duplicates():
    assert launcher.candidate_ports(8000, None) == [8000]
    assert launcher.candidate_ports(8000, 8003) == [8003, 8000]
    assert launcher.candidate_ports(8000, 8000) == [8000]


def test_state_file_round_trip(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "APP_HOME", tmp_path)
    assert launcher.read_state_port() is None
    launcher.write_state(8004)
    assert launcher.read_state_port() == 8004
    launcher.clear_state()
    assert launcher.read_state_port() is None
    (tmp_path / "launcher.json").write_text("{broken", encoding="utf-8")
    assert launcher.read_state_port() is None


def test_parse_args():
    assert launcher.parse_args([]).no_browser is False
    args = launcher.parse_args(["--no-browser", "--no-tray", "--unknown"])
    assert args.no_browser and args.no_tray


def test_autostart_command(tmp_path):
    exe = r"C:\Users\me\AppData\Local\Programs\SpoolPulse\SpoolPulse.exe"
    assert launcher.autostart_command(frozen=True, executable=exe) == f'"{exe}" --no-browser'
    (tmp_path / "python.exe").write_text("")
    (tmp_path / "pythonw.exe").write_text("")
    cmd = launcher.autostart_command(frozen=False, executable=str(tmp_path / "python.exe"), script="launcher.py")
    assert cmd == f'"{tmp_path / "pythonw.exe"}" "launcher.py" --no-browser'


class FakeWinreg:
    HKEY_CURRENT_USER = "HKCU"
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self):
        self.values = {}

    class _Key:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def OpenKey(self, root, path, reserved, access):
        assert (root, path) == ("HKCU", launcher.RUN_KEY)
        return self._Key()

    CreateKeyEx = OpenKey

    def QueryValueEx(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name], self.REG_SZ

    def SetValueEx(self, key, name, reserved, kind, value):
        self.values[name] = value

    def DeleteValue(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        del self.values[name]


def test_start_with_windows_toggles_hkcu_run(monkeypatch):
    reg = FakeWinreg()
    monkeypatch.setattr(launcher, "_winreg", lambda: reg)
    assert launcher.autostart_enabled() is False
    launcher.set_autostart(True, command='"C:\\SpoolPulse.exe" --no-browser')
    assert launcher.autostart_enabled() is True
    assert reg.values == {"SpoolPulse": '"C:\\SpoolPulse.exe" --no-browser'}
    launcher.set_autostart(False)
    launcher.set_autostart(False)  # already off: no error
    assert launcher.autostart_enabled() is False


def test_autostart_entry_follows_the_exe(monkeypatch):
    reg = FakeWinreg()
    monkeypatch.setattr(launcher, "_winreg", lambda: reg)
    monkeypatch.setattr(launcher, "autostart_command", lambda: '"C:\\new\\SpoolPulse.exe" --no-browser')
    launcher.refresh_autostart_path()
    assert reg.values == {}  # off stays off
    reg.values["SpoolPulse"] = '"C:\\old\\SpoolPulse.exe" --no-browser'
    launcher.refresh_autostart_path()
    assert reg.values["SpoolPulse"] == '"C:\\new\\SpoolPulse.exe" --no-browser'


def test_launcher_starts_server_in_user_home(tmp_path):
    """End to end, from source: the server runs in the background and keeps its data in SPOOLPULSE_HOME."""
    port = _free_port()
    env = {k: v for k, v in os.environ.items() if k not in ("BAMBU_DATA_DIR", "HOST")}
    env.update(SPOOLPULSE_HOME=str(tmp_path), PORT=str(port), NO_BROWSER="1", PYTHONDONTWRITEBYTECODE="1")
    log_path = tmp_path / "server.log"
    log_fh = open(log_path, "wb")
    proc = subprocess.Popen([sys.executable, str(WIN / "launcher.py"), "--no-tray"], env=env,
                            stdout=subprocess.DEVNULL, stderr=log_fh)
    try:
        url = f"http://127.0.0.1:{port}"
        body = None
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and proc.poll() is None:
            try:
                with urllib.request.urlopen(f"{url}/api/health", timeout=1) as resp:
                    body = json.loads(resp.read())
                    break
            except OSError:
                time.sleep(0.3)
        assert body and body["app"] == "SpoolPulse", log_path.read_text(encoding="utf-8", errors="replace")
        with urllib.request.urlopen(f"{url}/static/app.js", timeout=5) as resp:
            assert resp.status == 200
        assert (tmp_path / "data" / "bambu_tracker.db").is_file()
        state = tmp_path / "launcher.json"  # written right after the server reports it has started
        assert launcher.wait_for(state.is_file, 10.0, 0.05)
        assert json.loads(state.read_text(encoding="utf-8"))["port"] == port

        # A second launch finds the running server and exits instead of starting another one.
        second = subprocess.run([sys.executable, str(WIN / "launcher.py"), "--no-tray"], env=env,
                                capture_output=True, timeout=30)
        assert second.returncode == 0
        assert b"already running" in second.stderr
    finally:
        proc.terminate()
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)
        log_fh.close()


# ------------------------------------------------------------------ packaging & CI files


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8-sig")


def test_pyinstaller_spec_is_onedir_windowed_with_icon():
    spec = read("windows/spoolpulse.spec")
    assert 'name="SpoolPulse"' in spec and "console=False" in spec
    assert "exclude_binaries=True" in spec and "COLLECT(" in spec  # one-folder build
    assert '"app" / "static"' in spec and '"app/static"' in spec
    assert "launcher.py" in spec and "SpoolPulse.ico" in spec and "make_icon" in spec
    compile(spec, "spoolpulse.spec", "exec")


def test_make_icon_builds_multi_size_ico(tmp_path):
    from PIL import Image

    sys.path.insert(0, str(WIN))
    try:
        from make_icon import make_icon
    finally:
        sys.path.remove(str(WIN))
    out = make_icon(ROOT / "logo.png", tmp_path / "x" / "SpoolPulse.ico")
    sizes = Image.open(out).info["sizes"]
    assert {(16, 16), (32, 32), (48, 48), (256, 256)} <= set(sizes)


def test_inno_setup_script():
    raw = (WIN / "installer.iss").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "installer.iss needs a UTF-8 BOM (Turkish text)"
    iss = read("windows/installer.iss")
    for needle in ("PrivilegesRequired=lowest", "WizardStyle=modern", "OutputBaseFilename=SpoolPulse-Setup",
                   'MessagesFile: "compiler:Default.isl"', 'MessagesFile: "compiler:Languages\\Turkish.isl"',
                   "{autoprograms}", "{autodesktop}", "Tasks: desktopicon", "Flags: unchecked",
                   "postinstall", "skipifsilent", "uninsdeletevalue", "CurUninstallStepChanged",
                   "MB_DEFBUTTON2", "SetupIconFile=..\\build\\windows\\SpoolPulse.ico"):
        assert needle in iss, needle
    assert f'#define AppMutexName "{launcher.MUTEX_NAME}"' in iss and "AppMutex={#AppMutexName}" in iss
    assert "{localappdata}\\{#AppName}" in iss  # user data folder, apart from {autopf} program files


def test_build_script():
    raw = (WIN / "build-installer.ps1").read_bytes()
    assert raw.isascii(), "Windows PowerShell 5.1 misreads non-ASCII text in a BOM-less script"
    ps1 = raw.decode("ascii")
    for needle in ("make_icon.py", "logo.png", "-m\", \"PyInstaller", "windows\\spoolpulse.spec", "ISCC.exe",
                   "windows\\installer.iss", "SpoolPulse-Setup.exe", "$LASTEXITCODE"):
        assert needle in ps1, needle


def test_build_requirements():
    req = read("windows/requirements-build.txt")
    assert "pyinstaller" in req and "pystray" in req


def test_github_workflow():
    wf = read(".github/workflows/build-windows.yml")
    for needle in ("workflow_dispatch", 'tags: ["v*"]', "runs-on: windows-latest", "windows/requirements-build.txt",
                   "./windows/build-installer.ps1", "actions/upload-artifact@v4", "softprops/action-gh-release@v2",
                   "dist/SpoolPulse-Setup.exe", "startsWith(github.ref, 'refs/tags/v')", "contents: write"):
        assert needle in wf, needle
    for line in wf.splitlines():  # tag names reach scripts only through env (no script injection)
        if "github.ref_name" in line:
            assert line.strip().startswith("REF_NAME:"), line


def test_gitattributes_keep_windows_line_endings():
    attrs = read(".gitattributes")
    assert "*.ps1 text eol=crlf" in attrs and "*.iss text eol=crlf" in attrs
