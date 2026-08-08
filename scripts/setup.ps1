<#
.SYNOPSIS
    One-time setup: create the virtual environment and install the backend.

.DESCRIPTION
    Verifies Python 3.13 is available, creates .venv at the project root,
    installs the backend in editable mode with its development extras, and
    seeds a .env file from .env.example if one does not exist.

    Safe to re-run: an existing virtual environment is reused, and an existing
    .env is never overwritten.

.EXAMPLE
    .\scripts\setup.ps1
#>
[CmdletBinding()]
param(
    # Recreate the virtual environment from scratch.
    [switch]$Force
)

$ErrorActionPreference = 'Stop'

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvPath    = Join-Path $ProjectRoot '.venv'
$VenvPython  = Join-Path $VenvPath 'Scripts\python.exe'
$BackendPath = Join-Path $ProjectRoot 'backend'

Write-Host ''
Write-Host '  Lead Generator - backend setup' -ForegroundColor Cyan
Write-Host '  ------------------------------' -ForegroundColor Cyan
Write-Host ''

# --- 1. Locate Python 3.13 ---------------------------------------------------
# The project targets 3.13 specifically: 3.14 wheels for the scraping stack
# (greenlet, playwright) are not reliably available yet, and 3.12 is the floor.
Write-Host '  [1/4] Locating Python 3.13...' -ForegroundColor White

$PythonExe = $null
try {
    $null = & py -3.13 --version 2>$null
    if ($LASTEXITCODE -eq 0) { $PythonExe = 'py -3.13' }
} catch {
    $PythonExe = $null
}

if (-not $PythonExe) {
    Write-Host ''
    Write-Host '  Python 3.13 was not found.' -ForegroundColor Red
    Write-Host ''
    Write-Host '  Install it, then re-run this script:' -ForegroundColor Yellow
    Write-Host '      winget install Python.Python.3.13'
    Write-Host ''
    Write-Host '  Or download it from https://www.python.org/downloads/'
    Write-Host ''
    Write-Host '  Versions currently installed on this machine:' -ForegroundColor Yellow
    & py -0p
    Write-Host ''
    exit 1
}

$Version = (& py -3.13 --version) -replace 'Python\s+', ''
Write-Host "        Found Python $Version" -ForegroundColor Green

# --- 2. Virtual environment --------------------------------------------------
Write-Host '  [2/4] Preparing the virtual environment...' -ForegroundColor White

if ($Force -and (Test-Path $VenvPath)) {
    Write-Host '        Removing the existing environment (-Force)...' -ForegroundColor Yellow
    Remove-Item -Recurse -Force $VenvPath
}

if (Test-Path $VenvPython) {
    Write-Host "        Reusing $VenvPath" -ForegroundColor Green
} else {
    & py -3.13 -m venv $VenvPath
    if ($LASTEXITCODE -ne 0) { throw 'Failed to create the virtual environment.' }
    Write-Host "        Created $VenvPath" -ForegroundColor Green
}

# --- 3. Dependencies ---------------------------------------------------------
Write-Host '  [3/4] Installing dependencies (this takes a minute)...' -ForegroundColor White

& $VenvPython -m pip install --upgrade pip --quiet
if ($LASTEXITCODE -ne 0) { throw 'Failed to upgrade pip.' }

& $VenvPython -m pip install --editable "$BackendPath[dev]" --quiet
if ($LASTEXITCODE -ne 0) { throw 'Failed to install the backend package.' }

Write-Host '        Backend installed in editable mode.' -ForegroundColor Green

# --- 4. Environment file -----------------------------------------------------
Write-Host '  [4/4] Checking the environment file...' -ForegroundColor White

$EnvFile     = Join-Path $ProjectRoot '.env'
$EnvExample  = Join-Path $ProjectRoot '.env.example'

if (Test-Path $EnvFile) {
    Write-Host '        .env already exists; leaving it untouched.' -ForegroundColor Green
} else {
    Copy-Item $EnvExample $EnvFile
    Write-Host '        Created .env from .env.example.' -ForegroundColor Green
}

Write-Host ''
Write-Host '  Setup complete.' -ForegroundColor Green
Write-Host ''
Write-Host '  Start the backend:   .\scripts\run.ps1' -ForegroundColor Cyan
Write-Host '  Run the tests:       .\scripts\test.ps1' -ForegroundColor Cyan
Write-Host ''
