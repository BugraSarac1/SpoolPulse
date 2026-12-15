"""Cross-platform launcher (Windows / macOS / Linux).

    python run.py                 # http://127.0.0.1:8000 and open the browser
    HOST=0.0.0.0 PORT=8080 python run.py
    NO_BROWSER=1 python run.py

`start.sh` / `start.bat` create the virtual environment, install requirements and then call this file.
Only the standard library is used before uvicorn starts, so it works the same on every OS.
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MIN_PYTHON = (3, 9)


def settings_from_env(env=None) -> dict:
    env = os.environ if env is None else env
    host = (env.get("HOST") or "127.0.0.1").strip()
    try:
        port = int(env.get("PORT") or 8000)
    except ValueError:
        port = 8000
    no_browser = (env.get("NO_BROWSER") or "").strip().lower() in ("1", "true", "yes")
    return {"host": host, "port": port, "no_browser": no_browser}


def browser_url(host: str, port: int) -> str:
    """0.0.0.0 / :: are not browsable addresses: open the loopback address instead."""
    shown = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    if ":" in shown and not shown.startswith("["):
        shown = f"[{shown}]"
    return f"http://{shown}:{port}"


def port_in_use(host: str, port: int) -> bool:
    probe = "127.0.0.1" if host in ("0.0.0.0", "") else ("::1" if host == "::" else host)
    family = socket.AF_INET6 if ":" in probe else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((probe, port)) == 0


def open_browser_when_ready(url: str, timeout: float = 30.0) -> None:
    def _wait():
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"{url}/api/health", timeout=1):
                    webbrowser.open(url)
                    return
            except OSError:
                time.sleep(0.3)

    threading.Thread(target=_wait, daemon=True).start()


def main() -> int:
    if sys.version_info < MIN_PYTHON:
        print(f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ is required (found {sys.version.split()[0]}).")
        return 1
    os.chdir(ROOT)
    cfg = settings_from_env()
    url = browser_url(cfg["host"], cfg["port"])
    if port_in_use(cfg["host"], cfg["port"]):
        print(f"Port {cfg['port']} is already in use. Is SpoolPulse already running? Try: PORT=8001")
        if not cfg["no_browser"]:
            webbrowser.open(url)
        return 1
    try:
        import uvicorn
    except ImportError:
        print("Dependencies are missing. Run start.sh (macOS/Linux) or start.bat (Windows) first.")
        return 1
    print(f"SpoolPulse: {url}   (Ctrl+C to stop)")
    if not cfg["no_browser"]:
        open_browser_when_ready(url)
    uvicorn.run("app.main:create_app", factory=True, host=cfg["host"], port=cfg["port"], log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
