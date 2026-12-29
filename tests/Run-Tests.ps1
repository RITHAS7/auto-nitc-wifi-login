# Run-Tests.ps1 - standalone unit tests for NitcWifi.Core.psm1
# Windows PowerShell 5.1, no Pester, ASCII only.

$ErrorActionPreference = 'Stop'

$script:Passed = 0
$script:Failed = 0
$script:Failures = New-Object System.Collections.ArrayList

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

function Assert-Null {
    param($Actual, [string]$Message)
    if ($null -eq $Actual) { Add-Pass } else { Add-Fail ($Message + " (actual [" + $Actual + "])") }
}

function Assert-NotNull {
    param($Actual, [string]$Message)
    if ($null -ne $Actual) { Add-Pass } else { Add-Fail ($Message + " (was null)") }
}

function Assert-Match {
    param([string]$Pattern, [string]$Actual, [string]$Message)
    if ($Actual -match $Pattern) { Add-Pass } else { Add-Fail ($Message + " (value [" + $Actual + "] did not match /" + $Pattern + "/)") }
}

function Invoke-TestCase {
    param([string]$Name, [scriptblock]$Body)
    Write-Host ("--- " + $Name)
    try {
        & $Body
    } catch {
        Add-Fail ($Name + " threw: " + $_.Exception.Message)
    }
}

function ConvertFrom-EncodedBody {
    param([string]$Body)
    $result = New-Object System.Collections.ArrayList
    if ([string]::IsNullOrEmpty($Body)) { return @() }
    foreach ($part in $Body.Split('&')) {
        $idx = $part.IndexOf('=')
        if ($idx -ge 0) {
            $name = [uri]::UnescapeDataString($part.Substring(0, $idx))
            $value = [uri]::UnescapeDataString($part.Substring($idx + 1))
        } else {
            $name = [uri]::UnescapeDataString($part)
            $value = ''
        }
        [void]$result.Add([pscustomobject]@{ Name = $name; Value = $value })
    }
    return @($result.ToArray())
}

function Get-PairValue {
    param($Pairs, [string]$Name)
    foreach ($pair in @($Pairs)) {
        if ($pair.Name -eq $Name) { return $pair.Value }
    }
    return $null
}

function Get-PairCount {
    param($Pairs, [string]$Name)
    $count = 0
    foreach ($pair in @($Pairs)) {
        if ($pair.Name -eq $Name) { $count++ }
    }
    return $count
}

function Test-BodyHasPair {
    param($Pairs, [string]$Name, [string]$Value, [string]$Message)
    $count = Get-PairCount -Pairs $Pairs -Name $Name
    if ($count -lt 1) {
        Add-Fail ($Message + " (missing field '" + $Name + "')")
        return
    }
    if ($count -gt 1) {
        Add-Fail ($Message + " (field '" + $Name + "' appears " + $count + " times)")
        return
    }
    $actual = Get-PairValue -Pairs $Pairs -Name $Name
    if ($actual -eq $Value) { Add-Pass } else { Add-Fail ($Message + " (field '" + $Name + "' expected [" + $Value + "], actual [" + $actual + "])") }
}

function Test-BodyLacksPair {
    param($Pairs, [string]$Name, [string]$Message)
    $count = Get-PairCount -Pairs $Pairs -Name $Name
    if ($count -eq 0) { Add-Pass } else { Add-Fail ($Message + " (unexpected field '" + $Name + "')") }
}

function New-TestInput {
    param([string]$Type, [string]$Name, [string]$Value = '', [bool]$Checked = $false)
    return [pscustomobject]@{ Type = $Type; Name = $Name; Value = $Value; Checked = $Checked }
}

function New-TestForm {
    param([object[]]$Inputs, [bool]$HasPassword = $false, [string]$Method = 'post', [string]$Action = 'http://10.0.0.1/login')
    return [pscustomobject]@{ Action = $Action; Method = $Method; Inputs = @($Inputs); HasPassword = $HasPassword }
}

function Get-ChildNode {
    param($Node, [string]$LocalName)
    if ($null -eq $Node) { return $null }
    return $Node.SelectSingleNode("./*[local-name()='" + $LocalName + "']")
}

function Get-FirstNode {
    param($Xml, [string]$LocalName)
    return $Xml.SelectSingleNode("//*[local-name()='" + $LocalName + "']")
}

function Get-NodeText {
    param($Node)
    if ($null -eq $Node) { return $null }
    return $Node.InnerText
}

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

# ---------------------------------------------------------------------------
# HTML form parsing
# ---------------------------------------------------------------------------
Invoke-TestCase 'Get-HtmlForms parsing' {
    $html = @'
<HTML><BODY>
<FORM Method="POST" Action="/login.php?zone=hostelzone&amp;x=1">
  <INPUT TYPE="Text" NAME="auth_user" VALUE="alice">
  <input type="PASSWORD" name="auth_pass">
  <input type="hidden" name="redirurl" value="http://x/y?a=1&amp;b=2">
  <input type="hidden" name="zone" value="hostelzone">
  <input type="checkbox" name="remember" value="yes" checked>
  <input type="checkbox" name="other" value="no">
  <input type="checkbox" name="bare">
  <input type="radio" name="mode" value="a">
  <input type="radio" name="mode" value="b" checked>
  <button name="accept" value="Login">Login</button>
  <button type="button" name="cancel" value="Cancel">Cancel</button>
  <input type="submit" name="go" value="Sign in">
  <input type="text" value="noname">
  <input type="password">
</FORM>
<a href="/ignored">ignored</a>
<form action="https://example.com/next" method="GET"><input name="q" type="search" value="a b"></form>
</BODY></HTML>
'@
    $base = 'http://172.20.28.1:8002/index.php?zone=hostelzone'
    $forms = @(Get-HtmlForms -Html $html -BaseUri $base)
    Assert-Equal 2 $forms.Count 'number of forms parsed'
    if ($forms.Count -ge 2) {
        $f0 = $forms[0]
        Assert-Equal 'http://172.20.28.1:8002/login.php?zone=hostelzone&x=1' $f0.Action 'form 0 action resolved and decoded'
        Assert-Equal 'post' $f0.Method 'form 0 method lower'
        Assert-True ([bool]$f0.HasPassword) 'form 0 HasPassword true'
        $inputs = @($f0.Inputs)
        Assert-Equal 12 $inputs.Count 'form 0 input count'

        $user = @($inputs | Where-Object { $_.Name -eq 'auth_user' })[0]
        Assert-Equal 'text' $user.Type 'auth_user type lower'
        Assert-Equal 'alice' $user.Value 'auth_user html value'
        $pass = @($inputs | Where-Object { $_.Name -eq 'auth_pass' })[0]
        Assert-Equal 'password' $pass.Type 'auth_pass type'
        $redir = @($inputs | Where-Object { $_.Name -eq 'redirurl' })[0]
        Assert-Equal 'http://x/y?a=1&b=2' $redir.Value 'hidden value html-decoded'
        $remember = @($inputs | Where-Object { $_.Name -eq 'remember' })[0]
        Assert-True ([bool]$remember.Checked) 'checked checkbox marked Checked'
        $other = @($inputs | Where-Object { $_.Name -eq 'other' })[0]
        Assert-False ([bool]$other.Checked) 'unchecked checkbox not Checked'
        $bare = @($inputs | Where-Object { $_.Name -eq 'bare' })[0]
        Assert-False ([bool]$bare.Checked) 'bare checkbox not Checked'
        $radioA = @($inputs | Where-Object { $_.Name -eq 'mode' -and $_.Value -eq 'a' })[0]
        $radioB = @($inputs | Where-Object { $_.Name -eq 'mode' -and $_.Value -eq 'b' })[0]
        Assert-False ([bool]$radioA.Checked) 'radio a not Checked'
        Assert-True ([bool]$radioB.Checked) 'radio b Checked'
        $accept = @($inputs | Where-Object { $_.Name -eq 'accept' })[0]
        Assert-Equal 'submit' $accept.Type 'button without type becomes submit'
        Assert-Equal 'Login' $accept.Value 'button value'
        $cancel = @($inputs | Where-Object { $_.Name -eq 'cancel' })[0]
        Assert-Equal 'button' $cancel.Type 'button with type button keeps type'
        $go = @($inputs | Where-Object { $_.Name -eq 'go' })[0]
        Assert-Equal 'submit' $go.Type 'input submit type'
        Assert-Equal 'Sign in' $go.Value 'input submit value'
        Assert-Equal 0 (@($inputs | Where-Object { $_.Name -eq 'noname' })).Count 'nameless input skipped'
        Assert-Equal 0 (@($inputs | Where-Object { $_.Name -eq '' -or $null -eq $_.Name })).Count 'nameless password skipped'

        $f1 = $forms[1]
        Assert-Equal 'https://example.com/next' $f1.Action 'form 1 absolute action'
        Assert-Equal 'get' $f1.Method 'form 1 method lower'
        Assert-False ([bool]$f1.HasPassword) 'form 1 HasPassword false'
        $inputs1 = @($f1.Inputs)
        Assert-Equal 1 $inputs1.Count 'form 1 input count'
        if ($inputs1.Count -eq 1) {
            Assert-Equal 'search' $inputs1[0].Type 'search input type'
            Assert-Equal 'a b' $inputs1[0].Value 'search input value'
        }
    }
}

Invoke-TestCase 'Get-HtmlForms synthetic loose form and relative action' {
    $looseHtml = @'
<html><body>
<input type="hidden" name="token" value="abc">
<input type="text" name="username">
<input type="password" name="password">
<input type="submit" name="login" value="Log in">
</body></html>
'@
    $base = 'http://10.10.10.10/portal/login.php'
    $forms = @(Get-HtmlForms -Html $looseHtml -BaseUri $base)
    Assert-Equal 1 $forms.Count 'one synthetic form for loose inputs'
    if ($forms.Count -ge 1) {
        $f = $forms[0]
        Assert-Equal $base $f.Action 'synthetic form action is BaseUri'
        Assert-Equal 'post' $f.Method 'synthetic form method post'
        Assert-True ([bool]$f.HasPassword) 'synthetic form HasPassword true'
        $inputs = @($f.Inputs)
        Assert-Equal 4 $inputs.Count 'loose inputs collected'
        Assert-Equal 1 (@($inputs | Where-Object { $_.Name -eq 'token' })).Count 'loose hidden collected'
        Assert-Equal 1 (@($inputs | Where-Object { $_.Name -eq 'username' })).Count 'loose text collected'
        Assert-Equal 1 (@($inputs | Where-Object { $_.Name -eq 'password' })).Count 'loose password collected'
        Assert-Equal 1 (@($inputs | Where-Object { $_.Name -eq 'login' })).Count 'loose submit collected'
    }

    $termsHtml = @'
<form method="POST" action="accept.php">
  <input type="hidden" name="stage" value="terms">
  <input type="checkbox" name="agree" value="yes" checked>
  <button type="submit" name="continue" value="Accept and continue">Continue</button>
</form>
'@
    $termsForms = @(Get-HtmlForms -Html $termsHtml -BaseUri 'http://172.20.28.1:8002/interstitial/terms.php')
    Assert-Equal 1 $termsForms.Count 'one terms form'
    if ($termsForms.Count -ge 1) {
        $tf = $termsForms[0]
        Assert-Equal 'http://172.20.28.1:8002/interstitial/accept.php' $tf.Action 'relative form action resolved'
        Assert-Equal 'post' $tf.Method 'terms method post'
        Assert-False ([bool]$tf.HasPassword) 'terms form has no password'
        $ti = @($tf.Inputs)
        Assert-Equal 3 $ti.Count 'terms input count'
        $agree = @($ti | Where-Object { $_.Name -eq 'agree' })[0]
        Assert-True ([bool]$agree.Checked) 'agree checkbox checked'
        $cont = @($ti | Where-Object { $_.Name -eq 'continue' })[0]
        Assert-Equal 'submit' $cont.Type 'terms submit button type'
        Assert-Equal 'Accept and continue' $cont.Value 'terms submit button value'
    }

    $none = @(Get-HtmlForms -Html '<html><body><h1>Welcome</h1><p>No forms here.</p></body></html>' -BaseUri 'http://10.0.0.1/')
    Assert-Equal 0 $none.Count 'no forms and no password inputs yields empty array'

    $scriptHtml = @'
<html><body>
<h1>You are connected</h1>
<form method="post" action="/real/logout.php">
  <input type="hidden" name="logout_id" value="sess42">
  <button type="submit" name="logout" value="Logout">Logout</button>
</form>
<script>
var markup = '<form method="post" action="/fake/login.php">'
  + '<input type="text" name="auth_user">'
  + '<input type="password" name="auth_pass">'
  + '<input type="submit" name="accept" value="Login"></form>';
document.write(markup);
</script>
<noscript><style>.x { content: "<form action='/css/login.php'><input type='password' name='p'></form>"; }</style></noscript>
</body></html>
'@
    $scriptForms = @(Get-HtmlForms -Html $scriptHtml -BaseUri 'http://172.20.28.1:8002/index.php')
    Assert-Equal 1 $scriptForms.Count 'forms inside script/style ignored'
    if ($scriptForms.Count -ge 1) {
        Assert-Equal 'http://172.20.28.1:8002/real/logout.php' $scriptForms[0].Action 'only real logout form parsed'
        Assert-False ([bool]$scriptForms[0].HasPassword) 'script password form not parsed'
    }
}

# ---------------------------------------------------------------------------
# Form filling / URL encoding
# ---------------------------------------------------------------------------
Invoke-TestCase 'Get-HtmlFormBody pfSense fields and encoding' {
    $form = New-TestForm -HasPassword $true -Action 'http://172.20.28.1:8002/index.php?zone=hostelzone' -Inputs @(
        (New-TestInput 'hidden' 'redirurl' 'http://172.20.28.1:8002/status?x=1'),
        (New-TestInput 'hidden' 'zone' 'hostelzone'),
        (New-TestInput 'text' 'auth_user' ''),
        (New-TestInput 'password' 'auth_pass' ''),
        (New-TestInput 'submit' 'accept' 'Login')
    )
    $body = Get-HtmlFormBody -Form $form -Username 'nitcuser' -Password 'S3cret!& pass'
    $encodedSecret = [uri]::EscapeDataString('S3cret!& pass')
    $expected = 'redirurl=http%3A%2F%2F172.20.28.1%3A8002%2Fstatus%3Fx%3D1&zone=hostelzone&auth_user=nitcuser&auth_pass=' + $encodedSecret + '&accept=Login'
    Assert-Equal $expected $body 'exact pfSense body'

    $html = @'
<form method="post" action="/login.php">
<input type="text" name="auth_user">
<input type="password" name="auth_pass">
<button type="submit" name="accept" value="Login">Login</button>
</form>
'@
    $forms = @(Get-HtmlForms -Html $html -BaseUri 'http://172.20.28.1:8002/index.php')
    $parsedBody = Get-HtmlFormBody -Form $forms[0] -Username 'a b&c=d?e#f+g%h/i' -Password 'S3cret!& pass'
    $pairs = @(ConvertFrom-EncodedBody $parsedBody)
    Test-BodyHasPair $pairs 'auth_user' 'a b&c=d?e#f+g%h/i' 'user special chars roundtrip'
    Test-BodyHasPair $pairs 'auth_pass' 'S3cret!& pass' 'password special chars roundtrip'
    Test-BodyHasPair $pairs 'accept' 'Login' 'submit button included'
    Assert-True ($parsedBody.Contains('a%20b%26c%3Dd%3Fe%23f%2Bg%25h%2Fi')) 'username encoded with EscapeDataString'
    Assert-True ($parsedBody.Contains('auth_pass=' + [uri]::EscapeDataString('S3cret!& pass') + '&')) 'password encoded with EscapeDataString'
    Assert-True ($parsedBody.Contains('%26%20')) 'ampersand and space percent-encoded in password'
    Assert-False ($parsedBody.Contains('+')) 'spaces encoded as %20 and plus as %2B'
}

Invoke-TestCase 'Get-HtmlFormBody field selection and input types' {
    $form = New-TestForm -HasPassword $true -Inputs @(
        (New-TestInput 'hidden' 'token' 'a&b'),
        (New-TestInput 'text' 'given' 'keep'),
        (New-TestInput 'text' 'username' ''),
        (New-TestInput 'text' 'note' 'hello world'),
        (New-TestInput 'password' 'pass' ''),
        (New-TestInput 'checkbox' 'agree' 'yes' $true),
        (New-TestInput 'checkbox' 'extra' '' $true),
        (New-TestInput 'checkbox' 'skipped' 'x' $false),
        (New-TestInput 'radio' 'mode' 'fast' $true),
        (New-TestInput 'radio' 'mode2' 'slow' $false),
        (New-TestInput 'reset' 'resetbtn' 'Reset' $false),
        (New-TestInput 'button' 'btn' 'Go' $false),
        (New-TestInput 'file' 'upload' 'f' $false),
        (New-TestInput 'image' 'img' 'Submit' $false),
        (New-TestInput 'submit' 'cancel' 'Cancel' $false),
        (New-TestInput 'submit' 'forgot' 'Forgot password' $false),
        (New-TestInput 'submit' 'accept' 'Login' $false),
        (New-TestInput 'submit' 'cont' 'Continue' $false)
    )
    $body = Get-HtmlFormBody -Form $form -Username 'nitcuser' -Password 'pw!&'
    $pairs = @(ConvertFrom-EncodedBody $body)
    Test-BodyHasPair $pairs 'token' 'a&b' 'hidden input keeps HTML value'
    Test-BodyHasPair $pairs 'given' 'keep' 'non-user text keeps HTML value'
    Test-BodyHasPair $pairs 'username' 'nitcuser' 'matching user field gets username'
    Test-BodyHasPair $pairs 'note' 'hello world' 'other text keeps HTML value with spaces'
    Test-BodyHasPair $pairs 'pass' 'pw!&' 'password field gets password'
    Test-BodyHasPair $pairs 'agree' 'yes' 'checked checkbox with value included'
    Test-BodyHasPair $pairs 'extra' 'on' 'checked checkbox without value falls back to on'
    Test-BodyHasPair $pairs 'mode' 'fast' 'checked radio included'
    Test-BodyHasPair $pairs 'accept' 'Login' 'first matching submit chosen'
    Test-BodyLacksPair $pairs 'skipped' 'unchecked checkbox omitted'
    Test-BodyLacksPair $pairs 'mode2' 'unchecked radio omitted'
    Test-BodyLacksPair $pairs 'resetbtn' 'reset input omitted'
    Test-BodyLacksPair $pairs 'btn' 'button input omitted'
    Test-BodyLacksPair $pairs 'upload' 'file input omitted'
    Test-BodyLacksPair $pairs 'img' 'image input omitted'
    Test-BodyLacksPair $pairs 'cancel' 'cancel submit omitted'
    Test-BodyLacksPair $pairs 'forgot' 'forgot submit omitted'
    Test-BodyLacksPair $pairs 'cont' 'extra submit omitted'
    Assert-Equal 9 $pairs.Count 'exact number of submitted fields'
}

Invoke-TestCase 'Get-HtmlFormBody fallbacks and no textual field' {
    $fallbackText = New-TestForm -HasPassword $true -Inputs @(
        (New-TestInput 'text' 'alpha' ''),
        (New-TestInput 'text' 'beta' 'keep'),
        (New-TestInput 'password' 'pw' ''),
        (New-TestInput 'submit' 'go' 'Submit')
    )
    $pairs = @(ConvertFrom-EncodedBody (Get-HtmlFormBody -Form $fallbackText -Username 'u1' -Password 'p1'))
    Test-BodyHasPair $pairs 'alpha' 'u1' 'first textual input gets username when none match'
    Test-BodyHasPair $pairs 'beta' 'keep' 'second textual keeps HTML value'
    Test-BodyHasPair $pairs 'pw' 'p1' 'password fallback'
    Test-BodyHasPair $pairs 'go' 'Submit' 'submit matched by keyword submit'
    Assert-Equal 4 $pairs.Count 'fallback textual field count'

    $noText = New-TestForm -HasPassword $true -Inputs @(
        (New-TestInput 'hidden' 'token' 'abc'),
        (New-TestInput 'password' 'auth_pass' ''),
        (New-TestInput 'submit' 'accept' 'Login')
    )
    $body = Get-HtmlFormBody -Form $noText -Username 'shouldnotappear' -Password 'p!&'
    $pairs = @(ConvertFrom-EncodedBody $body)
    Test-BodyHasPair $pairs 'token' 'abc' 'no-text form keeps hidden'
    Test-BodyHasPair $pairs 'auth_pass' 'p!&' 'no-text form fills password'
    Test-BodyHasPair $pairs 'accept' 'Login' 'no-text form keeps submit'
    Assert-False ($body.Contains('shouldnotappear')) 'username not invented without textual field'
    Assert-Equal 3 $pairs.Count 'no-text form field count'

    $submitFallback = New-TestForm -HasPassword $true -Inputs @(
        (New-TestInput 'text' 'user' ''),
        (New-TestInput 'password' 'pass' ''),
        (New-TestInput 'submit' 'cancel' 'Cancel'),
        (New-TestInput 'submit' 'proceed' 'Proceed')
    )
    $pairs = @(ConvertFrom-EncodedBody (Get-HtmlFormBody -Form $submitFallback -Username 'u' -Password 'p'))
    Test-BodyHasPair $pairs 'proceed' 'Proceed' 'falls back to first non-cancel submit'
    Test-BodyLacksPair $pairs 'cancel' 'cancel submit excluded in fallback'
    Assert-Equal 3 $pairs.Count 'submit fallback field count'

    $submitFirst = New-TestForm -HasPassword $true -Inputs @(
        (New-TestInput 'text' 'user' ''),
        (New-TestInput 'password' 'pass' ''),
        (New-TestInput 'submit' 'one' 'Back'),
        (New-TestInput 'submit' 'two' 'Next')
    )
    $pairs = @(ConvertFrom-EncodedBody (Get-HtmlFormBody -Form $submitFirst -Username 'u' -Password 'p'))
    Test-BodyHasPair $pairs 'one' 'Back' 'picks first submit when none match keywords'
    Test-BodyLacksPair $pairs 'two' 'does not include second submit'
    Assert-Equal 3 $pairs.Count 'submit first field count'

    $signIn = New-TestForm -HasPassword $true -Inputs @(
        (New-TestInput 'text' 'user' ''),
        (New-TestInput 'password' 'pass' ''),
        (New-TestInput 'submit' 'cancel' 'Cancel'),
        (New-TestInput 'submit' 'go' 'Sign in')
    )
    $pairs = @(ConvertFrom-EncodedBody (Get-HtmlFormBody -Form $signIn -Username 'u' -Password 'p'))
    Test-BodyHasPair $pairs 'go' 'Sign in' 'sign in keyword beats earlier cancel submit'
    Test-BodyLacksPair $pairs 'cancel' 'cancel not submitted when sign in exists'
}

# ---------------------------------------------------------------------------
# Redirect detection
# ---------------------------------------------------------------------------
Invoke-TestCase 'Get-HtmlRedirect meta and JS redirects' {
    $base = 'http://10.0.0.1:8002/portal/login.php'

    $r = Get-HtmlRedirect -Html '<html><head><meta http-equiv="refresh" content="0; url=/next/page.php"></head></html>' -BaseUri $base
    Assert-Equal 'http://10.0.0.1:8002/next/page.php' $r 'meta refresh absolute path'

    $r = Get-HtmlRedirect -Html '<META CONTENT="0;url=status.php?x=1&amp;y=2" HTTP-EQUIV="Refresh">' -BaseUri $base
    Assert-Equal 'http://10.0.0.1:8002/portal/status.php?x=1&y=2' $r 'meta refresh reversed attrs relative decoded'

    $jsBase = 'http://172.20.28.1:8002/js/portal.php'
    $cases = @(
        @('<script>window.location.replace("/done.php?ok=1");</script>', 'http://172.20.28.1:8002/done.php?ok=1', 'location.replace'),
        @("<script>location.assign('next.php');</script>", 'http://172.20.28.1:8002/js/next.php', 'location.assign relative'),
        @('<script>location.href = "http://8.8.8.8/landing";</script>', 'http://8.8.8.8/landing', 'location.href absolute'),
        @("<script>window.location = '/foo/bar';</script>", 'http://172.20.28.1:8002/foo/bar', 'window.location'),
        @('<script>top.location = "/top.php";</script>', 'http://172.20.28.1:8002/top.php', 'top.location'),
        @('<script>document.location = "/doc.php";</script>', 'http://172.20.28.1:8002/doc.php', 'document.location'),
        @('<script>location = "plain.php";</script>', 'http://172.20.28.1:8002/js/plain.php', 'plain location'),
        @("<script>window.location.replace('next.php?a=1&amp;b=2');</script>", 'http://172.20.28.1:8002/js/next.php?a=1&b=2', 'JS URL html-decoded and resolved')
    )
    foreach ($case in $cases) {
        $actual = Get-HtmlRedirect -Html $case[0] -BaseUri $jsBase
        Assert-Equal $case[1] $actual ("redirect " + $case[2])
    }

    $none = Get-HtmlRedirect -Html '<html><body><p>Welcome, no redirect here.</p></body></html>' -BaseUri $jsBase
    Assert-Null $none 'no redirect returns null'
}

# ---------------------------------------------------------------------------
# Failure HTML detection
# ---------------------------------------------------------------------------
Invoke-TestCase 'Test-LoginFailureHtml' {
    $positive = @(
        '<div class="error">Invalid username or password.</div>',
        '<p>INVALID PASSWORD</p>',
        '<b>Invalid <span>credentials</span></b>',
        '<p>Incorrect username supplied</p>',
        '<p>Incorrect password</p>',
        '<p>Wrong password</p>',
        '<p>Authentication failed.</p>',
        '<p>Login failed</p>',
        '<p>Access denied</p>',
        '<p>This account is not valid</p>',
        '<html><body><div>Invalid username</div></body></html>'
    )
    foreach ($h in $positive) {
        Assert-True (Test-LoginFailureHtml -Html $h) ("failure html should match: " + $h)
    }

    $negative = @(
        '<html><body><h1>Signed in</h1><p>Welcome!</p></body></html>',
        '<p>Your request failed, please retry.</p>',
        '<p>0 failed attempts</p>',
        '<p>Authentication successful</p>',
        '<p>Invalid certificate on server</p>',
        '<p>Everything looks good.</p>',
        ''
    )
    foreach ($h in $negative) {
        Assert-False (Test-LoginFailureHtml -Html $h) ("non-failure html should not match: " + $h)
    }
}

# ---------------------------------------------------------------------------
# Wi-Fi profile XML
# ---------------------------------------------------------------------------
Invoke-TestCase 'New-NitcWifiProfileXml' {
    $ssid = 'MBH2_WiFi'
    $text = New-NitcWifiProfileXml -Ssid $ssid
    Assert-True ($text -is [string]) 'profile returns string'
    $xml = [xml]$text
    Assert-Equal 'WLANProfile' $xml.DocumentElement.LocalName 'profile root element'
    Assert-Equal 'http://www.microsoft.com/networking/WLAN/profile/v1' $xml.DocumentElement.NamespaceURI 'profile namespace'

    $ssidName = $xml.SelectSingleNode("//*[local-name()='SSIDConfig']/*[local-name()='SSID']/*[local-name()='name']")
    Assert-NotNull $ssidName 'SSID name element present'
    Assert-Equal $ssid (Get-NodeText $ssidName) 'SSID name value'
    Assert-Equal 'ESS' (Get-NodeText (Get-FirstNode $xml 'connectionType')) 'connectionType ESS'
    Assert-Equal 'auto' (Get-NodeText (Get-FirstNode $xml 'connectionMode')) 'connectionMode auto'
    Assert-Equal 'open' (Get-NodeText (Get-FirstNode $xml 'authentication')) 'authentication open'
    Assert-Equal 'none' (Get-NodeText (Get-FirstNode $xml 'encryption')) 'encryption none'
    Assert-Equal 'false' (Get-NodeText (Get-FirstNode $xml 'useOneX')) 'useOneX false'

    $specialSsid = 'Lab & "Guest" <WiFi>'
    $specialText = New-NitcWifiProfileXml -Ssid $specialSsid
    $specialXml = [xml]$specialText
    $specialName = $specialXml.SelectSingleNode("//*[local-name()='SSIDConfig']/*[local-name()='SSID']/*[local-name()='name']")
    Assert-Equal $specialSsid (Get-NodeText $specialName) 'special characters in SSID escaped and parsed'

    $customAlias = 'NitcWifi-MBH2_WiFi'
    $customText = New-NitcWifiProfileXml -Ssid $ssid -ProfileName $customAlias
    $customXml = [xml]$customText
    Assert-Equal $customAlias (Get-NodeText (Get-FirstNode $customXml 'name')) 'custom profile name used'
    $customSsidName = $customXml.SelectSingleNode("//*[local-name()='SSIDConfig']/*[local-name()='SSID']/*[local-name()='name']")
    Assert-Equal $ssid (Get-NodeText $customSsidName) 'SSID stays MBH2_WiFi with custom profile name'
}

# ---------------------------------------------------------------------------
# Scheduled task XML
# ---------------------------------------------------------------------------
Invoke-TestCase 'New-NitcWifiTaskXml' {
    $sid = 'S-1-5-21-1111111111-2222222222-3333333333-1001'
    $installDir = 'C:\Users\Test & User\AppData\Local\NitcWifi'
    $text = New-NitcWifiTaskXml -InstallDir $installDir -RunLevel 'Highest' -PollMinutes 5 -UserId $sid
    Assert-True ($text -is [string]) 'task xml returns string'
    $task = [xml]$text
    Assert-Equal 'Task' $task.DocumentElement.LocalName 'task root element'
    Assert-Equal '1.4' $task.DocumentElement.GetAttribute('version') 'task version attribute 1.4'
    Assert-Equal 'http://schemas.microsoft.com/windows/2004/02/mit/task' $task.DocumentElement.NamespaceURI 'task namespace'

    $desc = Get-FirstNode $task 'Description'
    Assert-NotNull $desc 'Description present'
    if ($null -ne $desc) {
        Assert-Match '(?i)NITC' $desc.InnerText 'Description mentions NITC'
        Assert-Match '(?i)Wi-?Fi' $desc.InnerText 'Description mentions WiFi'
        Assert-Match '(?i)auto' $desc.InnerText 'Description mentions auto login'
    }
    $taskCustom = [xml](New-NitcWifiTaskXml -InstallDir $installDir -RunLevel 'Limited' -PollMinutes 2 -UserId $sid -Ssid 'CampusNet')
    $descCustom = Get-FirstNode $taskCustom 'Description'
    Assert-NotNull $descCustom 'custom Description present'
    if ($null -ne $descCustom) {
        Assert-Match 'CampusNet' $descCustom.InnerText 'Description uses configured SSID'
    }

    $principal = Get-FirstNode $task 'Principal'
    Assert-NotNull $principal 'Principal present'
    if ($null -ne $principal) {
        Assert-Equal $sid (Get-NodeText (Get-ChildNode $principal 'UserId')) 'principal UserId'
        Assert-Equal 'InteractiveToken' (Get-NodeText (Get-ChildNode $principal 'LogonType')) 'principal LogonType'
        Assert-Equal 'HighestAvailable' (Get-NodeText (Get-ChildNode $principal 'RunLevel')) 'principal RunLevel Highest maps to HighestAvailable'
    }

    Assert-NotNull (Get-FirstNode $task 'Triggers') 'Triggers present'

    $logon = Get-FirstNode $task 'LogonTrigger'
    Assert-NotNull $logon 'LogonTrigger present'
    if ($null -ne $logon) {
        Assert-Equal $sid (Get-NodeText (Get-ChildNode $logon 'UserId')) 'logon trigger UserId'
        Assert-Equal 'PT10S' (Get-NodeText (Get-ChildNode $logon 'Delay')) 'logon trigger Delay PT10S'
    }

    $event = Get-FirstNode $task 'EventTrigger'
    Assert-NotNull $event 'EventTrigger present'
    if ($null -ne $event) {
        $subNode = Get-ChildNode $event 'Subscription'
        Assert-NotNull $subNode 'event Subscription present'
        if ($null -ne $subNode) {
            $subText = $subNode.InnerText
            Assert-Match 'Microsoft-Windows-NetworkProfile/Operational' $subText 'subscription provider path'
            Assert-Match '10000' $subText 'subscription event id 10000'
            $subXmlOk = $false
            $subXml = $null
            try {
                $subXml = [xml]$subText
                $subXmlOk = $true
            } catch {
                $subXmlOk = $false
            }
            Assert-True $subXmlOk 'subscription inner text is valid escaped XML'
            if ($subXmlOk) {
                Assert-Match 'Microsoft-Windows-NetworkProfile/Operational' $subXml.OuterXml 'parsed subscription provider'
                Assert-Match '10000' $subXml.OuterXml 'parsed subscription event id'
            }
        }
        Assert-Equal 'PT5S' (Get-NodeText (Get-ChildNode $event 'Delay')) 'event trigger Delay PT5S'
    }

    $time = Get-FirstNode $task 'TimeTrigger'
    Assert-NotNull $time 'TimeTrigger present'
    if ($null -ne $time) {
        $startNode = Get-ChildNode $time 'StartBoundary'
        Assert-NotNull $startNode 'StartBoundary present'
        if ($null -ne $startNode) {
            $sbText = $startNode.InnerText
            Assert-Match '(Z|\+00:00)$' $sbText 'StartBoundary has UTC marker'
            $parseOk = $false
            try {
                $sb = [datetime]::Parse($sbText, [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::RoundtripKind)
                $parseOk = $true
                $diffMinutes = [Math]::Abs(([datetime]::UtcNow - $sb.ToUniversalTime()).TotalMinutes)
                Assert-True ($diffMinutes -lt 10) 'StartBoundary is near current UTC time'
            } catch {
                $parseOk = $false
            }
            Assert-True $parseOk 'StartBoundary parses as datetime'
        }
        $rep = Get-ChildNode $time 'Repetition'
        Assert-NotNull $rep 'Repetition present'
        if ($null -ne $rep) {
            Assert-Equal 'PT5M' (Get-NodeText (Get-ChildNode $rep 'Interval')) 'repetition interval PT5M'
            Assert-Null (Get-ChildNode $rep 'Duration') 'repetition has no Duration'
            Assert-Equal 'false' (Get-NodeText (Get-ChildNode $rep 'StopAtDurationEnd')) 'StopAtDurationEnd false'
        }
    }

    $settings = Get-FirstNode $task 'Settings'
    Assert-NotNull $settings 'Settings present'
    if ($null -ne $settings) {
        $expected = [ordered]@{
            'MultipleInstancesPolicy' = 'IgnoreNew'
            'DisallowStartIfOnBatteries' = 'false'
            'StopIfGoingOnBatteries' = 'false'
            'StartWhenAvailable' = 'true'
            'RunOnlyIfNetworkAvailable' = 'false'
            'AllowStartOnDemand' = 'true'
            'Enabled' = 'true'
            'Hidden' = 'true'
            'RunOnlyIfIdle' = 'false'
            'ExecutionTimeLimit' = 'PT3M'
            'Priority' = '7'
            'WakeToRun' = 'false'
        }
        foreach ($key in $expected.Keys) {
            $node = Get-ChildNode $settings $key
            Assert-NotNull $node ("setting " + $key + " present")
            if ($null -ne $node) {
                Assert-Equal $expected[$key] $node.InnerText ("setting " + $key + " value")
            }
        }
        $restart = Get-ChildNode $settings 'RestartOnFailure'
        Assert-Null $restart 'RestartOnFailure not set (avoid immediate credential retries)'
        $idle = Get-ChildNode $settings 'IdleSettings'
        Assert-NotNull $idle 'IdleSettings present'
        if ($null -ne $idle) {
            Assert-Equal 'false' (Get-NodeText (Get-ChildNode $idle 'StopOnIdleEnd')) 'idle StopOnIdleEnd false'
            Assert-Equal 'false' (Get-NodeText (Get-ChildNode $idle 'RestartOnIdle')) 'idle RestartOnIdle false'
        }
    }

    $exec = Get-FirstNode $task 'Exec'
    Assert-NotNull $exec 'Exec action present'
    if ($null -ne $exec) {
        $commandText = Get-NodeText (Get-ChildNode $exec 'Command')
        Assert-Match '(?i)wscript\.exe$' $commandText 'action command uses wscript.exe'
        if (-not [string]::IsNullOrWhiteSpace($env:SystemRoot)) {
            Assert-Equal (Join-Path $env:SystemRoot 'System32\wscript.exe') $commandText 'action command uses full System32 path'
        }
        Assert-Equal ('"' + $installDir + '\run-hidden.vbs"') (Get-NodeText (Get-ChildNode $exec 'Arguments')) 'action arguments quoted and escaped'
        Assert-Equal $installDir (Get-NodeText (Get-ChildNode $exec 'WorkingDirectory')) 'action working directory escaped'
    }

    # Default UserId and limited runlevel with poll minutes 2
    $text2 = New-NitcWifiTaskXml -InstallDir 'C:\NitcWifi' -RunLevel 'Limited' -PollMinutes 2
    $task2 = [xml]$text2
    Assert-Equal 'LeastPrivilege' (Get-NodeText (Get-FirstNode $task2 'RunLevel')) 'limited run level maps to LeastPrivilege'
    $time2 = Get-FirstNode $task2 'TimeTrigger'
    Assert-NotNull $time2 'TimeTrigger present in second xml'
    if ($null -ne $time2) {
        $rep2 = Get-ChildNode $time2 'Repetition'
        Assert-Equal 'PT2M' (Get-NodeText (Get-ChildNode $rep2 'Interval')) 'repetition interval PT2M for poll 2'
    }
    $currentSid = $null
    try {
        $currentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    } catch {
        $currentSid = $null
    }
    if ($null -ne $currentSid) {
        $principal2 = Get-FirstNode $task2 'Principal'
        Assert-Equal $currentSid (Get-NodeText (Get-ChildNode $principal2 'UserId')) 'default principal UserId is current user SID'
    }
}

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

# ---------------------------------------------------------------------------
# Connectivity failure safety
# ---------------------------------------------------------------------------
Invoke-TestCase 'Get-ConnectivityStatus unreachable URL fails safely' {
    $res = Get-ConnectivityStatus -ProbeUrl 'http://127.0.0.1:1/generate_204' -ProbeIpUrl 'http://127.0.0.1:1/' -TimeoutMs 500 -Retries 1 -RetryDelayMs 10
    Assert-NotNull $res 'result object returned'
    if ($null -ne $res) {
        Assert-Equal 'Failed' $res.Status 'unreachable probe status Failed'
        Assert-True ([string]::IsNullOrEmpty($res.PortalUrl)) 'unreachable probe PortalUrl null/empty'
        Assert-False ([string]::IsNullOrEmpty($res.Reason)) 'unreachable probe Reason populated'
        Assert-False ([string]::IsNullOrEmpty($res.ProbeUrl)) 'unreachable probe ProbeUrl populated'
    }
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
