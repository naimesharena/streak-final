# Run the full download with default settings (login + crawl + zip).
# Double-click this file after START-HERE-Windows.bat has finished once.
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Run START-HERE-Windows.bat first (it sets everything up)." -ForegroundColor Yellow
    Read-Host "Press Enter to close"
    exit 1
}

Write-Host "Step 1 of 2: log in. A browser window opens - sign in to streak.tech." -ForegroundColor Cyan
& $python -m streak_saver login

Write-Host ""
Write-Host "Step 2 of 2: downloading every page. This can take a while." -ForegroundColor Cyan
Write-Host "You can close this window only after it says 'open this file'." -ForegroundColor DarkGray
& $python -m streak_saver crawl --out streak-site --zip

Write-Host ""
Write-Host "Checking the archive..." -ForegroundColor Cyan
& $python -m streak_saver verify --out streak-site

$index = Join-Path $PSScriptRoot "streak-site\index.html"
if (Test-Path $index) {
    Write-Host ""
    Write-Host "Done. Opening $index" -ForegroundColor Green
    Start-Process $index
} else {
    Write-Host "The archive folder was not created - read the messages above." -ForegroundColor Red
}
Read-Host "Press Enter to close"
