@echo off
setlocal EnableExtensions
title Streak.tech offline archive
cd /d "%~dp0"

echo ============================================================
echo   Streak.tech - offline archive builder
echo   (one file: streak_saver.py   opener: viewer.py)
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
  echo [1/2] Creating a private Python environment in .venv ...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo [X] Could not create the environment.
    pause
    exit /b 1
  )
)

set "VPY=.venv\Scripts\python.exe"

if not exist ".browser-installed" (
  echo [2/2] Installing the optional browser (needed for the logged-in dashboard) ...
  "%VPY%" -m pip install --disable-pip-version-check --quiet --upgrade pip
  "%VPY%" -m pip install --disable-pip-version-check --quiet playwright
  if errorlevel 1 (
    echo [!] Could not install Playwright. The tool will still run with plain HTTP,
    echo     but pages behind the dashboard login will not render.
  ) else (
    "%VPY%" -m playwright install chromium
    if errorlevel 1 (
      echo [!] Could not download Chromium. Google Chrome or Edge will be used if installed.
    )
  )
  echo done> ".browser-installed"
)

echo.
echo Opening the menu ...
echo.
"%VPY%" streak_saver.py
echo.
pause
