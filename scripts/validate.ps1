<#
.SYNOPSIS
    Validate the Google Maps scraping framework against real-world behaviour.

.DESCRIPTION
    Runs docs/VALIDATION-PLAN.md via backend/tools/validate_scraper.py. Offline
    checks run by default; -Live drives one real Google Maps query (authorized
    testing only). Exits non-zero if any correctness check fails.

.PARAMETER Live
    Also run one real Google Maps search.

.PARAMETER Headful
    Show the browser window (only meaningful with -Live).

.PARAMETER Query
    One or more live search terms (default: "dentist in Jaipur"). Pass several to
    validate multiple business categories in one run, e.g.
    -Query "dentist in Jaipur","cafe in Mumbai".

.PARAMETER MaxResults
    The live result cap per query (default: 40).

.PARAMETER Only
    Comma-separated area keys to run (e.g. "stealth,blocking,lifecycle").

.PARAMETER Report
    Path to write a markdown live-validation report (only meaningful with -Live).

.PARAMETER Verbose
    Print per-check metrics.

.EXAMPLE
    .\scripts\validate.ps1
    .\scripts\validate.ps1 -Live -Query "cafe in Mumbai" -MaxResults 30
    .\scripts\validate.ps1 -Live -Query "dentist in Jaipur","plumber in Delhi" -Report report.md
    .\scripts\validate.ps1 -Only stealth,blocking
#>
[CmdletBinding()]
param(
    [switch]$Live,
    [switch]$Headful,
    [string[]]$Query = @("dentist in Jaipur"),
    [int]$MaxResults = 40,
    [string]$Only = "",
    [string]$Report = "",
    [switch]$ShowMetrics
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

$ToolArgs = @('-m', 'tools.validate_scraper')
if ($Live)        { $ToolArgs += '--live' }
if ($Headful)     { $ToolArgs += '--headful' }
if ($ShowMetrics) { $ToolArgs += '--verbose' }
foreach ($Term in $Query) {
    if ($Term) { $ToolArgs += @('--query', $Term) }
}
if ($MaxResults)  { $ToolArgs += @('--max-results', "$MaxResults") }
if ($Only)        { $ToolArgs += @('--only', $Only) }
if ($Report)      { $ToolArgs += @('--report', $Report) }

Push-Location (Join-Path $ProjectRoot 'backend')
try {
    & $VenvPython @ToolArgs
    $ExitCode = $LASTEXITCODE
} finally {
    Pop-Location
}

exit $ExitCode
