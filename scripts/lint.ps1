<#
.SYNOPSIS
    Lint, format-check and type-check the backend.

.DESCRIPTION
    Runs ruff (lint), ruff format (style) and mypy (strict types). This is the
    gate a change must pass before it is considered done.

.PARAMETER Fix
    Apply the fixes ruff can make automatically, and reformat the code.

.EXAMPLE
    .\scripts\lint.ps1
    .\scripts\lint.ps1 -Fix
#>
[CmdletBinding()]
param(
    [switch]$Fix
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

$Failures = @()

Push-Location (Join-Path $ProjectRoot 'backend')
try {
    Write-Host ''
    Write-Host '  [1/3] ruff (lint)' -ForegroundColor Cyan
    if ($Fix) {
        & $VenvPython -m ruff check . --fix
    } else {
        & $VenvPython -m ruff check .
    }
    if ($LASTEXITCODE -ne 0) { $Failures += 'ruff check' }

    Write-Host ''
    Write-Host '  [2/3] ruff (format)' -ForegroundColor Cyan
    if ($Fix) {
        & $VenvPython -m ruff format .
    } else {
        & $VenvPython -m ruff format . --check
    }
    if ($LASTEXITCODE -ne 0) { $Failures += 'ruff format' }

    Write-Host ''
    Write-Host '  [3/3] mypy (strict types)' -ForegroundColor Cyan
    & $VenvPython -m mypy
    if ($LASTEXITCODE -ne 0) { $Failures += 'mypy' }
} finally {
    Pop-Location
}

Write-Host ''
if ($Failures.Count -eq 0) {
    Write-Host '  Clean.' -ForegroundColor Green
    Write-Host ''
    exit 0
}

Write-Host "  Failed: $($Failures -join ', ')" -ForegroundColor Red
if (-not $Fix) {
    Write-Host '  Try:    .\scripts\lint.ps1 -Fix' -ForegroundColor Yellow
}
Write-Host ''
exit 1
