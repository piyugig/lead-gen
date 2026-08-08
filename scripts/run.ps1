<#
.SYNOPSIS
    Start the backend.

.DESCRIPTION
    Runs the FastAPI application using the configuration in config/*.yaml and
    .env. Host, port and auto-reload all come from the configuration; nothing is
    hardcoded here.

.PARAMETER Environment
    Overrides app.environment for this run (development | production | test).

.EXAMPLE
    .\scripts\run.ps1
    .\scripts\run.ps1 -Environment production
#>
[CmdletBinding()]
param(
    [ValidateSet('development', 'production', 'test')]
    [string]$Environment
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
Write-Host '  Starting the Lead Generator backend...' -ForegroundColor Cyan
Write-Host '  Press Ctrl+C to stop.' -ForegroundColor DarkGray
Write-Host ''

# Run from backend/ so that "app" is importable, and let app.main:run read the
# host, port and reload flag from the configuration layers.
Push-Location (Join-Path $ProjectRoot 'backend')
try {
    & $VenvPython -m app.main
} finally {
    Pop-Location
}
