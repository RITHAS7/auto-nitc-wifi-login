#requires -Version 5.1
# NitcWifi.ps1 - scheduled task entry point for NITC WiFi Auto Login.
# ASCII only. Windows PowerShell 5.1 compatible. No parameters required.

$ErrorActionPreference = 'Stop'

$script:Paths = $null
$script:Config = $null
$script:State = $null
$script:Mutex = $null
$script:MutexAcquired = $false
$script:ModuleLoaded = $false
$script:ExitCode = 0
$script:StatusLine = 'NITC WiFi: no action taken.'
$script:DefaultProbeUrl = 'http://connectivitycheck.gstatic.com/generate_204'
$script:DefaultProbeIpUrl = 'http://1.1.1.1/'
$script:UtcFormat = 'o'

function ConvertTo-LogText {
    param([object]$Value)
    if ($null -eq $Value) { return '' }
    $text = [string]$Value
    $text = $text -replace '[\r\n\t]+', ' '
    $text = $text -replace '\s{2,}', ' '
    $text = $text.Trim()
    $text = $text -replace '(?i)(password|passwd|pwd|auth_pass)=([^&\s]+)', '$1=***'
    if ($text.Length -gt 300) { $text = $text.Substring(0, 300) + '...' }
    return $text
}

function Write-FallbackLog {
    param([string]$Level, [string]$Message)
    try {
        $base = $env:LOCALAPPDATA
        if ([string]::IsNullOrWhiteSpace($base)) { $base = $env:TEMP }
        if ([string]::IsNullOrWhiteSpace($base)) { return }
        $dir = Join-Path $base 'NitcWifi\logs'
        [void][System.IO.Directory]::CreateDirectory($dir)
        $path = Join-Path $dir 'nitc-wifi.log'
        $safe = ConvertTo-LogText $Message
        $line = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss') + ' [' + $Level + '] ' + $safe
        $enc = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::AppendAllText($path, ($line + [Environment]::NewLine), $enc)
    } catch {
        # Never let logging failures escape.
    }
}

function Write-CompatLog {
    param([string]$Level, [string]$Message)
    $safe = ConvertTo-LogText $Message
    if ([string]::IsNullOrEmpty($safe)) { return }
    if ($script:ModuleLoaded -and $null -ne $script:Paths -and -not [string]::IsNullOrWhiteSpace([string]$script:Paths.LogPath)) {
        try {
            $null = Write-NitcWifiLog -Message $safe -Level $Level -LogPath ([string]$script:Paths.LogPath)
            return
        } catch {
        }
    }
    Write-FallbackLog -Level $Level -Message $safe
}

function New-DefaultState {
    return [pscustomobject]@{
        LastStatus = $null
        LastSsid = $null
        LearnedPortalUrl = $null
        LastErrorKey = $null
        LastErrorLoggedAt = $null
        LastSignedInAt = $null
        UpdatedAt = $null
    }
}

function Read-RunState {
    param([string]$Path)
    $state = New-DefaultState
    if ([string]::IsNullOrWhiteSpace($Path)) { return $state }
    try {
        if (-not [System.IO.File]::Exists($Path)) { return $state }
        $raw = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
        if ([string]::IsNullOrWhiteSpace($raw)) { return $state }
        $obj = $raw | ConvertFrom-Json
        if ($null -eq $obj -or $obj -is [System.Array]) { return $state }
        foreach ($name in @('LastStatus', 'LastSsid', 'LearnedPortalUrl', 'LastErrorKey', 'LastErrorLoggedAt', 'LastSignedInAt', 'UpdatedAt')) {
            $prop = $obj.PSObject.Properties[$name]
            if ($null -ne $prop -and $null -ne $prop.Value) {
                $val = [string]$prop.Value
                if ($val.Length -gt 0) { $state.$name = $val }
            }
        }
    } catch {
    }
    return $state
}

function Save-RunState {
    if ($null -eq $script:State -or $null -eq $script:Paths -or [string]::IsNullOrWhiteSpace([string]$script:Paths.StatePath)) { return }
    try {
        $script:State.UpdatedAt = [DateTime]::UtcNow.ToString($script:UtcFormat, [System.Globalization.CultureInfo]::InvariantCulture)
        $json = $script:State | ConvertTo-Json -Depth 5
        $path = [string]$script:Paths.StatePath
        $dir = [System.IO.Path]::GetDirectoryName($path)
        if (-not [string]::IsNullOrWhiteSpace($dir)) { [void][System.IO.Directory]::CreateDirectory($dir) }
        $tmp = $path + '.tmp'
        $enc = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText($tmp, $json, $enc)
        Move-Item -LiteralPath $tmp -Destination $path -Force -ErrorAction Stop
    } catch {
        # State persistence failures must never break a run.
    }
}

function Test-RecentTimestamp {
    param([object]$Timestamp, [int]$Minutes)
    if ($null -eq $Timestamp) { return $false }
    $text = [string]$Timestamp
    if ([string]::IsNullOrWhiteSpace($text)) { return $false }
    try {
        $dt = [DateTime]::Parse($text, [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::RoundtripKind)
        $age = ([DateTime]::UtcNow - $dt.ToUniversalTime()).TotalMinutes
        if ($age -lt 0) { return $false }
        return ($age -lt $Minutes)
    } catch {
        return $false
    }
}

function Write-DedupLog {
    param([string]$Level, [string]$Message, [string]$ErrorKey, [int]$WindowMinutes = 15)
    if ($null -ne $script:State -and -not [string]::IsNullOrEmpty($ErrorKey)) {
        if ($script:State.LastErrorKey -eq $ErrorKey -and (Test-RecentTimestamp -Timestamp $script:State.LastErrorLoggedAt -Minutes $WindowMinutes)) {
            return
        }
    }
    Write-CompatLog -Level $Level -Message $Message
    if ($null -ne $script:State -and -not [string]::IsNullOrEmpty($ErrorKey)) {
        $script:State.LastErrorKey = $ErrorKey
        $script:State.LastErrorLoggedAt = [DateTime]::UtcNow.ToString($script:UtcFormat, [System.Globalization.CultureInfo]::InvariantCulture)
    }
}

function Clear-ErrorState {
    if ($null -ne $script:State) {
        $script:State.LastErrorKey = $null
        $script:State.LastErrorLoggedAt = $null
    }
}

function Set-RunStatus {
    param([string]$Status, [object]$Ssid)
    if ($null -ne $script:State) {
        $script:State.LastStatus = $Status
        if ($null -eq $Ssid -or [string]::IsNullOrEmpty([string]$Ssid)) {
            $script:State.LastSsid = $null
        } else {
            $script:State.LastSsid = [string]$Ssid
        }
    }
}

function Test-HttpUri {
    param([object]$Url)
    if ($null -eq $Url) { return $false }
    $text = [string]$Url
    if ([string]::IsNullOrWhiteSpace($text)) { return $false }
    try {
        $uri = [System.Uri]$text
        if (-not $uri.IsAbsoluteUri) { return $false }
        if ($uri.Scheme -ne 'http' -and $uri.Scheme -ne 'https') { return $false }
        if ([string]::IsNullOrWhiteSpace($uri.Host)) { return $false }
        return $true
    } catch {
        return $false
    }
}

function Test-HostAllowedByCore {
    param([string]$HostName, $AllowedHosts)
    if ([string]::IsNullOrWhiteSpace($HostName)) { return $false }
    $extra = @()
    if ($null -ne $AllowedHosts) { $extra = @($AllowedHosts) }
    if ($extra.Count -gt 0) {
        return [bool](Test-AllowedPortalHost -HostName $HostName -ExtraHosts $extra)
    }
    return [bool](Test-AllowedPortalHost -HostName $HostName)
}

function Get-RunConfig {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path) -or -not [System.IO.File]::Exists($Path)) { throw 'config.json not found.' }
    $raw = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
    if ([string]::IsNullOrWhiteSpace($raw)) { throw 'config.json is empty.' }
    $cfg = $raw | ConvertFrom-Json
    if ($null -eq $cfg -or $cfg -is [System.Array]) { throw 'config.json is not a valid JSON object.' }

    $ssid = ''
    $prop = $cfg.PSObject.Properties['Ssid']
    if ($null -ne $prop -and $null -ne $prop.Value) { $ssid = [string]$prop.Value }
    if ([string]::IsNullOrWhiteSpace($ssid)) { throw 'config.json is missing the SSID.' }

    $profileName = ''
    $prop = $cfg.PSObject.Properties['ProfileName']
    if ($null -ne $prop -and $null -ne $prop.Value) { $profileName = [string]$prop.Value }
    if ([string]::IsNullOrWhiteSpace($profileName)) { $profileName = $ssid }

    $portalUrl = ''
    $prop = $cfg.PSObject.Properties['PortalUrl']
    if ($null -ne $prop -and $null -ne $prop.Value) { $portalUrl = [string]$prop.Value }
    if (-not (Test-HttpUri $portalUrl)) { throw 'config.json PortalUrl is missing or invalid.' }

    $probeUrl = ''
    $prop = $cfg.PSObject.Properties['ProbeUrl']
    if ($null -ne $prop -and $null -ne $prop.Value) { $probeUrl = [string]$prop.Value }
    if (-not (Test-HttpUri $probeUrl)) { $probeUrl = $script:DefaultProbeUrl }

    $probeIpUrl = ''
    $prop = $cfg.PSObject.Properties['ProbeIpUrl']
    if ($null -ne $prop -and $null -ne $prop.Value) { $probeIpUrl = [string]$prop.Value }
    if (-not (Test-HttpUri $probeIpUrl)) { $probeIpUrl = $script:DefaultProbeIpUrl }

    $activeConnect = $false
    $prop = $cfg.PSObject.Properties['ActiveConnect']
    if ($null -ne $prop -and $null -ne $prop.Value) {
        if ($prop.Value -is [bool]) { $activeConnect = [bool]$prop.Value }
        elseif ([string]$prop.Value -ieq 'true') { $activeConnect = $true }
    }

    return [pscustomobject]@{
        Ssid = $ssid
        ProfileName = $profileName
        PortalUrl = $portalUrl
        ProbeUrl = $probeUrl
        ProbeIpUrl = $probeIpUrl
        ActiveConnect = $activeConnect
    }
}

function Get-AllowedPortalHosts {
    param($Config, $State)
    $list = New-Object -TypeName 'System.Collections.Generic.List[string]'
    $seen = New-Object -TypeName 'System.Collections.Generic.HashSet[string]' -ArgumentList ([System.StringComparer]::OrdinalIgnoreCase)
    $configHost = ''
    if ($null -ne $Config -and (Test-HttpUri $Config.PortalUrl)) {
        try {
            $uri = [System.Uri]([string]$Config.PortalUrl)
            if (-not [string]::IsNullOrWhiteSpace($uri.Host)) {
                $configHost = $uri.Host
                if ($seen.Add($configHost)) { [void]$list.Add($configHost) }
            }
        } catch {
        }
    }
    if ($null -ne $State -and (Test-HttpUri $State.LearnedPortalUrl)) {
        try {
            $uri = [System.Uri]([string]$State.LearnedPortalUrl)
            $extra = @()
            if (-not [string]::IsNullOrWhiteSpace($configHost)) { $extra = @($configHost) }
            if (Test-HostAllowedByCore -HostName $uri.Host -AllowedHosts $extra) {
                if ($seen.Add($uri.Host)) { [void]$list.Add($uri.Host) }
            }
        } catch {
        }
    }
    return @($list)
}

function Add-PortalCandidate {
    param($List, $Seen, [string]$Url)
    if ([string]::IsNullOrWhiteSpace($Url)) { return }
    try {
        $uri = [System.Uri]$Url
        if (-not $uri.IsAbsoluteUri) { return }
        if ($uri.Scheme -ne 'http' -and $uri.Scheme -ne 'https') { return }
        if ([string]::IsNullOrWhiteSpace($uri.Host)) { return }
        $normalized = $uri.AbsoluteUri
        if ($Seen.Add($normalized)) { [void]$List.Add($normalized) }
    } catch {
    }
}

function Get-PortalCandidates {
    param($Config, $State, [string]$InterfaceAlias, $AllowedHosts)
    $list = New-Object -TypeName 'System.Collections.Generic.List[string]'
    $seen = New-Object -TypeName 'System.Collections.Generic.HashSet[string]' -ArgumentList ([System.StringComparer]::OrdinalIgnoreCase)

    if ($null -ne $State -and (Test-HttpUri $State.LearnedPortalUrl)) {
        try {
            $lu = [System.Uri]([string]$State.LearnedPortalUrl)
            if (Test-HostAllowedByCore -HostName $lu.Host -AllowedHosts $AllowedHosts) {
                Add-PortalCandidate -List $list -Seen $seen -Url ([string]$State.LearnedPortalUrl)
            }
        } catch {
        }
    }
    Add-PortalCandidate -List $list -Seen $seen -Url ([string]$Config.PortalUrl)

    $addresses = New-Object -TypeName 'System.Collections.Generic.List[string]'
    $addressSeen = New-Object -TypeName 'System.Collections.Generic.HashSet[string]' -ArgumentList ([System.StringComparer]::OrdinalIgnoreCase)
    if (-not [string]::IsNullOrWhiteSpace($InterfaceAlias)) {
        try {
            $routes = @(Get-NetRoute -InterfaceAlias $InterfaceAlias -DestinationPrefix '0.0.0.0/0' -ErrorAction Stop)
            foreach ($route in $routes) {
                if ($null -eq $route.NextHop) { continue }
                [System.Net.IPAddress]$parsedRoute = $null
                if ([System.Net.IPAddress]::TryParse(([string]$route.NextHop).Trim(), [ref]$parsedRoute)) {
                    if ($parsedRoute.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork) {
                        $addr = $parsedRoute.ToString()
                        if ($addr -ne '0.0.0.0' -and $addressSeen.Add($addr)) { [void]$addresses.Add($addr) }
                    }
                }
            }
        } catch {
        }
        try {
            $dnsEntries = @(Get-DnsClientServerAddress -InterfaceAlias $InterfaceAlias -AddressFamily IPv4 -ErrorAction Stop)
            foreach ($entry in $dnsEntries) {
                foreach ($server in @($entry.ServerAddresses)) {
                    if ($null -eq $server) { continue }
                    [System.Net.IPAddress]$parsedDns = $null
                    if ([System.Net.IPAddress]::TryParse(([string]$server).Trim(), [ref]$parsedDns)) {
                        if ($parsedDns.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork) {
                            $addr = $parsedDns.ToString()
                            if ($addr -ne '0.0.0.0' -and $addressSeen.Add($addr)) { [void]$addresses.Add($addr) }
                        }
                    }
                }
            }
        } catch {
        }
    }
    foreach ($addr in $addresses) {
        Add-PortalCandidate -List $list -Seen $seen -Url ('http://' + $addr + ':8002/')
        Add-PortalCandidate -List $list -Seen $seen -Url ('http://' + $addr + ':8000/')
        Add-PortalCandidate -List $list -Seen $seen -Url ('http://' + $addr + '/')
    }
    return @($list)
}

function Invoke-Main {
    try {
        $null = Import-Module (Join-Path $PSScriptRoot 'NitcWifi.Core.psm1') -Force -ErrorAction Stop
        $script:ModuleLoaded = $true
    } catch {
        throw ('Could not load NitcWifi.Core.psm1: ' + $_.Exception.Message)
    }

    $script:Paths = Get-NitcWifiPaths
    if ($null -eq $script:Paths) { throw 'Get-NitcWifiPaths returned no paths.' }

    # Named mutex so overlapping task runs do not race.
    $mutex = New-Object -TypeName System.Threading.Mutex -ArgumentList @($false, 'Local\NitcWifi-AutoLogin')
    $script:Mutex = $mutex
    $acquired = $false
    try {
        $acquired = $mutex.WaitOne(0)
    } catch [System.Threading.AbandonedMutexException] {
        $acquired = $true
    }
    if (-not $acquired) {
        $script:StatusLine = 'NITC WiFi: another run is already in progress.'
        $script:ExitCode = 0
        return
    }
    $script:MutexAcquired = $true

    try {
        $config = Get-RunConfig -Path ([string]$script:Paths.ConfigPath)
    } catch {
        Write-CompatLog -Level 'ERROR' -Message ('Configuration error: ' + (ConvertTo-LogText $_.Exception.Message))
        $script:StatusLine = 'NITC WiFi: configuration error.'
        $script:ExitCode = 1
        return
    }
    $script:Config = $config

    try {
        $creds = Read-NitcWifiCredentials -Path ([string]$script:Paths.CredentialPath)
    } catch {
        Write-CompatLog -Level 'ERROR' -Message ('Credential error: ' + (ConvertTo-LogText $_.Exception.Message))
        $script:StatusLine = 'NITC WiFi: credential error.'
        $script:ExitCode = 1
        return
    }
    $username = ''
    $password = ''
    if ($null -ne $creds) {
        $uProp = $creds.PSObject.Properties['Username']
        if ($null -ne $uProp -and $null -ne $uProp.Value) { $username = [string]$uProp.Value }
        $pProp = $creds.PSObject.Properties['Password']
        if ($null -ne $pProp -and $null -ne $pProp.Value) { $password = [string]$pProp.Value }
    }
    if ([string]::IsNullOrEmpty($username)) {
        Write-CompatLog -Level 'ERROR' -Message 'Credential error: stored credentials are incomplete.'
        $script:StatusLine = 'NITC WiFi: credential error.'
        $script:ExitCode = 1
        return
    }

    $script:State = Read-RunState -Path ([string]$script:Paths.StatePath)

    $adapter = $null
    try { $adapter = Get-WifiAdapter } catch { $adapter = $null }
    $iface = ''
    if ($null -ne $adapter -and $null -ne $adapter.Name) { $iface = [string]$adapter.Name }
    if ([string]::IsNullOrWhiteSpace($iface)) {
        Write-DedupLog -Level 'WARN' -Message 'No Wi-Fi adapter found.' -ErrorKey 'no-adapter' -WindowMinutes 15
        $script:StatusLine = 'NITC WiFi: no Wi-Fi adapter found.'
        $script:ExitCode = 0
        return
    }

    $targetSsid = [string]$config.Ssid
    $conn = $null
    try { $conn = Get-WifiConnection -InterfaceAlias $iface } catch { $conn = $null }
    $currentSsid = ''
    if ($null -ne $conn -and $null -ne $conn.Ssid) { $currentSsid = [string]$conn.Ssid }
    $onTarget = ((-not [string]::IsNullOrEmpty($currentSsid)) -and [string]::Equals($currentSsid, $targetSsid, [System.StringComparison]::Ordinal))

    if (-not $onTarget) {
        $elevated = $false
        try { $elevated = [bool](Test-IsElevated) } catch { $elevated = $false }
        if ($config.ActiveConnect -and $elevated) {
            $visible = @()
            try { $visible = @(Get-VisibleSsids -InterfaceAlias $iface) } catch { $visible = @() }
            $seenTarget = $false
            foreach ($candidateSsid in $visible) {
                if ($null -eq $candidateSsid) { continue }
                if ([string]::Equals([string]$candidateSsid, $targetSsid, [System.StringComparison]::OrdinalIgnoreCase)) {
                    $seenTarget = $true
                    break
                }
            }
            if ($seenTarget) {
                Write-CompatLog -Level 'INFO' -Message ('Connecting to ' + $targetSsid + ' on ' + $iface + '.')
                $connectResult = $null
                try {
                    $connectResult = Connect-NitcWifi -Ssid $targetSsid -ProfileName ([string]$config.ProfileName) -InterfaceAlias $iface -TimeoutSec 15
                } catch {
                    $connectResult = $null
                }
                if ($null -ne $connectResult -and $connectResult.Connected -eq $true) {
                    Write-CompatLog -Level 'INFO' -Message ('Connected to ' + $targetSsid + '.')
                } else {
                    $reason = 'connection timed out'
                    if ($null -ne $connectResult -and $null -ne $connectResult.Message) {
                        $text = ConvertTo-LogText $connectResult.Message
                        if (-not [string]::IsNullOrEmpty($text)) { $reason = $text }
                    }
                    Write-DedupLog -Level 'WARN' -Message ('Could not connect to ' + $targetSsid + ': ' + $reason) -ErrorKey 'connect-failed' -WindowMinutes 15
                }
                try { $conn = Get-WifiConnection -InterfaceAlias $iface } catch { $conn = $null }
                $currentSsid = ''
                if ($null -ne $conn -and $null -ne $conn.Ssid) { $currentSsid = [string]$conn.Ssid }
                $onTarget = ((-not [string]::IsNullOrEmpty($currentSsid)) -and [string]::Equals($currentSsid, $targetSsid, [System.StringComparison]::Ordinal))
            } else {
                Write-DedupLog -Level 'WARN' -Message ($targetSsid + ' is not in range.') -ErrorKey 'ssid-not-visible' -WindowMinutes 15
            }
        }
    }

    if (-not $onTarget) {
        $currentDisplay = 'none'
        $storedSsid = $null
        if (-not [string]::IsNullOrEmpty($currentSsid)) {
            $currentDisplay = $currentSsid
            $storedSsid = $currentSsid
        }
        $previousStatus = ''
        $previousSsid = ''
        if ($null -ne $script:State) {
            if ($null -ne $script:State.LastStatus) { $previousStatus = [string]$script:State.LastStatus }
            if ($null -ne $script:State.LastSsid) { $previousSsid = [string]$script:State.LastSsid }
        }
        if ($previousStatus -ne 'NotConnected' -or $previousSsid -ne $currentSsid) {
            Write-CompatLog -Level 'INFO' -Message ('Waiting for ' + $targetSsid + ' (current: ' + $currentDisplay + ').')
        }
        Set-RunStatus -Status 'NotConnected' -Ssid $storedSsid
        $script:StatusLine = 'NITC WiFi: waiting for ' + $targetSsid + ' (current: ' + $currentDisplay + ').'
        $script:ExitCode = 0
        return
    }

    # On the target SSID: probe connectivity.
    $previousStatus = ''
    if ($null -ne $script:State -and $null -ne $script:State.LastStatus) { $previousStatus = [string]$script:State.LastStatus }

    $probe = $null
    try {
        $probe = Get-ConnectivityStatus -ProbeUrl ([string]$config.ProbeUrl) -ProbeIpUrl ([string]$config.ProbeIpUrl)
    } catch {
        $probe = [pscustomobject]@{
            Status = 'Failed'
            PortalUrl = $null
            Body = $null
            Reason = ('probe error: ' + (ConvertTo-LogText $_.Exception.Message))
            ProbeUrl = [string]$config.ProbeUrl
        }
    }
    $probeStatus = ''
    $probeReason = ''
    $probePortalUrl = ''
    if ($null -ne $probe) {
        if ($null -ne $probe.Status) { $probeStatus = [string]$probe.Status }
        if ($null -ne $probe.Reason) { $probeReason = [string]$probe.Reason }
        if ($null -ne $probe.PortalUrl) { $probePortalUrl = [string]$probe.PortalUrl }
    }
    if ([string]::IsNullOrWhiteSpace($probeStatus)) {
        $probeStatus = 'Failed'
        if ([string]::IsNullOrWhiteSpace($probeReason)) { $probeReason = 'no probe result' }
    }

    if ($probeStatus -eq 'Online') {
        if ($previousStatus -ne 'Online') {
            Write-CompatLog -Level 'INFO' -Message ('Online on ' + $targetSsid + '.')
        }
        Clear-ErrorState
        Set-RunStatus -Status 'Online' -Ssid $targetSsid
        $script:StatusLine = 'NITC WiFi: online on ' + $targetSsid + '.'
        $script:ExitCode = 0
        return
    }

    $allowedHosts = @()
    try { $allowedHosts = @(Get-AllowedPortalHosts -Config $config -State $script:State) } catch { $allowedHosts = @() }

    $portalUrl = ''
    if ($probeStatus -eq 'Captive' -and (Test-HttpUri $probePortalUrl)) {
        $allowed = $false
        try {
            $pu = [System.Uri]$probePortalUrl
            if (Test-HostAllowedByCore -HostName $pu.Host -AllowedHosts $allowedHosts) { $allowed = $true }
        } catch {
            $allowed = $false
        }
        if ($allowed) { $portalUrl = $probePortalUrl }
    }

    if ([string]::IsNullOrWhiteSpace($portalUrl)) {
        $candidates = @()
        try {
            $candidates = @(Get-PortalCandidates -Config $config -State $script:State -InterfaceAlias $iface -AllowedHosts $allowedHosts)
        } catch {
            $candidates = @()
        }
        $found = $null
        if ($candidates.Count -gt 0) {
            try {
                $findParams = @{ CandidateUrls = $candidates; TimeoutMs = 4000 }
                if ($allowedHosts.Count -gt 0) { $findParams['AllowedHosts'] = $allowedHosts }
                $found = Find-NitcPortal @findParams
            } catch {
                $found = $null
            }
        }
        if ($null -ne $found -and (Test-HttpUri ([string]$found.Url))) {
            $portalUrl = [string]$found.Url
        } elseif ($probeStatus -eq 'Captive' -and (Test-HttpUri $probePortalUrl)) {
            # Leave the unvalidated URL for Invoke-PortalLogin to refuse; it never sends credentials there.
            $portalUrl = $probePortalUrl
        }
    }

    if ([string]::IsNullOrWhiteSpace($portalUrl)) {
        $reasonText = 'unknown'
        if (-not [string]::IsNullOrWhiteSpace($probeReason)) { $reasonText = ConvertTo-LogText $probeReason }
        Write-DedupLog -Level 'WARN' -Message ('No internet and no login portal reachable (' + $reasonText + ').') -ErrorKey 'no-portal' -WindowMinutes 15
        Set-RunStatus -Status 'Failed' -Ssid $targetSsid
        $script:StatusLine = 'NITC WiFi: offline; no login portal reachable.'
        $script:ExitCode = 0
        return
    }

    $login = $null
    try {
        $loginParams = @{
            PortalUrl = $portalUrl
            Username = $username
            Password = $password
            FallbackPfsenseUrl = [string]$config.PortalUrl
            ProbeUrl = [string]$config.ProbeUrl
            ProbeIpUrl = [string]$config.ProbeIpUrl
        }
        if ($allowedHosts.Count -gt 0) { $loginParams['AllowedHosts'] = $allowedHosts }
        $login = Invoke-PortalLogin @loginParams
    } catch {
        $login = [pscustomobject]@{ Success = $false; Message = 'Login request failed.'; PageUrl = $null; Submitted = $false }
    }
    if ($null -eq $login) {
        $login = [pscustomobject]@{ Success = $false; Message = 'Login returned no result.'; PageUrl = $null; Submitted = $false }
    }

    if ($login.Success -eq $true) {
        Write-CompatLog -Level 'INFO' -Message ('Signed in to ' + $targetSsid + '.')
        $pageUrl = ''
        if ($null -ne $login.PageUrl) { $pageUrl = [string]$login.PageUrl }
        if ((Test-HttpUri $pageUrl) -and $null -ne $script:State) {
            try {
                $pageUri = [System.Uri]$pageUrl
                if (Test-HostAllowedByCore -HostName $pageUri.Host -AllowedHosts $allowedHosts) {
                    $script:State.LearnedPortalUrl = $pageUri.AbsoluteUri
                }
            } catch {
            }
        }
        if ($null -ne $script:State) {
            $script:State.LastSignedInAt = [DateTime]::UtcNow.ToString($script:UtcFormat, [System.Globalization.CultureInfo]::InvariantCulture)
        }
        Clear-ErrorState
        Set-RunStatus -Status 'Online' -Ssid $targetSsid
        $script:StatusLine = 'NITC WiFi: signed in to ' + $targetSsid + '.'
        $script:ExitCode = 0
        return
    }

    $message = 'Login failed.'
    if ($null -ne $login.Message) {
        $candidateText = ConvertTo-LogText $login.Message
        if (-not [string]::IsNullOrEmpty($candidateText)) { $message = $candidateText }
    }
    Write-DedupLog -Level 'WARN' -Message ('Login failed: ' + $message) -ErrorKey 'login-failed' -WindowMinutes 10
    Set-RunStatus -Status 'LoginFailed' -Ssid $targetSsid
    $script:StatusLine = 'NITC WiFi: login failed: ' + $message
    $script:ExitCode = 1
}

try {
    Invoke-Main
} catch {
    $errText = 'Unexpected error: ' + (ConvertTo-LogText $_.Exception.Message)
    Write-CompatLog -Level 'ERROR' -Message $errText
    $script:ExitCode = 1
    $script:StatusLine = 'NITC WiFi: unexpected error.'
} finally {
    try { Save-RunState } catch { }
    if ($script:MutexAcquired -and $null -ne $script:Mutex) {
        try { $script:Mutex.ReleaseMutex() } catch { }
    }
    if ($null -ne $script:Mutex) {
        try { $script:Mutex.Dispose() } catch { }
    }
}

Write-Output $script:StatusLine
exit $script:ExitCode



