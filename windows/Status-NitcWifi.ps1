#requires -Version 5.1
# Status-NitcWifi.ps1 - human-readable status report for NITC WiFi Auto Login.
# ASCII only. Windows PowerShell 5.1 compatible. No password or plaintext output.

$ErrorActionPreference = 'Stop'
$script:StatusExitCode = 0

function Get-StatusValue {
    param($Object, [string]$Name, $Default = $null)
    if ($null -eq $Object) { return $Default }
    $prop = $Object.PSObject.Properties[$Name]
    if ($null -eq $prop -or $null -eq $prop.Value) { return $Default }
    return $prop.Value
}

function Invoke-StatusReport {
    $modulePath = Join-Path $PSScriptRoot 'NitcWifi.Core.psm1'
    if (-not (Test-Path -LiteralPath $modulePath -PathType Leaf)) {
        Write-Output ('NITC WiFi Auto Login module not found: ' + $modulePath)
        $script:StatusExitCode = 1
        return
    }
    $null = Import-Module $modulePath -Force -ErrorAction Stop

    $paths = Get-NitcWifiPaths
    $configPath = ''
    if ($null -ne $paths -and $null -ne $paths.ConfigPath) { $configPath = [string]$paths.ConfigPath }
    if ([string]::IsNullOrWhiteSpace($configPath) -or -not (Test-Path -LiteralPath $configPath -PathType Leaf)) {
        Write-Output 'NITC WiFi Auto Login is not installed for this user.'
        $script:StatusExitCode = 1
        return
    }

    $config = $null
    try {
        $raw = [System.IO.File]::ReadAllText($configPath, [System.Text.Encoding]::UTF8)
        $config = $raw | ConvertFrom-Json
    } catch {
        Write-Output ('NITC WiFi config.json could not be read: ' + $_.Exception.Message)
        $script:StatusExitCode = 1
        return
    }
    if ($null -eq $config -or $config -is [System.Array]) {
        Write-Output 'NITC WiFi config.json is not valid.'
        $script:StatusExitCode = 1
        return
    }

    $ssid = [string](Get-StatusValue -Object $config -Name 'Ssid' -Default '')
    $profileName = [string](Get-StatusValue -Object $config -Name 'ProfileName' -Default '')
    if ([string]::IsNullOrWhiteSpace($profileName)) { $profileName = $ssid }
    $portalUrl = [string](Get-StatusValue -Object $config -Name 'PortalUrl' -Default '')
    $probeUrl = [string](Get-StatusValue -Object $config -Name 'ProbeUrl' -Default '')
    $probeIpUrl = [string](Get-StatusValue -Object $config -Name 'ProbeIpUrl' -Default '')
    if ([string]::IsNullOrWhiteSpace($probeUrl)) { $probeUrl = 'http://connectivitycheck.gstatic.com/generate_204' }
    if ([string]::IsNullOrWhiteSpace($probeIpUrl)) { $probeIpUrl = 'http://1.1.1.1/' }
    $activeConnect = Get-StatusValue -Object $config -Name 'ActiveConnect' -Default $false
    $activeText = 'disabled'
    if ($activeConnect -eq $true -or [string]$activeConnect -ieq 'true') { $activeText = 'enabled' }
    $taskName = [string](Get-StatusValue -Object $config -Name 'TaskName' -Default '')
    if ([string]::IsNullOrWhiteSpace($taskName) -and $null -ne $paths.TaskName) { $taskName = [string]$paths.TaskName }
    if ([string]::IsNullOrWhiteSpace($taskName)) { $taskName = 'NitcWifi-AutoLogin' }

    Write-Output 'NITC WiFi Auto Login status'
    Write-Output ('Install directory  : ' + [string]$paths.InstallDir)
    Write-Output ('Config file        : ' + $configPath)
    Write-Output ('Configured SSID    : ' + $ssid)
    if (-not [string]::Equals($profileName, $ssid, [System.StringComparison]::Ordinal)) {
        Write-Output ('Wi-Fi profile      : ' + $profileName)
    }
    Write-Output ('Portal URL         : ' + $portalUrl)
    Write-Output ('Active connect     : ' + $activeText)

    $adapter = $null
    try { $adapter = Get-WifiAdapter } catch { $adapter = $null }
    $iface = ''
    if ($null -ne $adapter -and $null -ne $adapter.Name) { $iface = [string]$adapter.Name }
    if ([string]::IsNullOrWhiteSpace($iface)) {
        Write-Output 'Wi-Fi adapter      : none found'
        Write-Output 'Current SSID       : not connected'
        Write-Output 'Probe status       : not on target SSID'
    } else {
        $desc = [string](Get-StatusValue -Object $adapter -Name 'InterfaceDescription' -Default '')
        $adapterText = $iface
        if (-not [string]::IsNullOrWhiteSpace($desc) -and $desc -ne $iface) {
            $adapterText = $iface + ' (' + $desc + ')'
        }
        Write-Output ('Wi-Fi adapter      : ' + $adapterText)

        $conn = $null
        try { $conn = Get-WifiConnection -InterfaceAlias $iface } catch { $conn = $null }
        $currentSsid = ''
        if ($null -ne $conn -and $null -ne $conn.Ssid) { $currentSsid = [string]$conn.Ssid }
        if ([string]::IsNullOrWhiteSpace($currentSsid)) {
            Write-Output 'Current SSID       : not connected'
        } else {
            Write-Output ('Current SSID       : ' + $currentSsid)
        }
        $onTarget = ((-not [string]::IsNullOrEmpty($currentSsid)) -and [string]::Equals($currentSsid, $ssid, [System.StringComparison]::Ordinal))
        if (-not $onTarget) {
            Write-Output 'Probe status       : not on target SSID'
        } else {
            $probeText = 'Failed'
            try {
                $probe = Get-ConnectivityStatus -ProbeUrl $probeUrl -ProbeIpUrl $probeIpUrl
                if ($null -ne $probe -and $null -ne $probe.Status) {
                    $probeText = [string]$probe.Status
                    if ($probeText -eq 'Captive' -and $null -ne $probe.PortalUrl -and -not [string]::IsNullOrWhiteSpace([string]$probe.PortalUrl)) {
                        $probeText = 'Captive (' + [string]$probe.PortalUrl + ')'
                    } elseif ($probeText -eq 'Failed' -and $null -ne $probe.Reason -and -not [string]::IsNullOrWhiteSpace([string]$probe.Reason)) {
                        $probeText = 'Failed (' + [string]$probe.Reason + ')'
                    }
                }
            } catch {
                $probeText = 'Failed (' + $_.Exception.Message + ')'
            }
            Write-Output ('Probe status       : ' + $probeText)
        }
    }

    $taskFound = $false
    try {
        $task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
        $taskFound = $true
        Write-Output ('Scheduled task     : ' + $taskName + ' (state: ' + [string]$task.State + ')')
    } catch {
        Write-Output ('Scheduled task     : ' + $taskName + ' (not available: ' + $_.Exception.Message + ')')
    }
    if ($taskFound) {
        try {
            $info = Get-ScheduledTaskInfo -TaskName $taskName -ErrorAction Stop
            $lastRun = 'never'
            if ($null -ne $info.LastRunTime) {
                try {
                    if ($info.LastRunTime.Year -gt 1999) { $lastRun = $info.LastRunTime.ToString('yyyy-MM-dd HH:mm:ss') }
                } catch {
                    $lastRun = 'unknown'
                }
            }
            $lastResult = 'unknown'
            if ($null -ne $info.LastTaskResult) {
                try {
                    $code = [uint32]$info.LastTaskResult
                    $lastResult = [string]$info.LastTaskResult + ' (0x' + $code.ToString('X8') + ')'
                } catch {
                    $lastResult = [string]$info.LastTaskResult
                }
            }
            Write-Output ('Task last run      : ' + $lastRun)
            Write-Output ('Task last result   : ' + $lastResult)
        } catch {
            Write-Output ('Task last run      : unavailable (' + $_.Exception.Message + ')')
        }
    }

    $credPath = ''
    if ($null -ne $paths.CredentialPath) { $credPath = [string]$paths.CredentialPath }
    $credPresent = $false
    if (-not [string]::IsNullOrWhiteSpace($credPath)) {
        try { $credPresent = Test-Path -LiteralPath $credPath -PathType Leaf } catch { $credPresent = $false }
    }
    if ($credPresent) {
        Write-Output ('Credentials file   : present (' + $credPath + ')')
    } else {
        Write-Output ('Credentials file   : missing (' + $credPath + ')')
    }

    $statePath = ''
    if ($null -ne $paths.StatePath) { $statePath = [string]$paths.StatePath }
    $state = $null
    if (-not [string]::IsNullOrWhiteSpace($statePath)) {
        try {
            if (Test-Path -LiteralPath $statePath -PathType Leaf) {
                $rawState = [System.IO.File]::ReadAllText($statePath, [System.Text.Encoding]::UTF8)
                if (-not [string]::IsNullOrWhiteSpace($rawState)) {
                    $state = $rawState | ConvertFrom-Json
                    if ($state -is [System.Array]) { $state = $null }
                }
            }
        } catch {
            $state = $null
        }
    }
    if ($null -eq $state) {
        Write-Output 'Last run state     : (no readable state.json yet)'
    } else {
        Write-Output ('Last status        : ' + [string](Get-StatusValue -Object $state -Name 'LastStatus' -Default 'unknown'))
        Write-Output ('Last SSID          : ' + [string](Get-StatusValue -Object $state -Name 'LastSsid' -Default 'unknown'))
        Write-Output ('Last signed in     : ' + [string](Get-StatusValue -Object $state -Name 'LastSignedInAt' -Default 'never'))
        Write-Output ('Learned portal     : ' + [string](Get-StatusValue -Object $state -Name 'LearnedPortalUrl' -Default 'none'))
        $errKey = [string](Get-StatusValue -Object $state -Name 'LastErrorKey' -Default '')
        $errAt = [string](Get-StatusValue -Object $state -Name 'LastErrorLoggedAt' -Default '')
        if ([string]::IsNullOrWhiteSpace($errKey)) {
            Write-Output 'Last error         : none'
        } else {
            Write-Output ('Last error         : ' + $errKey + ' at ' + $errAt)
        }
        Write-Output ('State updated      : ' + [string](Get-StatusValue -Object $state -Name 'UpdatedAt' -Default 'unknown'))
    }

    $logPath = ''
    if ($null -ne $paths.LogPath) { $logPath = [string]$paths.LogPath }
    if ([string]::IsNullOrWhiteSpace($logPath) -or -not (Test-Path -LiteralPath $logPath -PathType Leaf)) {
        Write-Output 'Recent log lines   : (no log file yet)'
    } else {
        $lines = @()
        $logReadable = $true
        try {
            $lines = @(Get-Content -LiteralPath $logPath -Tail 10 -ErrorAction Stop)
        } catch {
            $logReadable = $false
        }
        if (-not $logReadable) {
            Write-Output 'Recent log lines   : (log file could not be read)'
        } elseif ($lines.Count -eq 0) {
            Write-Output 'Recent log lines   : (log file is empty)'
        } else {
            Write-Output 'Recent log lines (last 10):'
            foreach ($line in $lines) {
                Write-Output ('  ' + [string]$line)
            }
        }
    }
}

try {
    Invoke-StatusReport
} catch {
    Write-Output ('NITC WiFi status failed: ' + $_.Exception.Message)
    $script:StatusExitCode = 1
}
exit $script:StatusExitCode

