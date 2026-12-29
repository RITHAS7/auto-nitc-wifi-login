# Run-Tests.ps1 - standalone unit tests for NitcWifi.Core.psm1
# Windows PowerShell 5.1, no Pester, ASCII only.

$ErrorActionPreference = 'Stop'

$script:TestDir = $PSScriptRoot
$script:HelperPath = Join-Path $script:TestDir 'Test-Helpers.ps1'
if (-not (Test-Path -LiteralPath $script:HelperPath)) {
    Write-Host ("ERROR: Test helpers not found: " + $script:HelperPath)
    exit 1
}
. $script:HelperPath

# ---------------------------------------------------------------------------
# Load the Core module
# ---------------------------------------------------------------------------
$script:CorePath = Join-Path (Split-Path -Parent $PSScriptRoot) 'NitcWifi.Core.psm1'
if (-not (Test-Path -LiteralPath $script:CorePath)) {
    Write-Host ("ERROR: Core module not found: " + $script:CorePath)
    exit 1
}
try {
    Import-Module $script:CorePath -Force -ErrorAction Stop
} catch {
    Write-Host ("ERROR: Failed to import Core module: " + $_.Exception.Message)
    exit 1
}

# ---------------------------------------------------------------------------
# Run test suites
# ---------------------------------------------------------------------------
$script:SuiteFiles = @(
    'Test-ConfigHosts.ps1',
    'Test-PortalParsing.ps1',
    'Test-ProfileTaskXml.ps1',
    'Test-Credentials.ps1',
    'Test-Connectivity.ps1'
)
foreach ($script:SuiteFile in $script:SuiteFiles) {
    $script:SuitePath = Join-Path $script:TestDir $script:SuiteFile
    if (-not (Test-Path -LiteralPath $script:SuitePath)) {
        Write-Host ("ERROR: Test suite not found: " + $script:SuitePath)
        exit 1
    }
    . $script:SuitePath
}

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
Write-Host ''
Write-Host ("Passed: " + $script:Passed + "  Failed: " + $script:Failed)
if ($script:Failed -gt 0) {
    Write-Host 'Failures:'
    foreach ($failure in $script:Failures) {
        Write-Host ("  - " + $failure)
    }
    exit 1
}
Write-Host 'All unit tests passed.'
exit 0
