# Run the whole download with default settings, then open the archive.
# Double-click, or right-click -> "Run with PowerShell".
$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Run START-HERE-Windows.bat first (it sets everything up)." -ForegroundColor Yellow
    Read-Host "Press Enter to close"
    exit 1
}

Write-Host "Step 1 of 3: log in. A browser window opens - sign in to streak.tech." -ForegroundColor Cyan
& $python streak_saver.py login

Write-Host ""
Write-Host "Step 2 of 3: downloading every page (menus, submenus, dashboard)." -ForegroundColor Cyan
Write-Host "Keep this window open. Press Ctrl+C to stop - resume later with option 5." -ForegroundColor DarkGray
& $python streak_saver.py crawl --out streak-site --zip

Write-Host ""
Write-Host "Step 3 of 3: checking that every saved link resolves..." -ForegroundColor Cyan
& $python streak_saver.py verify --out streak-site

Write-Host ""
Write-Host "Opening the archive. Close the console window when you are done." -ForegroundColor Green
& $python viewer.py --out streak-site
