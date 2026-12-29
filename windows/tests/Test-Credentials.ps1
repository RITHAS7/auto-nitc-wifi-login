# Test-Credentials.ps1 - DPAPI credential round-trip unit tests.

# ---------------------------------------------------------------------------
# DPAPI credentials roundtrip
# ---------------------------------------------------------------------------
Invoke-TestCase 'Save-NitcWifiCredentials and Read-NitcWifiCredentials' {
    $tempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('nitc-dpapi-' + [guid]::NewGuid().ToString('N'))
    try {
        $credPath = Join-Path $tempRoot 'nested\credentials.dat'
        Save-NitcWifiCredentials -Path $credPath -Username 'nitcuser' -Password 'S3cret!& pass'
        Assert-True (Test-Path -LiteralPath $credPath) 'credentials file created including parent dir'
        $raw = [System.IO.File]::ReadAllText($credPath)
        Assert-False ($raw.Contains('nitcuser')) 'credentials file contains no plaintext username'
        Assert-False ($raw.Contains('S3cret')) 'credentials file contains no plaintext password'
        Assert-True ($raw.Length -gt 0) 'credentials file not empty'

        $cred = Read-NitcWifiCredentials -Path $credPath
        Assert-NotNull $cred 'credentials object returned'
        if ($null -ne $cred) {
            Assert-Equal 'nitcuser' $cred.Username 'roundtrip username'
            Assert-Equal 'S3cret!& pass' $cred.Password 'roundtrip password'
        }

        $missingThrew = $false
        try {
            $null = Read-NitcWifiCredentials -Path (Join-Path $tempRoot 'missing.dat')
        } catch {
            $missingThrew = $true
        }
        Assert-True $missingThrew 'missing credentials file throws'

        $badPath = Join-Path $tempRoot 'bad.dat'
        [System.IO.File]::WriteAllText($badPath, 'not-a-valid-dpapi-blob')
        $corruptThrew = $false
        try {
            $null = Read-NitcWifiCredentials -Path $badPath
        } catch {
            $corruptThrew = $true
        }
        Assert-True $corruptThrew 'corrupt credentials file throws'
    } finally {
        if (Test-Path -LiteralPath $tempRoot) {
            Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
        }
        Assert-False (Test-Path -LiteralPath $tempRoot) 'temp folder deleted after test'
    }
}
