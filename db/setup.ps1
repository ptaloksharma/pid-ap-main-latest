# db/setup.ps1 — run from the project root
# Usage: powershell -ExecutionPolicy Bypass -File db\setup.ps1

$ErrorActionPreference = "Stop"
$Root = Split-Path $PSScriptRoot -Parent
Set-Location $Root

Write-Host "=== AP Studio - Database Setup ===" -ForegroundColor Cyan

Write-Host ""
Write-Host "Step 1: Running migrations..." -ForegroundColor Yellow
python db\migrate.py
if ($LASTEXITCODE -ne 0) {
    Write-Host "Migration failed. Aborting." -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host "Step 2: Seeding users..." -ForegroundColor Yellow
python db\seed_users.py
if ($LASTEXITCODE -ne 0) {
    Write-Host "User seeding failed. Aborting." -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host "=== Setup complete. AP Studio database is ready. ===" -ForegroundColor Green

