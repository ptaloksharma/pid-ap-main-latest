# scripts/reset_data.ps1
# Truncates all AP Studio data tables in FK-safe order.
# Does NOT touch: users, schema/migration tables.
# Usage: .\scripts\reset_data.ps1

Set-StrictMode -Version Latest
$ErrorActionPreference = "Continue"

# ---------------------------------------------------------------------------
# Load .env from project root
# ---------------------------------------------------------------------------
$envFile = Resolve-Path (Join-Path (Join-Path $PSScriptRoot "..") ".env")

if (-not (Test-Path $envFile)) {
    Write-Error ".env not found at $envFile"
    exit 1
}

foreach ($line in Get-Content $envFile) {
    if ($line -match "^\s*#" -or $line.Trim() -eq "") { continue }
    if ($line -match "^([^=]+)=(.*)$") {
        Set-Item -Path "Env:$($Matches[1].Trim())" -Value $Matches[2].Trim()
    }
}

$DB_HOST = $env:DB_HOST
$DB_PORT = $env:DB_PORT
$DB_NAME = $env:DB_NAME
$DB_USER = $env:DB_USER
$env:PGPASSWORD = $env:DB_PASSWORD

# ---------------------------------------------------------------------------
# Locate psql — PATH first, then standard PostgreSQL install locations
# ---------------------------------------------------------------------------
$psqlCmd = Get-Command psql -ErrorAction SilentlyContinue
$psql = if ($psqlCmd) { $psqlCmd.Source } else { $null }
if (-not $psql) {
    $candidates = Get-ChildItem "C:\Program Files\PostgreSQL" -Filter "psql.exe" -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -notlike "*pgAdmin*" } |
        Sort-Object FullName -Descending |
        Select-Object -First 1
    if ($candidates) {
        $psql = $candidates.FullName
        Write-Host ("  psql found at: {0}" -f $psql)
    } else {
        Write-Error "psql not found. Add PostgreSQL\bin to your PATH or install PostgreSQL."
        exit 1
    }
}

# ---------------------------------------------------------------------------
# Tables to truncate in FK-safe order
# ---------------------------------------------------------------------------
$tables = @(
    "audit_log",
    "invoice_line_items",
    "invoice_status",
    "invoices",
    "ingestion_queue",
    "goods_receipt_items",
    "goods_receipts",
    "po_line_items",
    "purchase_orders",
    "vendors"
)

Write-Host ""
Write-Host "=================================================="
Write-Host "  piD AP -- Data Reset"
Write-Host ("  Database : {0} on {1}:{2}" -f $DB_NAME, $DB_HOST, $DB_PORT)
Write-Host "=================================================="
Write-Host ""
Write-Host "Truncating tables (users preserved)..."
Write-Host ""

$allClean = $true

foreach ($table in $tables) {
    $sql = "TRUNCATE TABLE $table RESTART IDENTITY CASCADE;"
    $result = & $psql -h $DB_HOST -p $DB_PORT -U $DB_USER -d $DB_NAME -c $sql
    if ($LASTEXITCODE -ne 0) {
        Write-Host ("  FAILED  {0}" -f $table) -ForegroundColor Red
        Write-Host ("          {0}" -f $result) -ForegroundColor Red
        $allClean = $false
    } else {
        Write-Host ("  OK      {0} truncated" -f $table) -ForegroundColor Green
    }
}

# ---------------------------------------------------------------------------
# Row-count verification
# ---------------------------------------------------------------------------
Write-Host ""
Write-Host "Verifying row counts..."
Write-Host ""

$allZero = $true

foreach ($table in $tables) {
    $count = (& $psql -h $DB_HOST -p $DB_PORT -U $DB_USER -d $DB_NAME -tAc "SELECT COUNT(*) FROM $table;").Trim()
    if ($count -eq "0") {
        Write-Host ("{0,-30} {1,6} rows" -f $table, $count) -ForegroundColor Green
    } else {
        Write-Host ("{0,-30} {1,6} rows  <-- NOT EMPTY" -f $table, $count) -ForegroundColor Red
        $allZero = $false
        $allClean = $false
    }
}

# ---------------------------------------------------------------------------
# Users sanity check
# ---------------------------------------------------------------------------
$userCount = (& $psql -h $DB_HOST -p $DB_PORT -U $DB_USER -d $DB_NAME -tAc "SELECT COUNT(*) FROM users;").Trim()
Write-Host ""
Write-Host ("{0,-30} {1,6} rows  (preserved, not touched)" -f "users", $userCount) -ForegroundColor Cyan

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
Write-Host ""
Write-Host "=================================================="
if ($allClean -and $allZero) {
    Write-Host "  RESET COMPLETE -- all data tables are empty." -ForegroundColor Green
} else {
    Write-Host "  RESET INCOMPLETE -- review errors above." -ForegroundColor Red
}
Write-Host "=================================================="
Write-Host ""

$env:PGPASSWORD = $null

if (-not $allClean) { exit 1 }
