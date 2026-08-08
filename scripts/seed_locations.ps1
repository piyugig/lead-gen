<#
.SYNOPSIS
    Load the India Post pincode/area catalogue into the database.

.DESCRIPTION
    Applies migrations (so the `locations` table exists) and then seeds it from the
    bundled `seeds/india_pincodes.csv.gz`. Idempotent: it skips when the table is
    already populated. Pass -Force to wipe and reload.

    Runs from the PROJECT ROOT so it targets the same SQLite file the server uses
    (relative sqlite paths resolve against the working directory).

.EXAMPLE
    .\scripts\seed_locations.ps1
    .\scripts\seed_locations.ps1 -Force
#>
[CmdletBinding()]
param(
    [switch]$Force
)

$ErrorActionPreference = 'Stop'

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'

if (-not (Test-Path $VenvPython)) {
    Write-Host ''
    Write-Host '  The virtual environment is missing. Run .\scripts\setup.ps1 first.' -ForegroundColor Red
    Write-Host ''
    exit 1
}

Write-Host ''
Write-Host '  Seeding the pincode/area catalogue...' -ForegroundColor Cyan
Write-Host ''

Push-Location $ProjectRoot
try {
    $env:PYTHONPATH = 'backend'
    if ($Force) {
        & $VenvPython -m app.infrastructure.db.seed_locations --force
    } else {
        & $VenvPython -m app.infrastructure.db.seed_locations
    }
} finally {
    Pop-Location
}
