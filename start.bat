@echo off
REM SpoolPulse - Windows: double-click to start.
REM First run: creates .venv and installs requirements. Then starts the server and opens
REM http://127.0.0.1:8000 in your browser. Close this window (or press Ctrl+C) to stop.
setlocal
cd /d "%~dp0"
chcp 65001 >nul

set "PY="
where py >nul 2>nul && py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && python -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo Python 3.9+ was not found.
  echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment ^(.venv^)...
  %PY% -m venv .venv || goto :fail
  ".venv\Scripts\python.exe" -m pip install -q --upgrade pip
  echo Installing requirements...
  ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt || goto :fail
  type nul > ".venv\.requirements-installed"
) else (
  ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt >nul 2>nul
)

".venv\Scripts\python.exe" run.py
if errorlevel 1 pause
exit /b 0

:fail
echo Setup failed. See the messages above.
pause
exit /b 1
