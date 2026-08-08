<#
.SYNOPSIS
    Run the test suite.

.PARAMETER Coverage
    Also produce a coverage report (terminal summary plus htmlcov/).

.PARAMETER Unit
    Run only the unit tests.

.PARAMETER Integration
    Run only the integration tests.

.EXAMPLE
    .\scripts\test.ps1
    .\scripts\test.ps1 -Coverage
    .\scripts\test.ps1 -Unit
#>
[CmdletBinding()]
param(
    [switch]$Coverage,
    [switch]$Unit,
    [switch]$Integration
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

$PytestArgs = @('-m', 'pytest')

if ($Unit)        { $PytestArgs += @('-m', 'unit') }
if ($Integration) { $PytestArgs += @('-m', 'integration') }
if ($Coverage)    { $PytestArgs += @('--cov=app', '--cov-report=term-missing', '--cov-report=html') }

Write-Host ''
Write-Host '  Running the test suite...' -ForegroundColor Cyan
Write-Host ''

Push-Location (Join-Path $ProjectRoot 'backend')
try {
    & $VenvPython @PytestArgs
    $ExitCode = $LASTEXITCODE
} finally {
    Pop-Location
}

Write-Host ''
if ($ExitCode -eq 0) {
    Write-Host '  All tests passed.' -ForegroundColor Green
    if ($Coverage) {
        Write-Host "  Coverage report: $(Join-Path $ProjectRoot 'backend\htmlcov\index.html')" -ForegroundColor Cyan
    }
} else {
    Write-Host '  Tests failed.' -ForegroundColor Red
}
Write-Host ''

exit $ExitCode
