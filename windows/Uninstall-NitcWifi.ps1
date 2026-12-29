<#
.SYNOPSIS
Uninstalls NITC WiFi Auto Login for the current user.

.DESCRIPTION
Removes the scheduled task, deletes the Wi-Fi profile (SSID read from the
saved configuration, defaulting to MBH2_WiFi) and removes the install folder
(%LOCALAPPDATA%\NitcWifi). Missing pieces are tolerated so the uninstaller can
be run repeatedly or after a partial install. No administrator rights are
required; no self-elevation is attempted.

Can be run from the repository (uninstall.cmd) or from the install folder
(Uninstall-NitcWifi.cmd).
#>

$ErrorActionPreference = 'Continue'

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

function Remove-NitcWifiTask {
    param([Parameter(Mandatory = $true)][string]$TaskName)

    $hasScheduledTasks = $null -ne (Get-Command -Name 'Get-ScheduledTask' -ErrorAction SilentlyContinue)

    if ($hasScheduledTasks) {
        $task = $null
        try {
            $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop
        } catch {
            $queryError = ($_.Exception.Message -replace '\s+', ' ').Trim()
            if ($queryError -match '(?i)No MSFT_ScheduledTask objects found|not found|cannot find|does not exist') {
                return [pscustomobject]@{ State = 'Absent'; Message = '' }
            }
            return [pscustomobject]@{ State = 'Failed'; Message = $queryError }
        }
        if ($null -eq $task) {
            return [pscustomobject]@{ State = 'Absent'; Message = '' }
        }
        # Stop a currently running instance (for example the login check) so
        # that no files in the install folder are in use.
        try {
            Stop-ScheduledTask -TaskName $TaskName -ErrorAction Stop
        } catch {
            # Task is not running, or stopping is not permitted; continue.
        }
        try {
            Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop
            return [pscustomobject]@{ State = 'Removed'; Message = '' }
        } catch {
            return [pscustomobject]@{ State = 'Failed'; Message = ($_.Exception.Message -replace '\s+', ' ') }
        }
    }

    # Fallback when the ScheduledTasks module is unavailable.
    try {
        $output = @(& schtasks.exe /Delete /TN $TaskName /F 2>&1)
        $code = $LASTEXITCODE
    } catch {
        return [pscustomobject]@{ State = 'Failed'; Message = ($_.Exception.Message -replace '\s+', ' ') }
    }
    $text = (($output | ForEach-Object { [string]$_ }) -join ' ')
    $text = ($text -replace '\s+', ' ').Trim()
    if ($code -eq 0) {
        return [pscustomobject]@{ State = 'Removed'; Message = '' }
    }
    if ($text -match 'cannot find|does not exist|not found|no such') {
        return [pscustomobject]@{ State = 'Absent'; Message = $text }
    }
    return [pscustomobject]@{ State = 'Failed'; Message = $text }
}

$exitCode = 0
$hadFailure = $false

try {
    $scriptDir = $PSScriptRoot
    if ([string]::IsNullOrWhiteSpace($scriptDir)) {
        $scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
    }

    Write-Host ''
    Write-Host 'NITC WiFi Auto Login - Uninstaller' -ForegroundColor Cyan
    Write-Host ''

    if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        throw 'The LOCALAPPDATA environment variable is not set; cannot locate the install folder.'
    }

    # ------------------------------------------------------------------
    # Locate the installation. Fall back to defaults if the core module
    # is missing or cannot be loaded.
    # ------------------------------------------------------------------
    $coreLoaded = $false
    $corePath = Join-Path $scriptDir 'NitcWifi.Core.psm1'
    if (Test-Path -LiteralPath $corePath -PathType Leaf) {
        try {
            Import-Module -Name $corePath -Force -ErrorAction Stop
            $coreLoaded = $true
        } catch {
            Write-Host ("Warning: could not load NitcWifi.Core.psm1 (" + ($_.Exception.Message -replace '\s+', ' ') + "). Using default locations.") -ForegroundColor Yellow
        }
    }

    $installDir = $null
    $configPath = $null
    $taskName = $null
    if ($coreLoaded) {
        try {
            $paths = Get-NitcWifiPaths
            $installDir = [string]$paths.InstallDir
            $configPath = [string]$paths.ConfigPath
            $taskName = [string]$paths.TaskName
        } catch {
            $installDir = $null
        }
    }
    if ([string]::IsNullOrWhiteSpace($installDir)) {
        $installDir = Join-Path $env:LOCALAPPDATA 'NitcWifi'
    }
    if ([string]::IsNullOrWhiteSpace($configPath)) {
        $configPath = Join-Path $installDir 'config.json'
    }
    if ([string]::IsNullOrWhiteSpace($taskName)) {
        $taskName = 'NitcWifi-AutoLogin'
    }
    $installDir = $installDir.TrimEnd('\')
    Write-Host ("Install directory: " + $installDir)

    # ------------------------------------------------------------------
    # Find the configured SSID and the Wi-Fi profile this app created.
    # Older configurations without ProfileName used the SSID as the name.
    # If there is no saved configuration, do not delete any Wi-Fi profile.
    # ------------------------------------------------------------------
    $configFound = Test-Path -LiteralPath $configPath -PathType Leaf
    $profileToDelete = $null
    $legacyProfileName = $false
    $profileLeftUntouched = $false
    $profileManagedByApp = $true
    $legacyElevated = $false
    $profileNameFromConfig = ''
    $ssid = 'MBH2_WiFi'
    if ($configFound) {
        try {
            $cfg = Get-Content -LiteralPath $configPath -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
            if (($null -ne $cfg) -and (-not [string]::IsNullOrWhiteSpace([string]$cfg.Ssid))) {
                $ssid = ([string]$cfg.Ssid).Trim()
            }
            $profileProp = $null
            if ($null -ne $cfg) { $profileProp = $cfg.PSObject.Properties['ProfileName'] }
            if (($null -ne $profileProp) -and ($null -ne $profileProp.Value) -and (-not [string]::IsNullOrWhiteSpace([string]$profileProp.Value))) {
                $profileNameFromConfig = ([string]$profileProp.Value).Trim()
            }
            $managedProp = $null
            if ($null -ne $cfg) { $managedProp = $cfg.PSObject.Properties['ProfileManagedByApp'] }
            if (($null -ne $managedProp) -and ($null -ne $managedProp.Value)) {
                if (($managedProp.Value -is [bool]) -and (-not $managedProp.Value)) { $profileManagedByApp = $false }
                elseif ([string]$managedProp.Value -ieq 'false') { $profileManagedByApp = $false }
            }
            $activeProp = $null
            if ($null -ne $cfg) { $activeProp = $cfg.PSObject.Properties['ActiveConnect'] }
            if (($null -ne $activeProp) -and ($null -ne $activeProp.Value)) {
                if (($activeProp.Value -is [bool]) -and $activeProp.Value) { $legacyElevated = $true }
                elseif ([string]$activeProp.Value -ieq 'true') { $legacyElevated = $true }
            }
        } catch {
            Write-Host ("Warning: could not read the saved configuration (" + ($_.Exception.Message -replace '\s+', ' ') + "). Using the default SSID.") -ForegroundColor Yellow
        }
        if (-not $profileManagedByApp) {
            $profileLeftUntouched = $true
            $profileToDelete = $null
        } elseif (-not [string]::IsNullOrWhiteSpace($profileNameFromConfig)) {
            $profileToDelete = $profileNameFromConfig
        } else {
            $legacyProfileName = $true
            if ([string]::IsNullOrWhiteSpace($ssid) -or $ssid.Contains('"') -or ($ssid -match "[`r`n]") -or ($ssid.IndexOfAny([char[]]@('*', '?')) -ge 0)) {
                Write-Host 'Warning: the configured SSID is not usable; the Wi-Fi profile will not be removed automatically.' -ForegroundColor Yellow
                $profileToDelete = $null
            } else {
                $profileToDelete = $ssid
            }
        }
    }
    if (($null -ne $profileToDelete) -and ($profileToDelete.Contains('"') -or ($profileToDelete -match "[`r`n]") -or ($profileToDelete.IndexOfAny([char[]]@('*', '?')) -ge 0))) {
        Write-Host 'Warning: the saved Wi-Fi profile name is not usable; the profile will not be removed automatically.' -ForegroundColor Yellow
        $profileToDelete = $null
    }

    # ------------------------------------------------------------------
    # Work out whether this script is running from inside the install
    # folder and was launched by the installed Uninstall-NitcWifi.cmd
    # wrapper. A batch file cannot be deleted while cmd.exe is running it,
    # so in that case the wrapper is left in place: it removes itself after
    # the user presses a key at the end of the wrapper.
    # ------------------------------------------------------------------
    $runningFromInstallDir = $false
    try {
        $dirFull = [System.IO.Path]::GetFullPath($installDir).TrimEnd('\')
        $scriptFull = [System.IO.Path]::GetFullPath($scriptDir).TrimEnd('\')
        $runningFromInstallDir = [string]::Equals($dirFull, $scriptFull, [System.StringComparison]::OrdinalIgnoreCase)
    } catch {
        $runningFromInstallDir = $false
    }

    $launchedByInstalledWrapper = $false
    if ($runningFromInstallDir) {
        if ($env:NITC_UNINSTALL_WRAPPER -eq '1') {
            $launchedByInstalledWrapper = $true
        } else {
            try {
                $self = Get-CimInstance -ClassName Win32_Process -Filter ("ProcessId = " + $PID) -ErrorAction Stop
                if (($null -ne $self) -and ($null -ne $self.ParentProcessId)) {
                    $parent = Get-CimInstance -ClassName Win32_Process -Filter ("ProcessId = " + [int]$self.ParentProcessId) -ErrorAction Stop
                    if (($null -ne $parent) -and ([string]$parent.Name -eq 'cmd.exe') -and ([string]$parent.CommandLine -match 'Uninstall-NitcWifi\.cmd')) {
                        $launchedByInstalledWrapper = $true
                    }
                }
            } catch {
                # Cannot inspect the parent process: be conservative and leave
                # the wrapper for self-cleanup when running from the install folder.
                $launchedByInstalledWrapper = $true
            }
        }
    }

    # ------------------------------------------------------------------
    # 1. Scheduled task.
    # ------------------------------------------------------------------
    $taskResult = Remove-NitcWifiTask -TaskName $taskName
    if ($taskResult.State -eq 'Removed') {
        Write-Host ("Removed scheduled task '" + $taskName + "'.")
        if ($legacyElevated) {
            Write-Host 'Removed legacy elevated task settings from an earlier version.' -ForegroundColor Yellow
        }
    } elseif ($taskResult.State -eq 'Absent') {
        Write-Host ("Scheduled task '" + $taskName + "' was not found (already removed).")
        if ($legacyElevated) {
            Write-Host 'Removed legacy elevated task settings from an earlier version.' -ForegroundColor Yellow
        }
    } else {
        $hadFailure = $true
        Write-Host ("Warning: could not remove scheduled task '" + $taskName + "': " + $taskResult.Message) -ForegroundColor Yellow
        Write-Host '  If the task was created by a legacy elevated installation, run the uninstaller as administrator.' -ForegroundColor Yellow
    }

    if ($taskResult.State -eq 'Failed') {
        Write-Host 'The Wi-Fi profile and installation files were left in place because the scheduled task could not be removed.' -ForegroundColor Yellow
        Write-Host 'Resolve the task problem above (often by running the uninstaller as administrator), then run it again.' -ForegroundColor Yellow
    } else {
        # --------------------------------------------------------------
        # 2. Wi-Fi profile. Only remove the exact profile name this app
        #    created, and only when it is actually listed. Failure here
        #    (for example no Wi-Fi adapter) is tolerated and reported.
        # --------------------------------------------------------------
        if ($null -eq $profileToDelete) {
            if ($profileLeftUntouched) {
                Write-Host ("Wi-Fi profile '" + $profileNameFromConfig + "' was not created by this app; left unchanged.")
            } elseif (-not $configFound) {
                Write-Host 'No saved installation configuration was found; skipped removing a Wi-Fi profile.'
            } else {
                Write-Host 'No usable Wi-Fi profile name was found in the configuration; skipped removing a Wi-Fi profile.'
            }
        } else {
            try {
                $listResult = Invoke-Netsh -Arguments @('wlan', 'show', 'profiles')
                $profileExists = $false
                if ($listResult.ExitCode -eq 0) {
                    foreach ($line in ($listResult.Output -split "`n")) {
                        $m = [regex]::Match([string]$line, '^\s*[^:]+:\s*(.+?)\s*$')
                        if ($m.Success) {
                            $listedName = $m.Groups[1].Value.Trim()
                            if (($listedName.Length -gt 0) -and [string]::Equals($listedName, $profileToDelete, [System.StringComparison]::OrdinalIgnoreCase)) {
                                $profileExists = $true
                                break
                            }
                        }
                    }
                    if (-not $profileExists) {
                        Write-Host ("Wi-Fi profile '" + $profileToDelete + "' was not found (already removed).")
                    }
                } else {
                    Write-Host ("Could not list Wi-Fi profiles, so '" + $profileToDelete + "' was not removed: " + $listResult.Output)
                }

                if ($profileExists) {
                    $allowDelete = $true
                    if ($legacyProfileName) {
                        # Older configs did not record ProfileName. Only delete
                        # when the matching profile belongs to this user.
                        $showResult = Invoke-Netsh -Arguments @('wlan', 'show', 'profile', ('name="' + $profileToDelete + '"'))
                        if (($showResult.ExitCode -ne 0) -or ($showResult.Output -notmatch '(?i)Applied:\s*Current User Profile')) {
                            $allowDelete = $false
                            Write-Host ("Wi-Fi profile '" + $profileToDelete + "' appears to belong to another scope (for example all users); left untouched.") -ForegroundColor Yellow
                        }
                    }
                    if ($allowDelete) {
                        $deleteArgs = @('wlan', 'delete', 'profile', ('name="' + $profileToDelete + '"'))
                        $profileResult = Invoke-Netsh -Arguments $deleteArgs
                        if ($profileResult.ExitCode -eq 0) {
                            Write-Host ("Removed Wi-Fi profile '" + $profileToDelete + "'.")
                        } else {
                            $detail = $profileResult.Output
                            if ([string]::IsNullOrWhiteSpace($detail)) { $detail = 'netsh exit code ' + $profileResult.ExitCode }
                            Write-Host ("Wi-Fi profile '" + $profileToDelete + "' was not removed: " + $detail)
                        }
                    }
                }
            } catch {
                Write-Host ("Wi-Fi profile '" + $profileToDelete + "' was not removed: " + ($_.Exception.Message -replace '\s+', ' '))
            }
        }

        # --------------------------------------------------------------
        # 3. Install folder. Tolerate missing files and locked files.
        # --------------------------------------------------------------
        $installDirExisted = Test-Path -LiteralPath $installDir
        $wrapperPath = Join-Path $installDir 'Uninstall-NitcWifi.cmd'

        if ($installDirExisted) {
            if ($launchedByInstalledWrapper) {
                $children = @(Get-ChildItem -LiteralPath $installDir -Force -ErrorAction SilentlyContinue)
                foreach ($child in $children) {
                    if ([string]::Equals($child.FullName, $wrapperPath, [System.StringComparison]::OrdinalIgnoreCase)) {
                        continue
                    }
                    Remove-Item -LiteralPath $child.FullName -Recurse -Force -ErrorAction SilentlyContinue
                }
                if (-not (Test-Path -LiteralPath $wrapperPath)) {
                    Remove-Item -LiteralPath $installDir -Recurse -Force -ErrorAction SilentlyContinue
                }
            } else {
                Remove-Item -LiteralPath $installDir -Recurse -Force -ErrorAction SilentlyContinue
            }
        }

        if (-not $installDirExisted) {
            Write-Host ("Install directory was not present (already removed): " + $installDir)
        } elseif (-not (Test-Path -LiteralPath $installDir)) {
            Write-Host ("Removed install directory: " + $installDir)
        } else {
            $remaining = @(Get-ChildItem -LiteralPath $installDir -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.Name })
            $onlyWrapperLeft = ($launchedByInstalledWrapper -and ($remaining.Count -eq 1) -and ($remaining[0] -eq 'Uninstall-NitcWifi.cmd'))
            if ($onlyWrapperLeft) {
                Write-Host ("Removed application files from: " + $installDir)
                Write-Host 'The Uninstall-NitcWifi.cmd launcher in that folder removes itself when this window closes.'
            } else {
                $hadFailure = $true
                Write-Host ("Warning: the install directory could not be fully removed: " + $installDir) -ForegroundColor Yellow
                if ($remaining.Count -gt 0) {
                    Write-Host ("  Remaining items: " + ($remaining -join ', ')) -ForegroundColor Yellow
                }
                Write-Host '  Close any program using these files (or run the uninstaller as administrator), then delete the folder manually.' -ForegroundColor Yellow
            }
        }
    }

    Write-Host ''
    if ($hadFailure) {
        Write-Host 'Uninstall finished with warnings. Review the messages above.' -ForegroundColor Yellow
        $exitCode = 1
    } else {
        Write-Host 'NITC WiFi Auto Login was uninstalled for this user.' -ForegroundColor Green
        $exitCode = 0
    }
    Write-Host ''
} catch {
    Write-Host ''
    Write-Host ("ERROR: " + $_.Exception.Message) -ForegroundColor Red
    Write-Host 'Uninstall did not complete.'
    $exitCode = 1
}

exit $exitCode
