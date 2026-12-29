# One-line bootstrap installer for NITC WiFi Auto Login on Windows.
#
# From a clone, run:
#   .\install.ps1
#
# From GitHub, run in PowerShell:
#   irm https://raw.githubusercontent.com/RITHAS7/auto-nitc-wifi-login/main/windows/install.ps1 | iex
#
# From Command Prompt or the Run dialog, run:
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "irm https://raw.githubusercontent.com/RITHAS7/auto-nitc-wifi-login/main/windows/install.ps1 | iex"
#
# No administrator rights are needed. The installer prompts for credentials.

$ErrorActionPreference = 'Stop'

$sourceDir = $null
if (-not [string]::IsNullOrWhiteSpace($PSScriptRoot)) {
    $localInstaller = Join-Path $PSScriptRoot 'Install-NitcWifi.ps1'
    if (Test-Path -LiteralPath $localInstaller -PathType Leaf) {
        $sourceDir = $PSScriptRoot
    }
}

$tempDir = $null
try {
    if ($null -eq $sourceDir) {
        $archiveUrl = $env:NITC_WIFI_ARCHIVE_URL
        if ([string]::IsNullOrWhiteSpace($archiveUrl)) {
            $archiveUrl = 'https://github.com/RITHAS7/auto-nitc-wifi-login/archive/refs/heads/main.zip'
        }
        $tempDir = Join-Path ([System.IO.Path]::GetTempPath()) ('nitc-wifi-install-' + [Guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $tempDir -Force | Out-Null
        $archivePath = Join-Path $tempDir 'repo.zip'
        Write-Host 'Downloading NITC WiFi Auto Login from GitHub...'
        try {
            [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12
        } catch {
        }
        $previousProgress = $ProgressPreference
        $ProgressPreference = 'SilentlyContinue'
        try {
            Invoke-WebRequest -Uri $archiveUrl -OutFile $archivePath -UseBasicParsing
        } finally {
            $ProgressPreference = $previousProgress
        }
        Expand-Archive -LiteralPath $archivePath -DestinationPath $tempDir -Force
        $installer = Get-ChildItem -LiteralPath $tempDir -Recurse -File -Filter 'Install-NitcWifi.ps1' |
            Where-Object { $_.Directory.Name -eq 'windows' } |
            Select-Object -First 1
        if ($null -eq $installer) {
            throw 'The downloaded archive does not contain windows\Install-NitcWifi.ps1.'
        }
        $sourceDir = $installer.DirectoryName
    }

    $installerPath = Join-Path $sourceDir 'Install-NitcWifi.ps1'
    if (-not (Test-Path -LiteralPath $installerPath -PathType Leaf)) {
        throw ('Install-NitcWifi.ps1 not found: ' + $installerPath)
    }
    $winPs = Join-Path $PSHOME 'powershell.exe'
    if (-not (Test-Path -LiteralPath $winPs -PathType Leaf)) {
        $winPs = 'powershell.exe'
    }
    & $winPs -NoProfile -ExecutionPolicy Bypass -File $installerPath @args
    $childExit = $LASTEXITCODE
    if ($childExit -ne 0) {
        throw ('The installer exited with code ' + $childExit + '.')
    }
} finally {
    if ($null -ne $tempDir) {
        Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
