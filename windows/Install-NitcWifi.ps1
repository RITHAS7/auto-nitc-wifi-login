<#
.SYNOPSIS
Installs NITC WiFi Auto Login for the current user.

.DESCRIPTION
Creates an open-network Wi-Fi auto-connect profile for the configured SSID,
stores the portal credentials encrypted with Windows DPAPI (current user),
writes the configuration, registers a hidden per-user scheduled task and
optionally starts it once.

The installer creates the Wi-Fi auto-connect profile, stores credentials for
the current user and registers a hidden task that runs as the current user
without administrator privileges. Self-elevation is never attempted.

.PARAMETER Ssid
SSID of the network to log in to. Defaults to MBH2_WiFi.

.PARAMETER PortalUrl
Captive portal login URL. Its host must be an allowed NITC/private host.

.PARAMETER PollSeconds
How often the scheduled task checks the connection, in seconds. Defaults to 30.
Values below 60 must divide 60 (10, 12, 15, 20, or 30); larger values can be
any number of seconds up to 86400.

.PARAMETER Username
Portal username. If omitted, the installer prompts (or keeps existing saved
credentials when they are already present and -NonInteractive is used).

.PARAMETER Password
Portal password as a SecureString. If omitted, the installer prompts.

.PARAMETER NonInteractive
Never prompt. Requires -Username and -Password unless valid credentials are
already saved and neither parameter was supplied.

.PARAMETER SkipTaskStart
Register the scheduled task but do not start it immediately.

.EXAMPLE
.\Install-NitcWifi.ps1
.EXAMPLE
.\Install-NitcWifi.ps1 -Username nitcuser -Password (Read-Host -AsSecureString 'Password') -NonInteractive
#>
[CmdletBinding()]
param(
    [string]$Ssid = 'MBH2_WiFi',
    [string]$PortalUrl = 'http://172.20.28.1:8002/index.php?zone=hostelzone',
    [ValidateRange(10, 86400)]
    [int]$PollSeconds = 30,
    [string]$Username,
    [Security.SecureString]$Password,
    [switch]$NonInteractive,
    [switch]$SkipTaskStart
)

$ErrorActionPreference = 'Stop'

function ConvertFrom-SecureStringToPlainText {
    param([Parameter(Mandatory = $true)][Security.SecureString]$SecureString)
    $bstr = [IntPtr]::Zero
    try {
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecureString)
        return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    } finally {
        if ($bstr -ne [IntPtr]::Zero) {
            # ZeroFreeBSTR clears the unmanaged buffer before freeing it.
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
        }
    }
}

function Test-SecureStringEmpty {
    param([Security.SecureString]$SecureString)
    if ($null -eq $SecureString) { return $true }
    $plain = ConvertFrom-SecureStringToPlainText -SecureString $SecureString
    $isEmpty = [string]::IsNullOrEmpty($plain)
    $plain = $null
    return $isEmpty
}

function Invoke-Netsh {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = 'netsh.exe'
    $psi.Arguments = ($Arguments -join ' ')
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    try {
        $process = [System.Diagnostics.Process]::Start($psi)
    } catch {
        throw ("Could not run netsh.exe: " + $_.Exception.Message)
    }
    try {
        $stdout = $process.StandardOutput.ReadToEnd()
        $stderr = $process.StandardError.ReadToEnd()
        $process.WaitForExit()
        $code = $process.ExitCode
    } finally {
        $process.Dispose()
    }
    $text = (($stdout + "`r`n" + $stderr) -replace "`r`n", "`n").Trim()
    return [pscustomobject]@{ ExitCode = $code; Output = $text }
}

function Write-AsciiLineFile {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string[]]$Lines
    )
    $text = (($Lines -join "`r`n") + "`r`n")
    [System.IO.File]::WriteAllText($Path, $text, [System.Text.Encoding]::ASCII)
}

$exitCode = 0
$plainPassword = $null
$newPassword = $null
$utf8NoBom = New-Object System.Text.UTF8Encoding -ArgumentList $false

try {
    $sourceDir = $PSScriptRoot
    if ([string]::IsNullOrWhiteSpace($sourceDir)) {
        $sourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
    }

    Write-Host ''
    Write-Host 'NITC WiFi Auto Login - Installer' -ForegroundColor Cyan
    Write-Host ''

    # ------------------------------------------------------------------
    # Load the core module (from the repo, or from the install folder when
    # the installed copy of this installer is re-run).
    # ------------------------------------------------------------------
    $corePath = Join-Path $sourceDir 'NitcWifi.Core.psm1'
    if (-not (Test-Path -LiteralPath $corePath -PathType Leaf)) {
        throw ("Core module not found: " + $corePath)
    }
    Import-Module -Name $corePath -Force -ErrorAction Stop

    $requiredCommands = @(
        'Get-NitcWifiPaths',
        'Test-AllowedPortalHost',
        'New-NitcWifiProfileXml',
        'New-NitcWifiTaskXml',
        'Save-NitcWifiCredentials',
        'Read-NitcWifiCredentials'
    )
    foreach ($commandName in $requiredCommands) {
        if (-not (Get-Command -Name $commandName -ErrorAction SilentlyContinue)) {
            throw ("The core module is missing the required function '" + $commandName + "'.")
        }
    }

    $paths = Get-NitcWifiPaths
    $installDir = [string]$paths.InstallDir
    $taskName = [string]$paths.TaskName

    # Read any existing configuration so a credential-only re-run keeps the
    # settings that were not explicitly supplied on the command line.
    $existingConfig = $null
    if (Test-Path -LiteralPath $paths.ConfigPath -PathType Leaf) {
        try {
            $parsedConfig = Get-Content -LiteralPath $paths.ConfigPath -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
            if (($null -ne $parsedConfig) -and (-not ($parsedConfig -is [System.Array]))) {
                $existingConfig = $parsedConfig
            }
        } catch {
            $existingConfig = $null
        }
    }

    # Application files that are installed into the per-user folder. Tests,
    # logs and configuration are never copied from the repository.
    $appFiles = @(
        'NitcWifi.Core.psm1',
        'NitcWifi.ps1',
        'Status-NitcWifi.ps1',
        'Install-NitcWifi.ps1',
        'Uninstall-NitcWifi.ps1',
        'run-hidden.vbs'
    )
    foreach ($fileName in $appFiles) {
        $src = Join-Path $sourceDir $fileName
        $dst = Join-Path $installDir $fileName
        $srcFull = [System.IO.Path]::GetFullPath($src)
        $dstFull = [System.IO.Path]::GetFullPath($dst)
        $sameFile = [string]::Equals($srcFull, $dstFull, [System.StringComparison]::OrdinalIgnoreCase)
        if ((-not $sameFile) -and (-not (Test-Path -LiteralPath $src -PathType Leaf))) {
            throw ("Required application file is missing from the installer folder: " + $src)
        }
    }

    Write-Host ("Install directory: " + $installDir)

    # The scheduled task launches run-hidden.vbs through Windows Script Host.
    if (-not [string]::IsNullOrWhiteSpace($env:SystemRoot)) {
        $requiredWscript = Join-Path $env:SystemRoot 'System32\wscript.exe'
        if (-not (Test-Path -LiteralPath $requiredWscript -PathType Leaf)) {
            throw ('Windows Script Host was not found at ' + $requiredWscript + '. It is required to start the hidden background task. Enable the VBScript optional feature in Windows or use a Windows version that includes wscript.exe.')
        }
    }

    # Keep previously saved settings when the matching parameter was not
    # supplied on this re-run.
    $effectiveSsid = $Ssid
    $effectivePortalUrl = $PortalUrl
    $effectivePollSeconds = $PollSeconds
    $probeUrl = 'http://connectivitycheck.gstatic.com/generate_204'
    $probeIpUrl = 'http://1.1.1.1/'
    $existingProfileName = ''
    $existingProfileManaged = $true
    $previousActiveConnect = $false
    $previousHasConfig = ($null -ne $existingConfig)
    if ($null -ne $existingConfig) {
        $p = $existingConfig.PSObject.Properties['Ssid']
        if ((-not $PSBoundParameters.ContainsKey('Ssid')) -and ($null -ne $p) -and ($null -ne $p.Value) -and (-not [string]::IsNullOrWhiteSpace([string]$p.Value))) {
            $effectiveSsid = [string]$p.Value
        }
        $p = $existingConfig.PSObject.Properties['PortalUrl']
        if ((-not $PSBoundParameters.ContainsKey('PortalUrl')) -and ($null -ne $p) -and ($null -ne $p.Value) -and (-not [string]::IsNullOrWhiteSpace([string]$p.Value))) {
            $effectivePortalUrl = [string]$p.Value
        }
        $loadedPollSeconds = $false
        $p = $existingConfig.PSObject.Properties['PollSeconds']
        if ((-not $PSBoundParameters.ContainsKey('PollSeconds')) -and ($null -ne $p) -and ($null -ne $p.Value)) {
            $parsedPoll = 0
            if ([int]::TryParse([string]$p.Value, [ref]$parsedPoll) -and $parsedPoll -ge 10 -and $parsedPoll -le 86400) {
                $effectivePollSeconds = $parsedPoll
                $loadedPollSeconds = $true
            }
        }
        $p = $existingConfig.PSObject.Properties['PollMinutes']
        if ((-not $PSBoundParameters.ContainsKey('PollSeconds')) -and (-not $loadedPollSeconds) -and ($null -ne $p) -and ($null -ne $p.Value)) {
            $parsedPollMinutes = 0
            if ([int]::TryParse([string]$p.Value, [ref]$parsedPollMinutes) -and $parsedPollMinutes -ge 1 -and $parsedPollMinutes -le 1440) {
                # The old default was 2 minutes; migrate it to the new
                # 30-second default. Preserve deliberately customized values.
                if ($parsedPollMinutes -eq 2) {
                    $effectivePollSeconds = 30
                } else {
                    $effectivePollSeconds = $parsedPollMinutes * 60
                }
            }
        }
        $p = $existingConfig.PSObject.Properties['ProbeUrl']
        if (($null -ne $p) -and ($null -ne $p.Value) -and (-not [string]::IsNullOrWhiteSpace([string]$p.Value))) {
            $probeUrl = [string]$p.Value
        }
        $p = $existingConfig.PSObject.Properties['ProbeIpUrl']
        if (($null -ne $p) -and ($null -ne $p.Value) -and (-not [string]::IsNullOrWhiteSpace([string]$p.Value))) {
            $probeIpUrl = [string]$p.Value
        }
        $p = $existingConfig.PSObject.Properties['ProfileName']
        if (($null -ne $p) -and ($null -ne $p.Value) -and (-not [string]::IsNullOrWhiteSpace([string]$p.Value))) {
            $existingProfileName = ([string]$p.Value).Trim()
        }
        $p = $existingConfig.PSObject.Properties['ProfileManagedByApp']
        if (($null -ne $p) -and ($null -ne $p.Value)) {
            if (($p.Value -is [bool]) -and (-not $p.Value)) { $existingProfileManaged = $false }
            elseif ([string]$p.Value -ieq 'false') { $existingProfileManaged = $false }
        }
        $p = $existingConfig.PSObject.Properties['ActiveConnect']
        if ($null -ne $p -and $null -ne $p.Value) {
            if (($p.Value -is [bool]) -and $p.Value) { $previousActiveConnect = $true }
            elseif ([string]$p.Value -ieq 'true') { $previousActiveConnect = $true }
        }
    }

    if ($previousHasConfig -and $previousActiveConnect) {
        Write-Host 'Note: removing legacy elevated task settings from an earlier version; the task will run as the current user without administrator rights.' -ForegroundColor Yellow
    }

    Write-Host ''

    # ------------------------------------------------------------------
    # Validate inputs before changing anything.
    # ------------------------------------------------------------------
    if ([string]::IsNullOrWhiteSpace($effectiveSsid)) {
        throw 'SSID must not be empty.'
    }
    if ($effectiveSsid.Contains('"')) {
        throw 'SSID must not contain double-quote characters.'
    }
    if ($effectiveSsid -match "[`r`n]") {
        throw 'SSID must not contain line breaks.'
    }
    if ($effectiveSsid.IndexOfAny([char[]]@('*', '?')) -ge 0) {
        throw 'SSID must not contain wildcard characters (* or ?).'
    }

    $portalUri = $null
    try {
        $portalUri = [Uri]$effectivePortalUrl
    } catch {
        throw ("PortalUrl is not a valid absolute URL: " + $effectivePortalUrl)
    }
    if ($null -eq $portalUri) {
        throw ("PortalUrl is not a valid absolute URL: " + $effectivePortalUrl)
    }
    if (($portalUri.Scheme -ne 'http') -and ($portalUri.Scheme -ne 'https')) {
        throw ("PortalUrl must use http or https: " + $effectivePortalUrl)
    }
    if (-not (Test-AllowedPortalHost -HostName $portalUri.Host)) {
        throw ("PortalUrl host '" + $portalUri.Host + "' is not an allowed NITC or private network host. Use the default NITC portal URL.")
    }
    if ($effectivePollSeconds -lt 60 -and ((60 % $effectivePollSeconds) -ne 0)) {
        throw 'PollSeconds below 60 must divide 60 (10, 12, 15, 20, or 30).'
    }

    # ------------------------------------------------------------------
    # Credentials: keep existing (default) or replace.
    # ------------------------------------------------------------------
    $configExists = Test-Path -LiteralPath $paths.ConfigPath -PathType Leaf
    $credentialExists = Test-Path -LiteralPath $paths.CredentialPath -PathType Leaf
    $hasExisting = ($configExists -and $credentialExists)
    $usernameSupplied = -not [string]::IsNullOrEmpty($Username)
    $passwordSupplied = ($null -ne $Password)
    $saveCredentials = $true
    $newUsername = $null
    $existingUsername = $null
    $existingReadable = $false
    $existingReadError = $null

    if ($hasExisting) {
        try {
            $existingCreds = Read-NitcWifiCredentials -Path $paths.CredentialPath
            if (($null -ne $existingCreds) -and (-not [string]::IsNullOrWhiteSpace([string]$existingCreds.Username))) {
                $existingUsername = [string]$existingCreds.Username
            }
            $existingReadable = $true
        } catch {
            $existingReadError = ($_.Exception.Message -replace '\s+', ' ')
        }
        $existingCreds = $null
    }

    if ($hasExisting -and (-not $usernameSupplied) -and (-not $passwordSupplied)) {
        if ($existingReadable) {
            if ($existingUsername) {
                Write-Host ("Existing installation found for user '" + $existingUsername + "'.")
            } else {
                Write-Host 'Existing installation found with saved credentials.'
            }
        } else {
            Write-Host ("Existing installation found, but the saved credentials could not be read: " + $existingReadError) -ForegroundColor Yellow
        }

        $keepExisting = $false
        if ($existingReadable) {
            if ($NonInteractive) {
                $keepExisting = $true
                Write-Host 'Keeping existing saved credentials (non-interactive mode).'
            } else {
                $answer = Read-Host 'Keep existing saved credentials? [Y/n]'
                if ([string]::IsNullOrWhiteSpace($answer)) {
                    $keepExisting = $true
                } elseif ($answer.Trim().ToLowerInvariant().StartsWith('n')) {
                    $keepExisting = $false
                } else {
                    $keepExisting = $true
                }
            }
        }

        if ($keepExisting) {
            $saveCredentials = $false
        } elseif ($NonInteractive) {
            throw 'The saved credentials could not be read and -NonInteractive was specified. Re-run with -Username and -Password.'
        }
    }

    if ($saveCredentials) {
        if ($usernameSupplied) {
            $newUsername = $Username
        } elseif ($NonInteractive) {
            throw 'Username is required in non-interactive mode. Re-run with -Username and -Password.'
        } else {
            if ($existingUsername) {
                $userPrompt = "NITC WiFi username (previous: " + $existingUsername + ")"
            } else {
                $userPrompt = 'NITC WiFi username'
            }
            $entered = ''
            while ([string]::IsNullOrWhiteSpace($entered)) {
                $entered = [string](Read-Host $userPrompt)
            }
            $newUsername = $entered
        }
        if ([string]::IsNullOrWhiteSpace($newUsername)) {
            throw 'Username must not be empty.'
        }
        $newUsername = $newUsername.Trim()

        if ($passwordSupplied) {
            $newPassword = $Password
        } elseif ($NonInteractive) {
            throw 'Password is required in non-interactive mode. Re-run with -Username and -Password.'
        } else {
            do {
                $newPassword = Read-Host 'NITC WiFi password (input is hidden)' -AsSecureString
            } while (Test-SecureStringEmpty -SecureString $newPassword)
        }
        if (Test-SecureStringEmpty -SecureString $newPassword) {
            throw 'Password must not be empty.'
        }
        Write-Host ("New credentials will be saved for user '" + $newUsername + "'.")
        Write-Host ''
    }

    # ------------------------------------------------------------------
    # Wi-Fi auto-connect profile (open network, auto connection).
    #
    # The profile is always named after the SSID. If Windows already has a
    # profile with that name for the same network (for example an all-user
    # profile), reuse it instead of creating a second profile with an alias.
    # ------------------------------------------------------------------
    $installDirExistedBefore = Test-Path -LiteralPath $installDir -PathType Container
    if (-not (Test-Path -LiteralPath $installDir -PathType Container)) {
        New-Item -ItemType Directory -Path $installDir -Force | Out-Null
    }

    $profilePath = Join-Path $installDir 'wifi-profile.xml'
    $profileName = $effectiveSsid
    $profileManaged = $true
    $profileExistedBefore = $false
    $profileXml = (@(New-NitcWifiProfileXml -Ssid $effectiveSsid -ProfileName $profileName) -join "`n")
    [System.IO.File]::WriteAllText($profilePath, $profileXml, $utf8NoBom)
    $addArgs = @('wlan', 'add', 'profile', ('filename="' + $profilePath + '"'), 'user=current')
    $addResult = Invoke-Netsh -Arguments $addArgs
    if ($addResult.ExitCode -eq 0) {
        Write-Host ("Added Wi-Fi auto-connect profile for '" + $effectiveSsid + "'.")
    } elseif ($addResult.Output -match '(?i)already exists') {
        $showResult = Invoke-Netsh -Arguments @('wlan', 'show', 'profile', ('name="' + $profileName + '"'))
        $existingSsid = ''
        if ($showResult.ExitCode -eq 0) {
            $ssidMatch = [regex]::Match([string]$showResult.Output, '(?im)^\s*SSID name\s*:\s*"?([^"\r\n]+)"?\s*$')
            if ($ssidMatch.Success) {
                $existingSsid = $ssidMatch.Groups[1].Value.Trim()
            }
        }
        if (-not [string]::IsNullOrWhiteSpace($existingSsid) -and [string]::Equals($existingSsid, $effectiveSsid, [System.StringComparison]::Ordinal)) {
            $profileExistedBefore = $true
            Write-Host ("Using existing Wi-Fi profile '" + $profileName + "' for network '" + $effectiveSsid + "'.")
            $autoResult = Invoke-Netsh -Arguments @('wlan', 'set', 'profileparameter', ('name="' + $profileName + '"'), 'connectionmode=auto')
            if ($autoResult.ExitCode -ne 0) {
                Write-Host ("Warning: could not enable automatic connection on existing profile '" + $profileName + "': " + $autoResult.Output) -ForegroundColor Yellow
            }
        } else {
            if (-not $installDirExistedBefore) {
                Remove-Item -LiteralPath $installDir -Recurse -Force -ErrorAction SilentlyContinue
            }
            throw ("A Wi-Fi profile named '" + $profileName + "' already exists for a different network. Rename or remove that profile and run the installer again; this app will not create a different profile name.")
        }
    } else {
        if (-not $installDirExistedBefore) {
            Remove-Item -LiteralPath $installDir -Recurse -Force -ErrorAction SilentlyContinue
        }
        throw ("Failed to add the Wi-Fi profile for '" + $effectiveSsid + "' (netsh exit code " + $addResult.ExitCode + "): " + $addResult.Output)
    }

    if ($profileExistedBefore) {
        if ($previousHasConfig -and [string]::Equals($existingProfileName, $profileName, [System.StringComparison]::OrdinalIgnoreCase)) {
            $profileManaged = $existingProfileManaged
        } else {
            $profileManaged = $false
        }
    } else {
        $profileManaged = $true
    }

    # Remove the old fallback profile created by earlier versions, but only
    # when it belongs to the current user and was created by this app.
    $legacyFallbackName = 'NitcWifi-' + $effectiveSsid
    if ($legacyFallbackName.Length -gt 32) { $legacyFallbackName = $legacyFallbackName.Substring(0, 32) }
    if ($previousHasConfig -and $existingProfileManaged -and (-not [string]::Equals($existingProfileName, $profileName, [System.StringComparison]::OrdinalIgnoreCase)) -and [string]::Equals($existingProfileName, $legacyFallbackName, [System.StringComparison]::OrdinalIgnoreCase)) {
        try {
            $legacyShow = Invoke-Netsh -Arguments @('wlan', 'show', 'profile', ('name="' + $existingProfileName + '"'))
            if (($legacyShow.ExitCode -eq 0) -and ($legacyShow.Output -match '(?i)Applied:\s*Current User Profile')) {
                $legacyDelete = Invoke-Netsh -Arguments @('wlan', 'delete', 'profile', ('name="' + $existingProfileName + '"'))
                if ($legacyDelete.ExitCode -eq 0) {
                    Write-Host ("Removed legacy Wi-Fi profile '" + $existingProfileName + "'.")
                } else {
                    Write-Host ("Warning: could not remove legacy Wi-Fi profile '" + $existingProfileName + "': " + $legacyDelete.Output) -ForegroundColor Yellow
                }
            }
        } catch {
            Write-Host ("Warning: could not remove legacy Wi-Fi profile '" + $existingProfileName + "': " + ($_.Exception.Message -replace '\s+', ' ')) -ForegroundColor Yellow
        }
    }

    # Prefer the configured network over other saved networks when possible.
    # This is best-effort only; failure here is not fatal.
    $adapter = $null
    try {
        if (Get-Command -Name 'Get-WifiAdapter' -ErrorAction SilentlyContinue) {
            $adapter = Get-WifiAdapter
        }
    } catch {
        $adapter = $null
    }
    if (($null -ne $adapter) -and (-not [string]::IsNullOrWhiteSpace([string]$adapter.Name))) {
        try {
            $interfaceName = [string]$adapter.Name
            $orderArgs = @('wlan', 'set', 'profileorder', ('name="' + $profileName + '"'), ('interface="' + $interfaceName + '"'), 'priority=1')
            $orderResult = Invoke-Netsh -Arguments $orderArgs
            if ($orderResult.ExitCode -eq 0) {
                Write-Host ("Set Wi-Fi profile priority on adapter '" + $interfaceName + "'.")
            } else {
                Write-Host ("Warning: could not set the Wi-Fi profile priority on adapter '" + $interfaceName + "': " + $orderResult.Output) -ForegroundColor Yellow
            }
        } catch {
            Write-Host ("Warning: could not set the Wi-Fi profile priority: " + $_.Exception.Message) -ForegroundColor Yellow
        }
    } else {
        Write-Host 'No Wi-Fi adapter detected; skipped setting the profile priority.'
    }

    # ------------------------------------------------------------------
    # Write configuration.
    # ------------------------------------------------------------------
    $config = [ordered]@{
        Version              = 1
        Ssid                 = $effectiveSsid
        ProfileName          = $profileName
        ProfileManagedByApp  = $profileManaged
        PortalUrl            = $effectivePortalUrl
        ProbeUrl             = $probeUrl
        ProbeIpUrl           = $probeIpUrl
        PollSeconds          = $effectivePollSeconds
        InstalledAt          = (Get-Date).ToUniversalTime().ToString('o')
        TaskName             = $taskName
    }
    $configJson = (($config | ConvertTo-Json -Depth 4) -replace "`r?`n", "`r`n") + "`r`n"
    [System.IO.File]::WriteAllText($paths.ConfigPath, $configJson, $utf8NoBom)
    Write-Host ("Wrote configuration: " + $paths.ConfigPath)

    # ------------------------------------------------------------------
    # Copy the application files (never tests, logs, config or credentials).
    # ------------------------------------------------------------------
    $copiedCount = 0
    foreach ($fileName in $appFiles) {
        $src = Join-Path $sourceDir $fileName
        $dst = Join-Path $installDir $fileName
        $srcFull = [System.IO.Path]::GetFullPath($src)
        $dstFull = [System.IO.Path]::GetFullPath($dst)
        if ([string]::Equals($srcFull, $dstFull, [System.StringComparison]::OrdinalIgnoreCase)) {
            # Re-running the installed copy of the installer.
            continue
        }
        Copy-Item -LiteralPath $src -Destination $dst -Force
        $copiedCount++
    }
    if ($copiedCount -gt 0) {
        Write-Host 'Copied application files.'
    } else {
        Write-Host 'Application files are already in place.'
    }

    # ------------------------------------------------------------------
    # Generate the installed command wrappers (CRLF, ASCII, self-contained).
    # ------------------------------------------------------------------
    $runNowLines = @(
        '@echo off',
        'setlocal',
        'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0NitcWifi.ps1"',
        'set "rc=%errorlevel%"',
        'echo.',
        'pause',
        'exit /b %rc%'
    )
    Write-AsciiLineFile -Path (Join-Path $installDir 'Run-Now.cmd') -Lines $runNowLines

    $showStatusLines = @(
        '@echo off',
        'setlocal',
        'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Status-NitcWifi.ps1"',
        'set "rc=%errorlevel%"',
        'echo.',
        'pause',
        'exit /b %rc%'
    )
    Write-AsciiLineFile -Path (Join-Path $installDir 'Show-Status.cmd') -Lines $showStatusLines

    $uninstallWrapperLines = @(
        '@echo off',
        'setlocal',
        'set "NITC_DIR=%~dp0"',
        'if "%NITC_DIR:~-1%"=="\" set "NITC_DIR=%NITC_DIR:~0,-1%"',
        'set "NITC_UNINSTALL_WRAPPER=1"',
        'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%NITC_DIR%\Uninstall-NitcWifi.ps1"',
        'set "rc=%errorlevel%"',
        'echo.',
        'pause',
        'if not exist "%NITC_DIR%\Uninstall-NitcWifi.cmd" exit /b %rc%',
        'if exist "%NITC_DIR%\Uninstall-NitcWifi.ps1" exit /b %rc%',
        '(goto) 2>nul & cd /d "%TEMP%" & rmdir /s /q "%NITC_DIR%" & exit /b %rc%'
    )
    Write-AsciiLineFile -Path (Join-Path $installDir 'Uninstall-NitcWifi.cmd') -Lines $uninstallWrapperLines
    Write-Host 'Wrote command wrappers: Run-Now.cmd, Show-Status.cmd, Uninstall-NitcWifi.cmd'

    # ------------------------------------------------------------------
    # Save credentials with DPAPI. The plain text lives only for this call.
    # ------------------------------------------------------------------
    if ($saveCredentials) {
        try {
            $plainPassword = ConvertFrom-SecureStringToPlainText -SecureString $newPassword
            if ([string]::IsNullOrEmpty($plainPassword)) {
                throw 'Password must not be empty.'
            }
            Save-NitcWifiCredentials -Path $paths.CredentialPath -Username $newUsername -Password $plainPassword
        } finally {
            $plainPassword = $null
            $newPassword = $null
            $Password = $null
        }
        Write-Host ("Saved credentials for user '" + $newUsername + "' (encrypted with Windows DPAPI, current user only).")
    } else {
        Write-Host 'Kept existing saved credentials.'
    }

    # ------------------------------------------------------------------
    # Register the scheduled task.
    # ------------------------------------------------------------------
    $taskXml = (@(New-NitcWifiTaskXml -InstallDir $installDir -PollSeconds $effectivePollSeconds -Ssid $effectiveSsid) -join "`n")
    try {
        Register-ScheduledTask -TaskName $taskName -Xml $taskXml -Force -ErrorAction Stop | Out-Null
    } catch {
        $reason = ($_.Exception.Message -replace '\s+', ' ')
        throw ("Could not register the scheduled task '" + $taskName + "'. Task creation was denied, possibly by group policy, security software, or account permissions. Details: " + $reason)
    }
    Write-Host ("Registered scheduled task '" + $taskName + "'.")

    $taskStartNote = 'Skipped (-SkipTaskStart).'
    if (-not $SkipTaskStart) {
        try {
            Start-ScheduledTask -TaskName $taskName -ErrorAction Stop
            Start-Sleep -Seconds 2
            $taskStartNote = 'Started (first login attempt triggered).'
        } catch {
            $startReason = ($_.Exception.Message -replace '\s+', ' ')
            $taskStartNote = 'Registered, but the first start failed: ' + $startReason
        }
    }

    # ------------------------------------------------------------------
    # Summary.
    # ------------------------------------------------------------------
    Write-Host ''
    Write-Host '============================================================' -ForegroundColor Cyan
    Write-Host ' NITC WiFi Auto Login is installed' -ForegroundColor Green
    Write-Host '============================================================' -ForegroundColor Cyan
    Write-Host ("  Configured SSID   : " + $effectiveSsid)
    Write-Host ("  Wi-Fi profile     : " + $profileName)
    Write-Host ("  Portal URL        : " + $effectivePortalUrl)
    Write-Host ("  Poll interval     : " + $effectivePollSeconds + " second(s)")
    Write-Host ("  Task name         : " + $taskName)
    Write-Host ("  Task first start  : " + $taskStartNote)
    Write-Host ("  Install directory : " + $installDir)
    Write-Host ("  Config file       : " + $paths.ConfigPath)
    Write-Host ("  Log file          : " + $paths.LogPath)
    Write-Host ''
    Write-Host 'Commands:'
    Write-Host ("  Show status : " + (Join-Path $installDir 'Show-Status.cmd'))
    Write-Host ("  Run now     : " + (Join-Path $installDir 'Run-Now.cmd'))
    Write-Host ("  Uninstall   : " + (Join-Path $installDir 'Uninstall-NitcWifi.cmd'))
    Write-Host ''
    Write-Host 'Notes:'
    Write-Host '  - Windows connects automatically using the Wi-Fi auto-connect profile; the task logs in once you are connected to the configured SSID.'
    Write-Host '  - The scheduled task runs hidden in the background as the current user. Run-Now.cmd tests a login immediately; Show-Status.cmd shows diagnostics.'
    Write-Host '  - Credentials are stored encrypted for this Windows user only (DPAPI). Re-run the installer to change them.'
    Write-Host ''

    $exitCode = 0
} catch {
    Write-Host ''
    Write-Host ("ERROR: " + $_.Exception.Message) -ForegroundColor Red
    Write-Host 'Installation did not complete. Fix the problem above and run the installer again.'
    $exitCode = 1
} finally {
    $plainPassword = $null
    $newPassword = $null
    $Password = $null
}

exit $exitCode
