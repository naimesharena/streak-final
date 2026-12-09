@echo off
setlocal EnableExtensions EnableDelayedExpansion
title Streak.tech offline archive
cd /d "%~dp0"

echo ============================================================
echo   Streak.tech - offline archive builder (Windows)
echo ============================================================
echo.

where py >nul 2>nul
if %errorlevel%==0 (set "PY=py -3") else (set "PY=python")

%PY% --version >nul 2>nul
if errorlevel 1 (
  echo [X] Python 3 was not found.
  echo     Install it from https://www.python.org/downloads/windows/
  echo     During setup tick "Add python.exe to PATH", then run this file again.
  echo.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] Creating a private Python environment in .venv ...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo [X] Could not create the environment.
    pause
    exit /b 1
  )
)

set "VPY=.venv\Scripts\python.exe"

echo [2/3] Installing the downloader (first run only, needs internet) ...
"%VPY%" -m pip install --disable-pip-version-check --quiet --upgrade pip
"%VPY%" -m pip install --disable-pip-version-check --quiet -e .
if errorlevel 1 (
  echo [X] pip install failed. Check your internet connection or proxy.
  pause
  exit /b 1
)

if not exist ".browser-installed" (
  echo [3/3] Downloading the Chromium browser for the login step ...
  "%VPY%" -m playwright install chromium
  if errorlevel 1 (
    echo [!] Could not download Chromium. The tool will use Google Chrome or Edge
    echo     if either is installed on this PC.
  )
  echo done> ".browser-installed"
)

echo.
echo All set. Opening the menu ...
echo.
"%VPY%" -m streak_saver menu
echo.
pause
