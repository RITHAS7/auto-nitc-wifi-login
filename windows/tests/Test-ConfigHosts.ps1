# Test-ConfigHosts.ps1 - paths and allowed portal host unit tests.

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
Invoke-TestCase 'Get-NitcWifiPaths' {
    $oldLocalAppData = $env:LOCALAPPDATA
    $fakeRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('nitc-paths-' + [guid]::NewGuid().ToString('N'))
    try {
        $env:LOCALAPPDATA = $fakeRoot
        $p = Get-NitcWifiPaths
        Assert-NotNull $p 'paths object returned'
        $install = Join-Path $fakeRoot 'NitcWifi'
        Assert-Equal $install $p.InstallDir 'InstallDir'
        Assert-Equal (Join-Path $install 'config.json') $p.ConfigPath 'ConfigPath'
        Assert-Equal (Join-Path $install 'credentials.dat') $p.CredentialPath 'CredentialPath'
        Assert-Equal (Join-Path $install 'state.json') $p.StatePath 'StatePath'
        Assert-Equal (Join-Path $install 'logs') $p.LogDir 'LogDir'
        Assert-Equal (Join-Path $install 'logs\nitc-wifi.log') $p.LogPath 'LogPath'
        Assert-Equal 'NitcWifi-AutoLogin' $p.TaskName 'TaskName'

        $otherRoot = $fakeRoot + '-other'
        $env:LOCALAPPDATA = $otherRoot
        $p2 = Get-NitcWifiPaths
        Assert-Equal (Join-Path $otherRoot 'NitcWifi') $p2.InstallDir 'InstallDir uses LOCALAPPDATA at call time'
    } finally {
        $env:LOCALAPPDATA = $oldLocalAppData
    }
}

# ---------------------------------------------------------------------------
# Host rules
# ---------------------------------------------------------------------------
Invoke-TestCase 'Test-AllowedPortalHost' {
    $allowed = @(
        '10.0.0.1', '10.255.255.254', '172.16.0.1', '172.31.255.255',
        '192.168.0.1', '192.168.255.254', '127.0.0.1', '127.1.2.3',
        '169.254.0.1', '169.254.255.254',
        'nitc.ac.in', 'NITC.AC.IN', 'portal.nitc.ac.in', 'a.b.nitc.ac.in'
    )
    foreach ($h in $allowed) {
        Assert-True (Test-AllowedPortalHost -HostName $h) ("allowed host should pass: " + $h)
    }

    $denied = @(
        '8.8.8.8', '1.1.1.1', '172.15.255.255', '172.32.0.1', '11.0.0.1',
        '192.169.1.1', '100.64.0.1', 'evil.com', 'nitc.ac.in.evil.com',
        'evilnitc.ac.in', 'not a host', '::1', '2001:db8::1', ''
    )
    foreach ($h in $denied) {
        Assert-False (Test-AllowedPortalHost -HostName $h) ("denied host should fail: [" + $h + "]")
    }
    Assert-False (Test-AllowedPortalHost -HostName $null) 'null host should fail'
    Assert-False (Test-AllowedPortalHost -HostName 'portal.example.test') 'unknown host without extra hosts should fail'

    Assert-True (Test-AllowedPortalHost -HostName 'portal.example.test' -ExtraHosts @('PORTAL.EXAMPLE.TEST')) 'extra host exact match case-insensitive'
    Assert-True (Test-AllowedPortalHost -HostName 'my-portal.internal' -ExtraHosts @('other.test', 'my-portal.internal')) 'extra host second entry match'
    Assert-False (Test-AllowedPortalHost -HostName 'sub.portal.example.test' -ExtraHosts @('portal.example.test')) 'extra host is exact, not suffix'
    Assert-False (Test-AllowedPortalHost -HostName 'other.example.test' -ExtraHosts @('portal.example.test')) 'non-matching extra host fails'
}
