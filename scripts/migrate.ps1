<#
.SYNOPSIS
    Apply database migrations.

.DESCRIPTION
    Upgrades the database to the latest Alembic revision. The application also
    does this automatically at startup for durable databases, so this script is
    for the times you want to migrate without booting the server -- provisioning
    a fresh machine, or applying a new revision during a deploy.

    The database URL is taken from the same configuration layers the app uses;
    nothing is hardcoded here.

.PARAMETER Environment
    Overrides app.environment for this run (development | production | test).

.PARAMETER Revision
    Target revision. Defaults to 'head' (the latest).

.EXAMPLE
    .\scripts\migrate.ps1
    .\scripts\migrate.ps1 -Environment production
    .\scripts\migrate.ps1 -Revision -1        # roll back one revision
#>
[CmdletBinding()]
param(
    [ValidateSet('development', 'production', 'test')]
    [string]$Environment,

    [string]$Revision = 'head'
)

$ErrorActionPreference = 'Stop'

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvPython  = Join-Path $ProjectRoot '.venv\Scripts\python.exe'

if (-not (Test-Path $VenvPython)) {
    Write-Host ''
    Write-Host '  The virtual environment is missing. Run .\scripts\setup.ps1 first.' -ForegroundColor Red
    Write-Host ''
    exit 1
}

if ($Environment) {
    $env:LG_APP__ENVIRONMENT = $Environment
    Write-Host "  Environment override: $Environment" -ForegroundColor Yellow
}

Write-Host ''
Write-Host "  Applying migrations (target: $Revision)..." -ForegroundColor Cyan
Write-Host ''

# Run from backend/ so that "app" is importable by Alembic's env.py.
Push-Location (Join-Path $ProjectRoot 'backend')
try {
    & $VenvPython -m alembic upgrade $Revision
} finally {
    Pop-Location
}

Write-Host ''
Write-Host '  Migrations applied.' -ForegroundColor Green
Write-Host ''
