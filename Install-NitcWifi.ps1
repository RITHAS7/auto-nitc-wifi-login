<#
.SYNOPSIS
Installs NITC WiFi Auto Login for the current user.

.DESCRIPTION
Creates an open-network Wi-Fi auto-connect profile for the configured SSID,
stores the portal credentials encrypted with Windows DPAPI (current user),
writes the configuration, registers a hidden per-user scheduled task and
optionally starts it once.

Run normally for Standard mode (Wi-Fi auto-connect profile + non-elevated task).
Run from an administrator PowerShell for Full mode (elevated task that can also
switch to the configured SSID automatically). Self-elevation is never attempted.

.PARAMETER Ssid
SSID of the network to log in to. Defaults to MBH2_WiFi.

.PARAMETER PortalUrl
Captive portal login URL. Its host must be an allowed NITC/private host.

.PARAMETER PollMinutes
How often the scheduled task runs. Defaults to 2.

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
    [ValidateRange(1, 1440)]
    [int]$PollMinutes = 2,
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

function Test-ElevatedSessionMatchesInteractiveUser {
    # When UAC elevates with a different administrator account, the elevated
    # process writes to that administrator's profile instead of the signed-in
    # user's profile. Detect that before changing anything.
    try {
        $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
        if ($null -eq $identity -or $null -eq $identity.User) { return $true }
        $currentSid = $identity.User.Value
        $computer = Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop
        $interactiveName = ''
        if ($null -ne $computer -and $null -ne $computer.UserName) {
            $interactiveName = [string]$computer.UserName
        }
        if ([string]::IsNullOrWhiteSpace($interactiveName)) { return $true }
        $account = New-Object System.Security.Principal.NTAccount($interactiveName)
        $interactiveSid = $account.Translate([System.Security.Principal.SecurityIdentifier]).Value
        return [string]::Equals($currentSid, $interactiveSid, [System.StringComparison]::OrdinalIgnoreCase)
    } catch {
        return $true
    }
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
        'Test-IsElevated',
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

    $isElevated = [bool](Test-IsElevated)
    $runLevel = 'Limited'
    if ($isElevated) { $runLevel = 'Highest' }

    if ($isElevated) {
        $modeName = 'Full (administrator / elevated)'
    } else {
        $modeName = 'Standard (non-admin / not elevated)'
    }
    Write-Host ("Mode: " + $modeName)
    Write-Host ("Install directory: " + $installDir)

    if ($isElevated -and (-not (Test-ElevatedSessionMatchesInteractiveUser))) {
        throw ('This elevated prompt is running as a different Windows account than the signed-in user. ' +
               'That would install the task and credentials into the administrator account instead of yours. ' +
               'Run install.cmd without "Run as administrator" for Standard mode, or sign in with the account that will use NITC WiFi and try again.')
    }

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
    $effectivePollMinutes = $PollMinutes
    $probeUrl = 'http://connectivitycheck.gstatic.com/generate_204'
    $probeIpUrl = 'http://1.1.1.1/'
    $existingProfileName = ''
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
        $p = $existingConfig.PSObject.Properties['PollMinutes']
        if ((-not $PSBoundParameters.ContainsKey('PollMinutes')) -and ($null -ne $p) -and ($null -ne $p.Value)) {
            $parsedPoll = 0
            if ([int]::TryParse([string]$p.Value, [ref]$parsedPoll) -and $parsedPoll -ge 1 -and $parsedPoll -le 1440) {
                $effectivePollMinutes = $parsedPoll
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
        $p = $existingConfig.PSObject.Properties['ActiveConnect']
        if ($null -ne $p -and $null -ne $p.Value) {
            if (($p.Value -is [bool]) -and $p.Value) { $previousActiveConnect = $true }
            elseif ([string]$p.Value -ieq 'true') { $previousActiveConnect = $true }
        }
    }

    if ($previousHasConfig -and $previousActiveConnect -and (-not $isElevated)) {
        Write-Host 'Note: the existing Full mode installation is being re-run without administrator rights; the task will be switched to Standard mode (Limited).' -ForegroundColor Yellow
    }
    if ($previousHasConfig -and (-not $previousActiveConnect) -and $isElevated) {
        Write-Host 'Note: the existing Standard mode installation is being upgraded to Full mode (elevated task).'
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
    # A current-user profile usually uses the SSID as its name. Windows also
    # permits an all-user (or Group Policy) profile with that name, in which
    # case adding the current-user profile with the same name is refused. Use
    # a distinct current-user profile name for the same SSID in that case, so
    # an existing profile is never overwritten or deleted.
    # ------------------------------------------------------------------
    $installDirExistedBefore = Test-Path -LiteralPath $installDir -PathType Container
    if (-not (Test-Path -LiteralPath $installDir -PathType Container)) {
        New-Item -ItemType Directory -Path $installDir -Force | Out-Null
    }

    $profilePath = Join-Path $installDir 'wifi-profile.xml'
    $candidateNames = New-Object System.Collections.Generic.List[string]
    $fallbackProfileName = 'NitcWifi-' + $effectiveSsid
    if ($fallbackProfileName.Length -gt 32) { $fallbackProfileName = $fallbackProfileName.Substring(0, 32) }

    $initialNames = @()
    if (-not [string]::IsNullOrWhiteSpace($existingProfileName)) { $initialNames += $existingProfileName }
    if ($initialNames -notcontains $effectiveSsid) { $initialNames += $effectiveSsid }
    if ($initialNames -notcontains $fallbackProfileName) { $initialNames += $fallbackProfileName }
    foreach ($candidate in $initialNames) {
        if ([string]::IsNullOrWhiteSpace($candidate)) { continue }
        if ($candidate.Contains('"') -or ($candidate -match "[`r`n]") -or ($candidate.IndexOfAny([char[]]@('*', '?')) -ge 0)) { continue }
        if (-not $candidateNames.Contains($candidate)) { [void]$candidateNames.Add($candidate) }
    }

    $profileName = $null
    $lastProfileError = ''
    $lastExitCode = -1
    foreach ($candidate in $candidateNames) {
        $profileXml = (@(New-NitcWifiProfileXml -Ssid $effectiveSsid -ProfileName $candidate) -join "`n")
        [System.IO.File]::WriteAllText($profilePath, $profileXml, $utf8NoBom)
        $addArgs = @('wlan', 'add', 'profile', ('filename="' + $profilePath + '"'), 'user=current')
        $addResult = Invoke-Netsh -Arguments $addArgs
        if ($addResult.ExitCode -eq 0) {
            $profileName = $candidate
            break
        }
        $lastProfileError = $addResult.Output
        $lastExitCode = $addResult.ExitCode
        # Only a name conflict is worth retrying with another profile name.
        if ($addResult.Output -notmatch '(?i)already exists') { break }
    }
    if ($null -eq $profileName) {
        if (-not $installDirExistedBefore) {
            Remove-Item -LiteralPath $installDir -Recurse -Force -ErrorAction SilentlyContinue
        }
        throw ("Failed to add the Wi-Fi profile for '" + $effectiveSsid + "' (netsh exit code " + $lastExitCode + "): " + $lastProfileError)
    }
    if ([string]::Equals($profileName, $effectiveSsid, [System.StringComparison]::Ordinal)) {
        Write-Host ("Added Wi-Fi auto-connect profile for '" + $effectiveSsid + "'.")
    } else {
        Write-Host ("Added Wi-Fi auto-connect profile '" + $profileName + "' for network '" + $effectiveSsid + "' (kept any existing profile with the SSID name).")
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
        Version       = 1
        Ssid          = $effectiveSsid
        ProfileName   = $profileName
        PortalUrl     = $effectivePortalUrl
        ProbeUrl      = $probeUrl
        ProbeIpUrl    = $probeIpUrl
        ActiveConnect = $isElevated
        PollMinutes   = $effectivePollMinutes
        InstalledAt   = (Get-Date).ToUniversalTime().ToString('o')
        TaskName      = $taskName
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
    $taskXml = (@(New-NitcWifiTaskXml -InstallDir $installDir -RunLevel $runLevel -PollMinutes $effectivePollMinutes -Ssid $effectiveSsid) -join "`n")
    try {
        Register-ScheduledTask -TaskName $taskName -Xml $taskXml -Force -ErrorAction Stop | Out-Null
    } catch {
        $reason = ($_.Exception.Message -replace '\s+', ' ')
        throw ("Could not register the scheduled task '" + $taskName + "'. Task creation was denied, possibly by group policy, security software, or account permissions. Details: " + $reason)
    }
    Write-Host ("Registered scheduled task '" + $taskName + "' (RunLevel " + $runLevel + ").")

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
    Write-Host ("  Mode              : " + $modeName)
    Write-Host ("  Configured SSID   : " + $effectiveSsid)
    Write-Host ("  Wi-Fi profile     : " + $profileName)
    Write-Host ("  Portal URL        : " + $effectivePortalUrl)
    Write-Host ("  Poll interval     : " + $effectivePollMinutes + " minute(s)")
    Write-Host ("  Task name         : " + $taskName)
    Write-Host ("  Task run level    : " + $runLevel)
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
    if ($isElevated) {
        Write-Host '  - Full mode: the task runs with highest privileges and can also switch to the configured Wi-Fi network when it is in range.'
        Write-Host '  - Full mode requires Location services and "Let desktop apps access your location" to be enabled.'
        Write-Host '    Open Settings > Privacy & security > Location, or run: start ms-settings:privacy-location'
    } else {
        Write-Host '  - Standard mode: Windows connects automatically using the Wi-Fi auto-connect profile; the task logs in once you are connected to the configured SSID.'
        Write-Host '  - For Full mode (task can also switch to the configured SSID automatically), right-click install.cmd and choose "Run as administrator".'
    }
    Write-Host '  - The scheduled task runs hidden in the background. Run-Now.cmd tests a login immediately; Show-Status.cmd shows diagnostics.'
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
