<p align="center">
  <img src="logo.png" alt="SpoolPulse logo" width="110" />
</p>

<h1 align="center">SpoolPulse</h1>

<p align="center"><b>Self-hosted filament, AMS & print-cost tracker for Bambu Lab printers. LAN-first, cloud optional.</b></p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-green.svg" alt="MIT License" /></a>
  <img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white" alt="Python 3.9+" />
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Windows%20%7C%20Linux%20%7C%20Docker-lightgrey" alt="macOS | Windows | Linux | Docker" />
  <img src="https://img.shields.io/badge/UI-EN%20%7C%20TR-blue" alt="EN | TR" />
</p>

<p align="center">🇹🇷 <a href="docs/README.tr.md">Türkçe README</a></p>

> **Unofficial community project. Not affiliated with, endorsed by, or sponsored by Bambu Lab.**
> "Bambu Lab" and the printer model names are trademarks of their respective owners.

A self-hosted web app that watches your Bambu Lab printer, tracks every print and subtracts the filament used from the right spool in your inventory. Every color and every AMS slot is handled on its own.
It runs on your own computer (Windows, macOS, Linux) or in Docker. Your data stays in a local SQLite file.

## Screenshots

| Overview | Spool inventory | Projects & cost |
|:---:|:---:|:---:|
| <img src="docs/screenshots/SpoolPulse_1.png" alt="Overview: live printer, dual nozzle, AMS and external spools" width="300" /> | <img src="docs/screenshots/SpoolPulse_2.png" alt="Spool inventory" width="300" /> | <img src="docs/screenshots/SpoolPulse_3.png" alt="Projects with cost and suggested selling price" width="300" /> |

## Features

- **Live printer dashboard:** status, progress, layers and time left.
  - An open-frame or enclosed 3D-printer icon that matches your model (A series vs. X / P / H series).
  - Nozzle and bed temperatures, with both nozzles on dual-nozzle printers.
  - Chamber temperature on printers that have a chamber sensor.
  - A model badge such as "Bambu Lab X1C".
- **Automatic model detection:** from the printer's own MQTT reply (`get_version`), Bambu Cloud, or the serial number.
  - The UI adapts to the model's capabilities.
  - Unknown future models still work, and you can pick the model by hand.
- **Multi-AMS & external spool:** shows every unit (AMS, AMS Lite, AMS 2 Pro, AMS HT) and the external spool.
  - AMS slots are matched to inventory spools by material and color (CIEDE2000).
  - One physical spool can sit in only one slot. A spool already linked to another slot, or one that is used up, is never matched again.
  - If a slot has no free match, it is marked *New Spool (Unmatched)*. **+ Add New Spool** on the slot card creates a 1000 g spool from the slot's material and color and links it.
  - **Auto-Refill tracking:** when the AMS switches to a backup slot of the same material and color mid-print, the switch is recorded.
    - The empty spool is set to 0 g and marked *Empty*.
    - The rest of the weight is subtracted from the backup spool, on its own line at its own price per kg.
    - The print gets an *Auto-Refill* badge.
- **Per-spool accounting:** each finished print subtracts the sliced weight of each color from the spool that printed it.
  - Failed or cancelled prints subtract a share of the weight based on progress.
  - Prints whose spool could not be identified are marked *Unassigned* and can be fixed with one click.
- **Print history** with plate previews, grams, time and electricity cost.
  - Also imports `.3mf` files by drag & drop, or straight from the printer's SD card over FTPS.
- **LAN-first hybrid connection:** local network first, with automatic IP discovery (SSDP) when the printer's address changes; if the printer is unreachable, the app falls back to **Bambu Cloud** and switches back to LAN when you are home again.
- **Projects:** group prints (e.g. "Figurines", "Customer order", "Desk organizer").
  - Each project shows its prints, total grams, total print time and filament cost.
  - Add an optional hourly electricity rate, extra costs (packaging, paint, shipping…) and a markup to get the total cost and a suggested selling price.
    - Quick markup chips: 0%, 30%, 50%, 100%.
  - **+ Add Prints** on a project card opens a searchable list of all prints. Prints already in another project are tagged.
- **Electricity reference:** **Suggest for My Printer Model** in Settings fills in the model's average power draw.
  - Example values: A1 mini 95 W, A1 130 W, P1/X1 115 W, H2D/H2C/X2D 185 W.
  - It also fills in a reference residential kWh tariff for your currency, which you can edit.
  - The hourly cost is shown live (e.g. `~₺0.85 / h`).
- **Multi-select in print history:** tick several prints to see their combined grams, time and cost, and add them to a project in one click.
- **Statistics:** monthly filament use, material breakdown, success rate, and filament and electricity cost in your currency.
  - The dashboard's cost card can show *This month*, *Last 30 days* or *All time*.
- **Simulation mode:** a virtual printer that speaks the real MQTT format, so you can try everything without hardware.
- **English and Turkish UI.** The language follows your browser and can be switched in one click in the top bar.
- **Setup wizard** on first launch: Local network / Bambu Cloud / Simulation.
- **Runs everywhere:** Windows, macOS, Linux and Docker. On macOS there is an optional `SpoolPulse.app` with a menu-bar widget showing the printer icon and print progress.

## Supported printers

| Model | Icon | Dual nozzle | Chamber sensor | AMS types | Max AMS units |
|---|---|:---:|:---:|---|:---:|
| X1 / X1 Carbon | Enclosed | – | ✅ | AMS, AMS 2 Pro, AMS HT | 4 |
| X1E | Enclosed | – | ✅ | AMS, AMS 2 Pro, AMS HT | 4 |
| P1P | Enclosed* | – | – | AMS, AMS 2 Pro, AMS HT | 4 |
| P1S | Enclosed | – | – | AMS, AMS 2 Pro, AMS HT | 4 |
| P2S | Enclosed | – | ✅ | AMS, AMS 2 Pro, AMS HT | 8 |
| A1 | Open | – | – | AMS Lite; or AMS, AMS 2 Pro, AMS HT (firmware 01.07+, A1 hub) | 4 |
| A1 mini | Open | – | – | AMS Lite; or AMS, AMS 2 Pro, AMS HT (firmware 01.07+, A1 hub) | 4 |
| H2D / H2D Pro | Enclosed | ✅ | ✅ | AMS, AMS 2 Pro, AMS HT | 12 |
| H2C | Enclosed | ✅ | ✅ | AMS, AMS 2 Pro, AMS HT | 12 |
| H2S | Enclosed | – | ✅ | AMS, AMS 2 Pro, AMS HT | 12 |
| X2D | Enclosed | ✅ | ✅ | AMS, AMS 2 Pro, AMS HT | 12 |
| Newer / unknown models | by series (A = open) | from live data | from live data | from live data | 4 |

\* The P1P is drawn with the enclosed (CoreXY) icon like the rest of the P series.

On dual-nozzle printers (H2D, H2C, X2D) each AMS card shows the nozzle it feeds (right, left, or both with the Filament Track Switch), and the two external spools are tracked separately: **External** feeds the left nozzle, **External 2** the right (main) nozzle.

The model is detected in this order:

1. Your manual choice in Settings.
2. The printer's own `get_version` reply.
3. The Bambu Cloud device list.
4. A serial number prefix, as a hint only.

> Developed and tested against a real printer on the local network. Bambu Cloud support is built from the community-documented (unofficial) API and is covered by mocked tests. Please open an issue if something behaves differently on your model.

## Quick start

You need **Python 3.9 or newer**, or Docker.

### Windows

**Installer (no Python needed):** download **`SpoolPulse-Setup.exe`** from the [Releases](https://github.com/BugraSarac1/SpoolPulse/releases) page and run it.

- It installs for your user only (no administrator rights), in English or Turkish, with a Start menu shortcut and an optional desktop shortcut.
- SpoolPulse runs in the background with an icon in the system tray (next to the clock). The menu has **Open SpoolPulse**, **Start with Windows** and **Quit**.
- Your browser opens **http://127.0.0.1:8000**. If SpoolPulse is already running, starting it again just opens the page. If port 8000 is taken by another program, the next free port is used.
- Your data lives in `%LOCALAPPDATA%\SpoolPulse\data` (logs in `%LOCALAPPDATA%\SpoolPulse\logs`). The uninstaller asks before deleting it.
- The installer is not code-signed, so Windows SmartScreen may warn on first run: click *More info → Run anyway*.

**From source:**

1. Install Python 3 from [python.org](https://www.python.org/downloads/) and tick **"Add python.exe to PATH"**.
2. Download this repository (green **Code** button → *Download ZIP*) and unzip it.
3. Double-click **`start.bat`**.

   The first run creates a virtual environment and installs the dependencies; this takes about a minute. Then your browser opens **http://127.0.0.1:8000**.

### macOS / Linux

1. Make sure `python3 --version` prints 3.9 or newer. On macOS: `xcode-select --install` or `brew install python`.
2. Clone the repository:
   ```bash
   git clone https://github.com/BugraSarac1/SpoolPulse.git && cd SpoolPulse
   ```
3. Start it:
   ```bash
   ./start.sh
   ```
   It sets itself up on the first run and opens **http://127.0.0.1:8000**.

Optional on macOS: `./macos/install-app.sh` installs a background service (LaunchAgent) and **SpoolPulse.app** in `/Applications`.

- The app is a native window around the web UI.
- Its menu-bar icon shows the printer type and the print progress (e.g. `42%`).
- The menu shows the connection type: local network or Bambu Cloud.

`./macos/uninstall-app.sh` removes the service and the app; your data is kept.

### Docker

1. Install Docker Desktop, or Docker Engine with the compose plugin.
2. Clone the repository and `cd` into it.
3. Start the container:
   ```bash
   docker compose up -d
   ```
   Then open **http://localhost:8000**. The database lives in `./data` on the host.

Docker notes:

- Set `TZ` in `docker-compose.yml` to your time zone so that monthly statistics line up.
- Automatic printer discovery (SSDP broadcast) does not cross Docker's bridge network. Either enter the printer IP by hand, or uncomment `network_mode: host` on Linux.

### First launch

A setup wizard asks how to connect:

- **Local network (LAN):** enter the printer's IP address, serial number and 8-character Access Code.
  - On the printer screen, the IP and Access Code are under *Settings → WLAN* and the serial number is under *Settings → Device*.
  - **Find printer on network** can locate a printer whose IP has changed.
- **Bambu Cloud:** sign in with your Bambu account (email code and 2-step verification are supported) and pick your printer from the list.
  - Your password is never stored. Only the session token and user ID are saved in the local database.
  - Cloud mode does not work while *LAN Only Mode* is enabled on the printer.
- **Simulation:** explore with a virtual printer and sample data.

Everything can be changed later under **Settings**.

## Configuration

All settings are made in the web UI. Environment variables (or a `.env` file, see [`.env.example`](.env.example)) are optional:

| Variable | Default | Purpose |
|---|---|---|
| `HOST` | `127.0.0.1` (`0.0.0.0` in Docker) | Address the server listens on |
| `PORT` | `8000` | HTTP port |
| `BAMBU_DATA_DIR` | `./data` (Windows installer: `%LOCALAPPDATA%\SpoolPulse\data`) | SQLite database and preview images |
| `SPOOLPULSE_HOME` | project folder (Windows installer: `%LOCALAPPDATA%\SpoolPulse`) | Folder for `.env`, `data/` and, with the installer, `logs/` |
| `BAMBU_TIMEZONE` | system time zone | Time zone for the UI and monthly statistics |
| `NO_BROWSER` | – | Set to `1` to not open a browser tab on start |
| `BAMBU_PRINTER_IP`, `BAMBU_SERIAL`, `BAMBU_ACCESS_CODE` | – | Fallback printer credentials |

> ⚠️ The app has **no login of its own**. Keep it on `127.0.0.1` or a trusted home network. Do not expose port 8000 to the internet.

## How it works

1. **MQTT (TLS, port 8883)** delivers live status reports from the printer: progress, temperatures, AMS trays and the active print.
2. When a print starts, the matching sliced **`.3mf`** is downloaded over **implicit FTPS (port 990)**, or taken from the Bambu Cloud task. Its `slice_info.config` gives the exact grams per filament and the plate preview.
3. Each filament is mapped to the AMS slot that printed it, using the printer's `ams_mapping`, and from there to the spool in your inventory.
4. When the print finishes or fails, the grams are subtracted from each spool and the job is added to history.

For more detail (data pipeline, state machine, IP discovery) see the Turkish documentation in [docs/README.tr.md](docs/README.tr.md).

## Development

```bash
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
pytest -q                            # run the test suite
python run.py                        # or: uvicorn --factory app.main:create_app --reload
```

Project layout:

```
app/            FastAPI app (api/ routes, services/ printer logic, static/ UI)
scripts/        maintenance scripts (brand assets from logo.png)
tests/          pytest suite (no printer or network needed)
macos/          optional macOS menu-bar app + LaunchAgent installer
windows/        Windows tray launcher, PyInstaller spec and Inno Setup installer
docs/           additional documentation
run.py          cross-platform launcher used by start.sh / start.bat / Docker
```

### Building the Windows installer

On Windows, with Python 3.9+ and [Inno Setup 6](https://jrsoftware.org/isdl.php):

```powershell
powershell -ExecutionPolicy Bypass -File windows\build-installer.ps1 -InstallDeps
```

This makes `build\windows\SpoolPulse.ico` from `logo.png`, then `dist\SpoolPulse\SpoolPulse.exe` (PyInstaller, no console window), then `dist\SpoolPulse-Setup.exe`.
The [Build Windows installer](.github/workflows/build-windows.yml) GitHub Actions workflow does the same. You can run it by hand from the *Actions* tab and download the installer as a workflow artifact. Pushing a `v*` tag (e.g. `v1.2.0`) also attaches `SpoolPulse-Setup.exe` to that GitHub Release.

Translations live in [`app/static/i18n/en.json`](app/static/i18n/en.json). The Turkish UI text is the key, and the English text is the value. Pull requests for more languages are welcome.

## Backups

Use *Settings → Download SQLite Backup* (full database) or *Export JSON*. The Access Code and cloud token are masked in the JSON export.
The database file itself is `data/bambu_tracker.db` (Windows installer: `%LOCALAPPDATA%\SpoolPulse\data\bambu_tracker.db`). The file name is kept from the project's earlier name, so existing installs keep their data.

## Branding

`logo.png` is the master logo. After replacing it, run `python scripts/make_brand_assets.py`. The script regenerates the web favicons, the apple-touch-icon and `macos/AppIcon-1024.png`. `macos/build-app.sh` then turns that icon into an `.icns` file with `sips` and `iconutil`.

## Disclaimer & license

**Unofficial community project. Not affiliated with, endorsed by, or sponsored by Bambu Lab.** Printer communication is based on community reverse engineering; use at your own risk.

Released under the [MIT License](LICENSE).
