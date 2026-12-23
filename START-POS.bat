@echo off
setlocal
title Page and Parcel POS
cd /d "%~dp0"

rem If the register is already open, just show it instead of starting a
rem second copy and colliding on port 8765.
curl --silent --fail --max-time 1 http://127.0.0.1:8765/health >nul 2>nul
if not errorlevel 1 (
  echo Page and Parcel POS is already running.
  echo Opening it in your browser...
  start "" "http://127.0.0.1:8765"
  exit /b 0
)

set "PYTHON_CMD="
py -3 --version >nul 2>nul
if not errorlevel 1 set "PYTHON_CMD=py -3"

if not defined PYTHON_CMD (
  python --version >nul 2>nul
  if not errorlevel 1 set "PYTHON_CMD=python"
)

if not defined PYTHON_CMD (
  echo.
  echo Python 3 was not found on this computer.
  echo.
  echo Install Python 3.10 or newer from:
  echo https://www.python.org/downloads/windows/
  echo.
  echo During installation, tick "Add python.exe to PATH".
  echo Then double-click START-POS.bat again.
  echo.
  pause
  exit /b 1
)

echo Starting Page and Parcel POS...
echo Your browser should open automatically.
echo Keep this window open while using the register.
echo Press Ctrl+C in this window to stop the POS.
echo.

%PYTHON_CMD% app.py --open

echo.
echo The POS has stopped.
pause
