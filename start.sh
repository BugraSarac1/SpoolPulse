#!/usr/bin/env bash
# SpoolPulse — macOS / Linux one-command start:  ./start.sh
# First run: creates .venv and installs requirements. Then starts the server and opens the browser.
#   PORT=8001 ./start.sh        other port
#   HOST=0.0.0.0 ./start.sh     reachable from other devices on your network (no login: trusted networks only)
#   NO_BROWSER=1 ./start.sh     do not open a browser
set -euo pipefail
cd "$(dirname "$0")"

PY=""
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    PY="$candidate"; break
  fi
done
if [ -z "$PY" ]; then
  echo "✗ Python 3.9+ was not found. Install it from https://www.python.org/downloads/ (Linux: sudo apt install python3 python3-venv)."
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "→ Creating virtual environment (.venv)…"
  "$PY" -m venv .venv || { echo "✗ Could not create .venv (Debian/Ubuntu: sudo apt install python3-venv)"; exit 1; }
  .venv/bin/python -m pip install -q --upgrade pip
  echo "→ Installing requirements…"
  .venv/bin/python -m pip install -q -r requirements.txt
  touch .venv/.requirements-installed
elif [ requirements.txt -nt .venv/.requirements-installed ] || [ ! -f .venv/.requirements-installed ]; then
  echo "→ Updating requirements…"
  .venv/bin/python -m pip install -q -r requirements.txt && touch .venv/.requirements-installed
fi

exec .venv/bin/python run.py
