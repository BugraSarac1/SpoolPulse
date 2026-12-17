"""SpoolPulse for Windows: background server + system tray icon.

PyInstaller packs this file as SpoolPulse.exe (windows/spoolpulse.spec, no console window). It:

- starts the SpoolPulse (FastAPI/uvicorn) server in a background thread,
- opens http://127.0.0.1:8000 in the default browser once the server answers,
- shows a tray icon with "Open SpoolPulse", "Start with Windows" and "Quit".

If SpoolPulse is already running (tray app, start.bat or run.py), no second server is started:
the browser tab is opened and this process exits. If port 8000 is taken by another program,
the next free port is used.

Data, logs and .env live in %LOCALAPPDATA%\\SpoolPulse when packaged (see app/config.py);
SPOOLPULSE_HOME or BAMBU_DATA_DIR override it. HOST / PORT / NO_BROWSER work as in run.py.

From source, for development (needs `pip install pystray`):
    pythonw windows\\launcher.py [--no-browser] [--no-tray]
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

if not getattr(sys, "frozen", False):  # from source: make `app` and `run` importable
    _ROOT = str(Path(__file__).resolve().parent.parent)
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)

import run  # noqa: E402  (stdlib only: settings_from_env, browser_url, port_in_use)
from app.config import APP_HOME, APP_NAME, STATIC_DIR, is_frozen  # noqa: E402

log = logging.getLogger("spoolpulse.launcher")

PORT_SCAN = 20  # if the preferred port is busy, try the next 20 ports
START_TIMEOUT = 90.0  # first start creates the database and sample data
MUTEX_NAME = "SpoolPulseTrayMutex"  # windows/installer.iss uses it (AppMutex) to detect a running app
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = APP_NAME
NO_BROWSER_FLAG = "--no-browser"
LOG_MAX_BYTES = 5 * 1024 * 1024

STRINGS = {
    "en": {"open": "Open SpoolPulse", "autostart": "Start with Windows", "quit": "Quit",
           "start_failed": "SpoolPulse could not start.\n\nDetails are in the log file:\n{log}",
           "autostart_failed": "Could not change the Windows startup setting:\n{error}"},
    "tr": {"open": "SpoolPulse'u Aç", "autostart": "Windows ile Başlat", "quit": "Çıkış",
           "start_failed": "SpoolPulse başlatılamadı.\n\nAyrıntılar günlük dosyasında:\n{log}",
           "autostart_failed": "Windows başlangıç ayarı değiştirilemedi:\n{error}"},
}


# ------------------------------------------------------------------ paths, logging, language


def state_file() -> Path:
    return APP_HOME / "launcher.json"


def log_file() -> Path:
    return APP_HOME / "logs" / "spoolpulse.log"


def setup_logging() -> None:
    """A --windowed exe has no stdout/stderr (both None): uvicorn and logging would fail or print nowhere.
    Send both to %LOCALAPPDATA%\\SpoolPulse\\logs\\spoolpulse.log instead (one old copy is kept)."""
    if not (is_frozen() or sys.stdout is None or sys.stderr is None):
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        return
    path = log_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            os.replace(str(path), str(path.with_suffix(".log.1")))
    except OSError:
        pass
    stream = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
    sys.stdout = sys.stderr = stream
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        stream=stream, force=True)


def ui_language() -> str:
    """Tray menu language: Turkish on a Turkish Windows UI, English otherwise."""
    if sys.platform == "win32":
        try:
            import ctypes

            return "tr" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x1F else "en"
        except Exception:  # pragma: no cover - Windows only
            return "en"
    lang = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or ""
    return "tr" if lang.lower().startswith("tr") else "en"


def message_box(text: str, error: bool = True) -> None:
    log.log(logging.ERROR if error else logging.INFO, text)
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x10 if error else 0x40)
        except Exception:  # pragma: no cover - Windows only
            pass


# ------------------------------------------------------------------ finding a running server / a free port


def fetch_health(url: str, timeout: float = 1.0) -> Optional[Dict[str, Any]]:
    try:
        with urllib.request.urlopen(f"{url}/api/health", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def looks_like_spoolpulse(health: Optional[Dict[str, Any]]) -> bool:
    if not health:
        return False
    if health.get("app") == APP_NAME:
        return True
    # servers from before the "app" field was added
    return health.get("ok") is True and "mode" in health and "connection" in health


def read_state_port() -> Optional[int]:
    try:
        port = int(json.loads(state_file().read_text(encoding="utf-8"))["port"])
        return port if 0 < port < 65536 else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_state(port: int) -> None:
    try:
        state_file().parent.mkdir(parents=True, exist_ok=True)
        state_file().write_text(json.dumps({"port": port, "pid": os.getpid()}), encoding="utf-8")
    except OSError:
        log.warning("Could not write %s", state_file())


def clear_state() -> None:
    try:
        state_file().unlink()
    except OSError:
        pass


def candidate_ports(preferred: int, remembered: Optional[int]) -> List[int]:
    """Where an already running SpoolPulse may listen: the port the tray app used last time, then PORT/8000."""
    ports = [p for p in (remembered, preferred) if p]
    return list(dict.fromkeys(ports))


def find_running(host: str, ports: Iterable[int],
                 in_use: Callable[[str, int], bool] = run.port_in_use,
                 health: Callable[[str], Optional[Dict[str, Any]]] = fetch_health) -> Optional[str]:
    for port in ports:
        url = run.browser_url(host, port)
        if in_use(host, port) and looks_like_spoolpulse(health(url)):
            return url
    return None


def choose_port(host: str, preferred: int, scan: int = PORT_SCAN,
                in_use: Callable[[str, int], bool] = run.port_in_use) -> int:
    """The preferred port (PORT, default 8000) if free, else the next free one, else one the OS picks."""
    for port in range(preferred, min(preferred + scan + 1, 65536)):
        if not in_use(host, port):
            return port
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host if host not in ("", "0.0.0.0") else "127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(predicate: Callable[[], Any], timeout: float, interval: float = 0.3) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        result = predicate()
        if result or time.monotonic() >= deadline:
            return result
        time.sleep(interval)


# ------------------------------------------------------------------ single instance (Windows named mutex)


class SingleInstance:
    """Held while the tray app runs. The installer's AppMutex sees it and asks to close SpoolPulse first."""

    def __init__(self, name: str = MUTEX_NAME):
        self.name = name
        self.handle = None

    def acquire(self) -> bool:
        if sys.platform != "win32":
            return True
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
        self.handle = kernel32.CreateMutexW(None, False, self.name)
        if self.handle and ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            self.release()
            return False
        return True

    def release(self) -> None:
        if self.handle and sys.platform == "win32":
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
            kernel32.CloseHandle(self.handle)
        self.handle = None


# ------------------------------------------------------------------ "Start with Windows" (HKCU Run key)


def _winreg():
    import winreg  # Windows only; tests replace this function

    return winreg


def autostart_command(frozen: Optional[bool] = None, executable: Optional[str] = None,
                      script: Optional[str] = None) -> str:
    """What Windows runs at sign-in. No browser tab then: the tray icon is enough."""
    frozen = is_frozen() if frozen is None else frozen
    executable = executable or sys.executable
    if frozen:
        return f'"{executable}" {NO_BROWSER_FLAG}'
    exe = Path(executable)
    pythonw = exe.with_name("pythonw.exe")
    if exe.name.lower() == "python.exe" and pythonw.exists():
        exe = pythonw  # no console window at sign-in
    return f'"{exe}" "{script or Path(__file__).resolve()}" {NO_BROWSER_FLAG}'


def autostart_value() -> Optional[str]:
    winreg = _winreg()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
            value, _kind = winreg.QueryValueEx(key, RUN_VALUE)
            return str(value)
    except OSError:
        return None


def autostart_enabled() -> bool:
    return bool(autostart_value())


def set_autostart(enabled: bool, command: Optional[str] = None) -> None:
    winreg = _winreg()
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, command or autostart_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_VALUE)
            except FileNotFoundError:
                pass


def refresh_autostart_path() -> None:
    """After an update or a move to another folder, point the startup entry at this exe."""
    try:
        current = autostart_value()
        if current and current != autostart_command():
            set_autostart(True)
    except Exception:  # registry unavailable: not worth failing the start for
        log.debug("autostart refresh skipped", exc_info=True)


# ------------------------------------------------------------------ server thread


class BackgroundServer:
    def __init__(self, host: str, port: int):
        import uvicorn

        from app.main import create_app  # imported here: after the log redirect (app.main configures logging)

        kwargs = dict(factory=True, host=host, port=port, log_level="info", access_log=False,
                      loop="asyncio", http="h11", ws="none", lifespan="on")
        try:
            # open browser tabs keep an SSE stream: don't let them hold up Quit
            config = uvicorn.Config(create_app, timeout_graceful_shutdown=2, **kwargs)
        except TypeError:  # uvicorn < 0.22
            config = uvicorn.Config(create_app, **kwargs)
        self.server = uvicorn.Server(config)
        self.error: Optional[BaseException] = None
        self.thread = threading.Thread(target=self._run, name="spoolpulse-server", daemon=True)

    def _run(self) -> None:
        try:
            self.server.run()  # signal handlers are skipped outside the main thread
        except BaseException as exc:  # uvicorn calls sys.exit(1) when it cannot bind
            self.error = exc
            log.exception("SpoolPulse server stopped with an error")

    def start(self) -> None:
        self.thread.start()

    def wait_started(self, timeout: float = START_TIMEOUT) -> bool:
        wait_for(lambda: self.server.started or not self.thread.is_alive(), timeout, 0.1)
        return bool(self.server.started) and self.thread.is_alive()

    def wait(self) -> None:
        while self.thread.is_alive():
            self.thread.join(0.5)  # short joins keep Ctrl+C working

    def stop(self) -> None:
        if not self.thread.is_alive():
            return
        self.server.should_exit = True
        self.thread.join(10)
        if self.thread.is_alive():
            self.server.force_exit = True
            self.thread.join(5)


# ------------------------------------------------------------------ tray icon


def run_tray(url: str, server: BackgroundServer, strings: Dict[str, str]) -> None:
    import pystray
    from PIL import Image

    image = Image.open(STATIC_DIR / "brand" / "logo.png")

    def on_open(icon, item):
        webbrowser.open(url)

    def on_toggle_autostart(icon, item):
        try:
            set_autostart(not autostart_enabled())
        except Exception as exc:
            message_box(strings["autostart_failed"].format(error=exc))
        icon.update_menu()

    def is_autostart(item) -> bool:
        try:
            return autostart_enabled()
        except Exception:
            return False

    def on_quit(icon, item):
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem(strings["open"], on_open, default=True),  # default: double-click on the icon
        pystray.MenuItem(strings["autostart"], on_toggle_autostart, checked=is_autostart),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(strings["quit"], on_quit),
    )
    icon = pystray.Icon(APP_NAME, image, f"{APP_NAME} - {url}", menu)

    def stop_icon_with_server():
        server.thread.join()
        try:
            icon.stop()
        except Exception:
            pass

    threading.Thread(target=stop_icon_with_server, name="spoolpulse-watch", daemon=True).start()
    icon.run()


# ------------------------------------------------------------------ main


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=APP_NAME, description="SpoolPulse tray launcher")
    parser.add_argument(NO_BROWSER_FLAG, dest="no_browser", action="store_true",
                        help="do not open a browser tab (used by Start with Windows)")
    parser.add_argument("--no-tray", action="store_true", help="no tray icon; run until the process is stopped")
    args, _unknown = parser.parse_known_args(argv)  # tolerate extra arguments (e.g. from shortcuts)
    return args


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    setup_logging()
    strings = STRINGS[ui_language()]
    cfg = run.settings_from_env()
    host, preferred = cfg["host"], cfg["port"]
    open_browser = not (args.no_browser or cfg["no_browser"])
    log.info("SpoolPulse launcher starting (data: %s)", APP_HOME)

    instance = SingleInstance()
    if not instance.acquire():
        # Another SpoolPulse tray app is running (maybe still starting): just bring up its page.
        url = wait_for(lambda: find_running(host, candidate_ports(preferred, read_state_port())), 30.0, 0.5)
        if url and open_browser:
            webbrowser.open(url)
        return 0

    try:
        running = find_running(host, candidate_ports(preferred, read_state_port()))
        if running:
            log.info("SpoolPulse is already running at %s; opening it instead of starting a second server", running)
            if open_browser:
                webbrowser.open(running)
            return 0

        port = choose_port(host, preferred)
        if port != preferred:
            log.info("Port %s is busy; using %s", preferred, port)
        url = run.browser_url(host, port)
        try:
            server = BackgroundServer(host, port)
        except Exception:
            log.exception("Could not load the SpoolPulse server")
            message_box(strings["start_failed"].format(log=log_file()))
            return 1
        server.start()
        if not server.wait_started():
            server.stop()
            message_box(strings["start_failed"].format(log=log_file()))
            return 1
        write_state(port)
        log.info("SpoolPulse is running at %s", url)
        if open_browser:
            webbrowser.open(url)
        if sys.platform == "win32":
            refresh_autostart_path()

        try:
            if args.no_tray:
                server.wait()
            else:
                try:
                    run_tray(url, server, strings)
                except Exception:
                    log.exception("Tray icon unavailable; the server keeps running without it")
                    server.wait()
        except KeyboardInterrupt:
            pass
        finally:
            server.stop()
            clear_state()
        return 0
    finally:
        instance.release()


if __name__ == "__main__":
    sys.exit(main())
