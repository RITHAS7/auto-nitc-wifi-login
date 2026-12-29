# Run-Integration.ps1 - integration tests against tests/mock_portal.py
# Windows PowerShell 5.1, no Pester, ASCII only.
# Usage: start "python3 tests/mock_portal.py" then run this script.

param(
    [string]$MockBaseUrl = 'http://127.0.0.1:18080'
)

$ErrorActionPreference = 'Stop'
$MockBaseUrl = $MockBaseUrl.TrimEnd('/')

$script:Passed = 0
$script:Failed = 0
$script:Failures = New-Object System.Collections.ArrayList
$script:Username = 'nitcuser'
$script:Password = 'S3cret!& pass'
$script:WrongPassword = 'WrongPass!&'
$script:DeadProbeUrl = 'http://127.0.0.1:1/'

function Add-Pass {
    $script:Passed++
}

function Add-Fail {
    param([string]$Message)
    $script:Failed++
    [void]$script:Failures.Add($Message)
    Write-Host ("FAIL: " + $Message)
}

function Assert-True {
    param($Condition, [string]$Message)
    if ($Condition) { Add-Pass } else { Add-Fail $Message }
}

function Assert-False {
    param($Condition, [string]$Message)
    if (-not $Condition) { Add-Pass } else { Add-Fail $Message }
}

function Assert-Equal {
    param($Expected, $Actual, [string]$Message)
    if ($Expected -eq $Actual) {
        Add-Pass
    } else {
        Add-Fail ($Message + " (expected [" + $Expected + "], actual [" + $Actual + "])")
    }
}

function Assert-Match {
    param([string]$Pattern, [string]$Actual, [string]$Message)
    if ($Actual -match $Pattern) { Add-Pass } else { Add-Fail ($Message + " (value [" + $Actual + "] did not match /" + $Pattern + "/)") }
}

function Assert-Null {
    param($Actual, [string]$Message)
    if ($null -eq $Actual) { Add-Pass } else { Add-Fail ($Message + " (actual [" + $Actual + "])") }
}

function Assert-NotNull {
    param($Actual, [string]$Message)
    if ($null -ne $Actual) { Add-Pass } else { Add-Fail ($Message + " (was null)") }
}

function Reset-Mock {
    param([string]$Scenario)
    $uri = $MockBaseUrl + '/reset'
    if (-not [string]::IsNullOrEmpty($Scenario)) {
        $uri = $uri + '?scenario=' + [uri]::EscapeDataString($Scenario)
    }
    $request = [System.Net.HttpWebRequest]::Create($uri)
    $request.Method = 'POST'
    $request.Proxy = $null
    $request.Timeout = 10000
    $response = $request.GetResponse()
    try {
        $stream = $response.GetResponseStream()
        if ($null -ne $stream) {
            $reader = New-Object System.IO.StreamReader($stream)
            $null = $reader.ReadToEnd()
            $reader.Close()
        }
    } finally {
        $response.Close()
    }
}

function Invoke-Case {
    param([string]$Name, [scriptblock]$Body)
    Write-Host ("--- " + $Name)
    try {
        Reset-Mock
        & $Body
    } catch {
        Add-Fail ($Name + " threw: " + $_.Exception.Message)
    }
}

function Get-ProbeUrl {
    param([string]$Scenario)
    return $MockBaseUrl + '/' + $Scenario + '/generate_204'
}

function Get-Probe {
    param([string]$Scenario)
    return Get-ConnectivityStatus -ProbeUrl (Get-ProbeUrl $Scenario) -ProbeIpUrl $script:DeadProbeUrl -TimeoutMs 4000 -Retries 0 -RetryDelayMs 50
}

function Invoke-Login {
    param(
        [string]$PortalUrl,
        [string]$Scenario,
        [string]$FallbackUrl = '',
        [string]$PasswordToUse = $script:Password
    )
    $loginParams = @{
        PortalUrl = $PortalUrl
        Username = $script:Username
        Password = $PasswordToUse
        AllowedHosts = @('127.0.0.1')
        ProbeUrl = (Get-ProbeUrl $Scenario)
        ProbeIpUrl = $script:DeadProbeUrl
        TimeoutMs = 5000
        VerifyDelayMs = 150
    }
    if ($FallbackUrl -ne '') {
        $loginParams['FallbackPfsenseUrl'] = $FallbackUrl
    }
    return Invoke-PortalLogin @loginParams
}

function Assert-ProbeStatus {
    param($Probe, [string]$ExpectedStatus, [string]$ExpectedPortalUrl, [string]$Label)
    Assert-NotNull $Probe ($Label + ' probe result')
    if ($null -eq $Probe) { return }
    Assert-Equal $ExpectedStatus $Probe.Status ($Label + ' probe status')
    if ($ExpectedStatus -eq 'Online') {
        Assert-True ([string]::IsNullOrEmpty($Probe.PortalUrl)) ($Label + ' probe PortalUrl empty when online')
    } elseif ($ExpectedPortalUrl -ne '') {
        Assert-Equal $ExpectedPortalUrl $Probe.PortalUrl ($Label + ' probe PortalUrl')
    }
}

# ---------------------------------------------------------------------------
# Load Core and verify the mock is reachable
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

try {
    Reset-Mock
} catch {
    Write-Host ("ERROR: Mock portal is not reachable at " + $MockBaseUrl + ": " + $_.Exception.Message)
    Write-Host "Start it first with: python3 tests/mock_portal.py"
    exit 1
}

# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------
Invoke-Case 'online probe' {
    $probeUrl = Get-ProbeUrl 'online'
    $res = Get-ConnectivityStatus -ProbeUrl $probeUrl -ProbeIpUrl $script:DeadProbeUrl -TimeoutMs 4000 -Retries 0 -RetryDelayMs 50
    Assert-ProbeStatus $res 'Online' '' 'online 204'
    if ($null -ne $res) {
        Assert-Equal $probeUrl $res.ProbeUrl 'online ProbeUrl matches requested URL'
    }

    $pageUrl = $MockBaseUrl + '/online/'
    $resPage = Get-ConnectivityStatus -ProbeUrl $pageUrl -ProbeIpUrl $script:DeadProbeUrl -TimeoutMs 4000 -Retries 0 -RetryDelayMs 50
    Assert-ProbeStatus $resPage 'Online' '' 'online 200 page'
    if ($null -ne $resPage) {
        Assert-Equal $pageUrl $resPage.ProbeUrl 'online page ProbeUrl matches requested URL'
    }

    $found = Find-NitcPortal -CandidateUrls @($probeUrl, $pageUrl) -TimeoutMs 3000
    Assert-Null $found 'online pages are not login portals'
}

Invoke-Case 'pfSense generic login' {
    $probeUrl = Get-ProbeUrl 'pfsense'
    $portalUrl = $MockBaseUrl + '/pfsense/index.php?zone=hostelzone'

    $before = Get-Probe 'pfsense'
    Assert-ProbeStatus $before 'Captive' $portalUrl 'pfSense before'
    if ($null -ne $before) {
        Assert-False ([string]::IsNullOrEmpty($before.Body)) 'pfSense probe captured portal body'
    }

    $found = Find-NitcPortal -CandidateUrls @('http://nitc.ac.in.evil.com/portal', ($MockBaseUrl + '/pfsense/')) -TimeoutMs 3000
    Assert-NotNull $found 'Find-NitcPortal found pfSense portal after skipping disallowed host'
    if ($null -ne $found) {
        Assert-Equal $portalUrl $found.Url 'Find-NitcPortal final URL after redirect'
        Assert-Match '(?i)auth_pass' $found.Body 'Find-NitcPortal body holds password form'
    }

    $login = Invoke-Login -PortalUrl $portalUrl -Scenario 'pfsense'
    Assert-True ([bool]$login.Success) 'pfSense login success'
    Assert-True ([bool]$login.Submitted) 'pfSense login submitted'
    Assert-Equal 'Signed in.' $login.Message 'pfSense login message'
    Assert-Equal $portalUrl $login.PageUrl 'pfSense PageUrl is login form page'

    $after = Get-Probe 'pfsense'
    Assert-ProbeStatus $after 'Online' '' 'pfSense after'
}

Invoke-Case 'pfSense wrong credentials' {
    $portalUrl = $MockBaseUrl + '/pfsense/index.php?zone=hostelzone'
    $login = Invoke-Login -PortalUrl $portalUrl -Scenario 'pfsense' -PasswordToUse $script:WrongPassword
    Assert-False ([bool]$login.Success) 'wrong credentials login fails'
    Assert-True ([bool]$login.Submitted) 'wrong credentials were submitted'
    Assert-Equal 'Portal rejected the credentials.' $login.Message 'wrong credentials rejection message'
    Assert-Equal $portalUrl $login.PageUrl 'wrong credentials PageUrl is login form page'

    $after = Get-Probe 'pfsense'
    Assert-ProbeStatus $after 'Captive' $portalUrl 'pfSense still captive after wrong credentials'
}

Invoke-Case 'cookie handling' {
    $portalUrl = $MockBaseUrl + '/cookie/index.php?zone=hostelzone'
    $before = Get-Probe 'cookie'
    Assert-ProbeStatus $before 'Captive' $portalUrl 'cookie before'

    $login = Invoke-Login -PortalUrl $portalUrl -Scenario 'cookie'
    Assert-True ([bool]$login.Success) 'cookie login success'
    Assert-True ([bool]$login.Submitted) 'cookie login submitted'
    Assert-Equal 'Signed in.' $login.Message 'cookie login message'
    Assert-Equal $portalUrl $login.PageUrl 'cookie PageUrl is login form page'

    $after = Get-Probe 'cookie'
    Assert-ProbeStatus $after 'Online' '' 'cookie after'
}

Invoke-Case 'JS redirect login' {
    $probeUrl = Get-ProbeUrl 'js'
    $portalUrl = $MockBaseUrl + '/js/portal.php'
    $before = Get-Probe 'js'
    Assert-ProbeStatus $before 'Captive' $portalUrl 'js before'
    if ($null -ne $before) {
        Assert-False ([string]::IsNullOrEmpty($before.Body)) 'js probe captured redirect page body'
    }

    $foundRedirect = Find-NitcPortal -CandidateUrls @($probeUrl) -TimeoutMs 3000
    Assert-NotNull $foundRedirect 'Find-NitcPortal detects JS redirect page'
    if ($null -ne $foundRedirect) {
        Assert-Match '(?i)location\.replace' $foundRedirect.Body 'Find-NitcPortal JS redirect body'
    }
    $foundForm = Find-NitcPortal -CandidateUrls @($portalUrl) -TimeoutMs 3000
    Assert-NotNull $foundForm 'Find-NitcPortal detects JS portal form page'
    if ($null -ne $foundForm) {
        Assert-Equal $portalUrl $foundForm.Url 'Find-NitcPortal JS form URL'
    }

    $login = Invoke-Login -PortalUrl $portalUrl -Scenario 'js'
    Assert-True ([bool]$login.Success) 'JS redirect login success'
    Assert-True ([bool]$login.Submitted) 'JS redirect login submitted'
    Assert-Equal 'Signed in.' $login.Message 'JS redirect login message'
    Assert-Equal $portalUrl $login.PageUrl 'JS redirect PageUrl is portal form page'

    $after = Get-Probe 'js'
    Assert-ProbeStatus $after 'Online' '' 'js after'
}

Invoke-Case 'interstitial terms then password' {
    $portalUrl = $MockBaseUrl + '/interstitial/terms.php'
    $loginFormUrl = $MockBaseUrl + '/interstitial/login.php'
    $before = Get-Probe 'interstitial'
    Assert-ProbeStatus $before 'Captive' $portalUrl 'interstitial before'

    $notFound = Find-NitcPortal -CandidateUrls @($portalUrl) -TimeoutMs 3000
    Assert-Null $notFound 'terms-only page is not detected as login portal'

    $login = Invoke-Login -PortalUrl $portalUrl -Scenario 'interstitial'
    Assert-True ([bool]$login.Success) 'interstitial login success'
    Assert-True ([bool]$login.Submitted) 'interstitial login submitted'
    Assert-Equal 'Signed in.' $login.Message 'interstitial login message'
    Assert-Equal $loginFormUrl $login.PageUrl 'interstitial PageUrl is password form page'

    $after = Get-Probe 'interstitial'
    Assert-ProbeStatus $after 'Online' '' 'interstitial after'
}

Invoke-Case 'Sophos httpclient login' {
    $probeUrl = Get-ProbeUrl 'sophos'
    $portalUrl = $MockBaseUrl + '/sophos/httpclient.html'
    $before = Get-Probe 'sophos'
    Assert-ProbeStatus $before 'Captive' $portalUrl 'sophos before'

    $found = Find-NitcPortal -CandidateUrls @(($MockBaseUrl + '/sophos/')) -TimeoutMs 3000
    Assert-NotNull $found 'Find-NitcPortal detects Sophos marker after redirect'
    if ($null -ne $found) {
        Assert-Equal $portalUrl $found.Url 'Find-NitcPortal Sophos URL'
    }

    $login = Invoke-Login -PortalUrl $portalUrl -Scenario 'sophos'
    Assert-True ([bool]$login.Success) 'sophos login success'
    Assert-True ([bool]$login.Submitted) 'sophos login submitted'
    Assert-Equal 'Signed in.' $login.Message 'sophos login message'
    Assert-Equal $portalUrl $login.PageUrl 'sophos PageUrl is Sophos page'

    $after = Get-Probe 'sophos'
    Assert-ProbeStatus $after 'Online' '' 'sophos after'
}

Invoke-Case 'fallback direct pfSense POST' {
    $probeUrl = Get-ProbeUrl 'fallback'
    $splashUrl = $MockBaseUrl + '/fallback/splash'
    $fallbackUrl = $MockBaseUrl + '/fallback/index.php?zone=hostelzone'
    $before = Get-Probe 'fallback'
    Assert-ProbeStatus $before 'Captive' $splashUrl 'fallback before'

    $splashFound = Find-NitcPortal -CandidateUrls @($splashUrl) -TimeoutMs 3000
    Assert-Null $splashFound 'splash page without form or redirect is not detected'

    $noFallback = Invoke-Login -PortalUrl $splashUrl -Scenario 'fallback'
    Assert-False ([bool]$noFallback.Success) 'flow without fallback URL fails'
    Assert-False ([bool]$noFallback.Submitted) 'no form means nothing submitted'
    Assert-Equal 'No login form found on 127.0.0.1.' $noFallback.Message 'no form failure message'
    Assert-Equal $splashUrl $noFallback.PageUrl 'PageUrl falls back to start URL'

    $mid = Get-Probe 'fallback'
    Assert-ProbeStatus $mid 'Captive' $splashUrl 'fallback still captive without fallback URL'

    $login = Invoke-Login -PortalUrl $splashUrl -Scenario 'fallback' -FallbackUrl $fallbackUrl
    Assert-True ([bool]$login.Success) 'fallback login success'
    Assert-True ([bool]$login.Submitted) 'fallback login submitted'
    Assert-Equal 'Signed in.' $login.Message 'fallback login message'
    Assert-Equal $fallbackUrl $login.PageUrl 'fallback PageUrl is fallback URL'

    $after = Get-Probe 'fallback'
    Assert-ProbeStatus $after 'Online' '' 'fallback after'
}

Invoke-Case 'fail scenario rejection' {
    $probeUrl = Get-ProbeUrl 'fail'
    $portalUrl = $MockBaseUrl + '/fail/index.php'
    $before = Get-Probe 'fail'
    Assert-ProbeStatus $before 'Captive' $portalUrl 'fail before'

    $found = Find-NitcPortal -CandidateUrls @($portalUrl) -TimeoutMs 3000
    Assert-NotNull $found 'Find-NitcPortal finds fail scenario login form'
    if ($null -ne $found) {
        Assert-Equal $portalUrl $found.Url 'Find-NitcPortal fail scenario URL'
    }

    $login = Invoke-Login -PortalUrl $portalUrl -Scenario 'fail'
    Assert-False ([bool]$login.Success) 'fail scenario login fails'
    Assert-True ([bool]$login.Submitted) 'fail scenario submitted credentials'
    Assert-Equal 'Portal rejected the credentials.' $login.Message 'fail scenario rejection message'
    Assert-Equal $portalUrl $login.PageUrl 'fail scenario PageUrl'

    $after = Get-Probe 'fail'
    Assert-ProbeStatus $after 'Captive' $portalUrl 'fail scenario still captive after login'
}

Invoke-Case 'pfSense connected page with logout form is not submitted' {
    $portalUrl = $MockBaseUrl + '/pfsense_logout/index.php?zone=hostelzone'
    $before = Get-Probe 'pfsense_logout'
    Assert-ProbeStatus $before 'Captive' $portalUrl 'logout page before'

    $login = Invoke-Login -PortalUrl $portalUrl -Scenario 'pfsense_logout'
    Assert-True ([bool]$login.Success) 'logout page login success'
    Assert-True ([bool]$login.Submitted) 'logout page login submitted'
    Assert-Equal 'Signed in.' $login.Message 'logout page login message'

    $after = Get-Probe 'pfsense_logout'
    Assert-ProbeStatus $after 'Online' '' 'logout page after'

    $stats = Invoke-WebRequest -UseBasicParsing -Uri ($MockBaseUrl + '/pfsense_logout/stats') -TimeoutSec 10
    $statsText = [string]$stats.Content
    Assert-Match 'logout_posts=0' $statsText 'connected page logout form was not submitted'
    Assert-Match '(?m)^expect_header=$' $statsText 'login POST did not send Expect header'
}

Invoke-Case 'GET login credentials do not leak in redirect Referer' {
    $portalUrl = $MockBaseUrl + '/referer/login.php'
    $login = Invoke-Login -PortalUrl $portalUrl -Scenario 'referer'
    Assert-True ([bool]$login.Success) 'GET form login success'
    Assert-True ([bool]$login.Submitted) 'GET form login submitted'
    Assert-Equal 'Signed in.' $login.Message 'GET form login message'

    $after = Get-Probe 'referer'
    Assert-ProbeStatus $after 'Online' '' 'GET form after'

    $stats = Invoke-WebRequest -UseBasicParsing -Uri ($MockBaseUrl + '/referer/stats') -TimeoutSec 10
    $statsText = ([string]$stats.Content).Trim()
    Assert-Match ('^referer=' + [regex]::Escape($MockBaseUrl + '/referer/login.php') + '$') $statsText 'redirect Referer has no query string'
    Assert-False ($statsText -match 'auth_pass|auth_user|S3cret') 'redirect Referer has no credentials'
}

Invoke-Case 'login refuses disallowed portal host' {
    $startUrl = 'http://evil.example.invalid/login.php'
    $login = Invoke-PortalLogin -PortalUrl $startUrl -Username $script:Username -Password $script:Password -AllowedHosts @('127.0.0.1') -FallbackPfsenseUrl 'http://evil.example.invalid/fallback' -ProbeUrl (Get-ProbeUrl 'online') -ProbeIpUrl $script:DeadProbeUrl -TimeoutMs 1500 -VerifyDelayMs 50
    Assert-False ([bool]$login.Success) 'disallowed host login fails'
    Assert-False ([bool]$login.Submitted) 'disallowed host not submitted'
    Assert-Equal $startUrl $login.PageUrl 'disallowed host PageUrl is start URL'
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
Write-Host 'All integration tests passed.'
exit 0
