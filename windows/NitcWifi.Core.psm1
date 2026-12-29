# NitcWifi.Core.psm1
# Core helpers for NITC WiFi Auto Login.
# Compatible with Windows PowerShell 5.1. ASCII-only source.

$script:NitcTlsExtraHosts = @()
$script:NitcTlsCallback = $null

function Get-NitcUriHost {
    param([string]$Uri)
    if ([string]::IsNullOrWhiteSpace($Uri)) { return $null }
    $u = $null
    if ([System.Uri]::TryCreate($Uri.Trim(), [System.UriKind]::Absolute, [ref]$u)) {
        return $u.Host
    }
    return $null
}

function Resolve-NitcUrl {
    param([string]$BaseUri, [string]$Relative)
    if ([string]::IsNullOrWhiteSpace($Relative)) { return $BaseUri }
    $rel = $Relative.Trim()
    if ($rel.StartsWith('//')) {
        $baseScheme = $null
        if ([System.Uri]::TryCreate([string]$BaseUri, [System.UriKind]::Absolute, [ref]$baseScheme)) {
            $rel = $baseScheme.Scheme + ':' + $rel
        }
    }
    $abs = $null
    if ($rel -match '^[a-zA-Z][a-zA-Z0-9+.-]*:') {
        if ([System.Uri]::TryCreate($rel, [System.UriKind]::Absolute, [ref]$abs)) {
            return $abs.AbsoluteUri
        }
    }
    $base = $null
    if ([System.Uri]::TryCreate([string]$BaseUri, [System.UriKind]::Absolute, [ref]$base)) {
        $resolved = $null
        if ([System.Uri]::TryCreate($base, $rel, [ref]$resolved)) {
            return $resolved.AbsoluteUri
        }
    }
    return $rel
}

function Get-NitcErrorText {
    param($Exception)
    if ($Exception -eq $null) { return 'Unknown error.' }
    $msg = [string]$Exception.Message
    if ($Exception -is [System.Net.WebException]) {
        $status = [string]$Exception.Status
        if ([string]::IsNullOrWhiteSpace($msg)) { $msg = $status } else { $msg = $status + ': ' + $msg }
    }
    if ($Exception.InnerException -ne $null) {
        $inner = [string]$Exception.InnerException.Message
        if (-not [string]::IsNullOrWhiteSpace($inner) -and $msg -notlike ('*' + $inner + '*')) {
            $msg = $msg + ' (' + $inner + ')'
        }
    }
    if ([string]::IsNullOrWhiteSpace($msg)) { $msg = 'Request failed.' }
    return ([regex]::Replace($msg, '[\r\n]+', ' ')).Trim()
}

function ConvertTo-NitcXmlText {
    param([string]$Text)
    if ($Text -eq $null) { return '' }
    $t = [string]$Text
    $t = $t.Replace('&', '&amp;')
    $t = $t.Replace('<', '&lt;')
    $t = $t.Replace('>', '&gt;')
    return $t
}

function ConvertTo-NitcCmdArg {
    param([string]$Value)
    if ($Value -eq $null) { return '' }
    $v = [string]$Value
    $v = [regex]::Replace($v, '[\r\n]+', ' ')
    return $v.Replace('"', '\"')
}

function Initialize-NitcHttpTls {
    try {
        $current = [System.Net.ServicePointManager]::SecurityProtocol
        [System.Net.ServicePointManager]::SecurityProtocol = $current -bor [System.Net.SecurityProtocolType]::Tls12
    } catch {
    }
    try {
        [System.Net.ServicePointManager]::Expect100Continue = $false
    } catch {
    }
    try {
        if ($script:NitcTlsCallback -eq $null) {
            $script:NitcTlsCallback = [System.Net.Security.RemoteCertificateValidationCallback]{
                param($sender, $certificate, $chain, $sslPolicyErrors)
                if ($sslPolicyErrors -eq [System.Net.Security.SslPolicyErrors]::None) { return $true }
                $hostName = $null
                try {
                    if ($sender -is [System.Net.HttpWebRequest]) {
                        $hostName = $sender.RequestUri.Host
                    } elseif ($sender -is [string]) {
                        $hostName = $sender
                    } elseif ($sender -ne $null -and $sender.PSObject.Properties['RequestUri']) {
                        $hostName = $sender.RequestUri.Host
                    }
                } catch {
                    $hostName = $null
                }
                if ([string]::IsNullOrWhiteSpace($hostName)) { return $false }
                return (Test-AllowedPortalHost -HostName $hostName -ExtraHosts $script:NitcTlsExtraHosts)
            }
        }
        $existing = [System.Net.ServicePointManager]::ServerCertificateValidationCallback
        if (-not [object]::ReferenceEquals($existing, $script:NitcTlsCallback)) {
            [System.Net.ServicePointManager]::ServerCertificateValidationCallback = $script:NitcTlsCallback
        }
    } catch {
    }
}

function Send-NitcHttpRequest {
    param(
        [string]$Uri,
        [string]$Method = 'GET',
        [string]$Body = $null,
        [System.Net.CookieContainer]$CookieContainer = $null,
        [string]$Referer = $null,
        [int]$TimeoutMs = 5000,
        [string]$UserAgent = 'Mozilla/5.0 NitcWifi/1.0'
    )
    Initialize-NitcHttpTls
    $result = [ordered]@{
        Ok = $false
        StatusCode = 0
        StatusDescription = ''
        Body = ''
        Location = $null
        Headers = @{}
        Error = $null
    }
    $response = $null
    $stream = $null
    $reader = $null
    try {
        $uriObj = $null
        if ([string]::IsNullOrWhiteSpace($Uri) -or -not [System.Uri]::TryCreate($Uri, [System.UriKind]::Absolute, [ref]$uriObj)) {
            $result.Error = 'Invalid URI.'
            return [pscustomobject]$result
        }
        if ($uriObj.Scheme -ne 'http' -and $uriObj.Scheme -ne 'https') {
            $result.Error = 'Unsupported URI scheme.'
            return [pscustomobject]$result
        }
        if ($TimeoutMs -lt 1) { $TimeoutMs = 1 }
        $req = [System.Net.HttpWebRequest]::Create($uriObj)
        $req.Method = $Method.ToUpperInvariant()
        $req.AllowAutoRedirect = $false
        $req.Proxy = $null
        $req.Timeout = $TimeoutMs
        $req.ReadWriteTimeout = $TimeoutMs
        $req.KeepAlive = $false
        $req.UserAgent = $UserAgent
        $req.Accept = '*/*'
        $req.CachePolicy = New-Object System.Net.Cache.RequestCachePolicy -ArgumentList ([System.Net.Cache.RequestCacheLevel]::NoCacheNoStore)
        try { $req.ServicePoint.Expect100Continue = $false } catch { }
        if ($CookieContainer -ne $null) { $req.CookieContainer = $CookieContainer }
        if (-not [string]::IsNullOrWhiteSpace($Referer)) {
            try { $req.Referer = $Referer } catch { }
        }
        if ($req.Method -eq 'POST') {
            $bytes = [System.Text.Encoding]::UTF8.GetBytes([string]$Body)
            $req.ContentType = 'application/x-www-form-urlencoded'
            $req.ContentLength = $bytes.Length
            $reqStream = $req.GetRequestStream()
            try {
                $reqStream.Write($bytes, 0, $bytes.Length)
            } finally {
                $reqStream.Dispose()
            }
        }
        try {
            $response = [System.Net.HttpWebResponse]$req.GetResponse()
        } catch [System.Net.WebException] {
            $webEx = $_.Exception
            if ($webEx -ne $null -and $webEx.Response -ne $null) {
                $response = [System.Net.HttpWebResponse]$webEx.Response
            } else {
                $result.Error = Get-NitcErrorText $webEx
                return [pscustomobject]$result
            }
        }
        $result.Ok = $true
        $result.StatusCode = [int]$response.StatusCode
        $result.StatusDescription = [string]$response.StatusDescription
        $result.Location = $response.Headers['Location']
        $headers = @{}
        foreach ($key in $response.Headers.AllKeys) {
            if ($key -eq $null) { continue }
            $headers[([string]$key).ToLowerInvariant()] = [string]$response.Headers[$key]
        }
        $result.Headers = $headers
        try {
            $stream = $response.GetResponseStream()
            if ($stream -ne $null) {
                $reader = New-Object System.IO.StreamReader -ArgumentList $stream, ([System.Text.Encoding]::UTF8), $true
                $result.Body = [string]$reader.ReadToEnd()
            }
        } catch {
            $result.Body = ''
        }
        return [pscustomobject]$result
    } catch {
        $result.Ok = $false
        $result.Error = Get-NitcErrorText $_.Exception
        return [pscustomobject]$result
    } finally {
        if ($reader -ne $null) { try { $reader.Dispose() } catch { } }
        if ($stream -ne $null) { try { $stream.Dispose() } catch { } }
        if ($response -ne $null) { try { $response.Close() } catch { } }
    }
}

function Invoke-NitcPortalRequest {
    param(
        [string]$Uri,
        [string]$Method = 'GET',
        [string]$Body = $null,
        [System.Net.CookieContainer]$CookieContainer = $null,
        [string]$Referer = $null,
        [int]$TimeoutMs = 6000,
        [string[]]$ExtraHosts = @(),
        [int]$MaxRedirects = 6,
        [DateTime]$Deadline = [DateTime]::MaxValue
    )
    $currentUri = $Uri
    $currentMethod = $Method
    $currentBody = $Body
    $currentReferer = $Referer
    $lastResult = $null
    for ($hop = 0; $hop -le $MaxRedirects; $hop++) {
        $h = Get-NitcUriHost $currentUri
        if ($h -eq $null -or -not (Test-AllowedPortalHost -HostName $h -ExtraHosts $ExtraHosts)) {
            if ($lastResult -ne $null) { return $lastResult }
            return [pscustomobject]@{
                Ok = $false
                StatusCode = 0
                StatusDescription = ''
                Body = ''
                Location = $null
                Headers = @{}
                Error = ('Host not allowed: ' + [string]$h)
                Url = $currentUri
            }
        }
        $hopTimeoutMs = $TimeoutMs
        if ($Deadline -ne [DateTime]::MaxValue) {
            $remainingMs = [int][Math]::Floor(($Deadline - [DateTime]::UtcNow).TotalMilliseconds)
            if ($remainingMs -lt 250) {
                if ($lastResult -ne $null) { return $lastResult }
                return [pscustomobject]@{
                    Ok = $false
                    StatusCode = 0
                    StatusDescription = ''
                    Body = ''
                    Location = $null
                    Headers = @{}
                    Error = 'Time budget exceeded.'
                    Url = $currentUri
                }
            }
            if ($remainingMs -lt $hopTimeoutMs) { $hopTimeoutMs = $remainingMs }
        }
        $resp = Send-NitcHttpRequest -Uri $currentUri -Method $currentMethod -Body $currentBody -CookieContainer $CookieContainer -Referer $currentReferer -TimeoutMs $hopTimeoutMs
        $resp | Add-Member -NotePropertyName Url -NotePropertyValue $currentUri -Force
        if (-not $resp.Ok) { return $resp }
        $lastResult = $resp
        if ($resp.StatusCode -ge 300 -and $resp.StatusCode -lt 400 -and -not [string]::IsNullOrWhiteSpace($resp.Location) -and $hop -lt $MaxRedirects) {
            $decodedLocation = [System.Net.WebUtility]::HtmlDecode([string]$resp.Location).Trim()
            $next = Resolve-NitcUrl -BaseUri $currentUri -Relative $decodedLocation
            if ([string]::IsNullOrWhiteSpace($next)) { return $resp }
            $nextHost = Get-NitcUriHost $next
            if ($nextHost -eq $null -or -not (Test-AllowedPortalHost -HostName $nextHost -ExtraHosts $ExtraHosts)) {
                return $resp
            }
            # Do not leak a query string from the previous URL (a GET login
            # can carry credentials there) in the Referer header.
            try {
                $refBuilder = New-Object System.UriBuilder($currentUri)
                $refBuilder.Query = ''
                $refBuilder.Fragment = ''
                $currentReferer = $refBuilder.Uri.AbsoluteUri
            } catch {
                $currentReferer = $currentUri
            }
            $currentUri = $next
            $currentMethod = 'GET'
            $currentBody = $null
            continue
        }
        return $resp
    }
    return $lastResult
}

function Get-HtmlTagAttributes {
    param([string]$AttributeText)
    $attrs = @{}
    if ([string]::IsNullOrEmpty($AttributeText)) { return $attrs }
    $rx = [regex]'([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|''([^'']*)''|([^\s"''=<>`]+)))?'
    foreach ($m in $rx.Matches($AttributeText)) {
        $name = $m.Groups[1].Value.ToLowerInvariant()
        if ($attrs.ContainsKey($name)) { continue }
        $value = ''
        if ($m.Groups[2].Success) { $value = $m.Groups[2].Value }
        elseif ($m.Groups[3].Success) { $value = $m.Groups[3].Value }
        elseif ($m.Groups[4].Success) { $value = $m.Groups[4].Value }
        $attrs[$name] = [System.Net.WebUtility]::HtmlDecode($value)
    }
    return $attrs
}

function Get-NitcHtmlInputs {
    param([string]$Html)
    $inputs = New-Object System.Collections.ArrayList
    if ([string]::IsNullOrEmpty($Html)) { return $inputs.ToArray() }
    $opts = [System.Text.RegularExpressions.RegexOptions]::IgnoreCase
    $tagRx = [regex]::new('<(input|button)\b((?:"[^"]*"|''[^'']*''|[^''">])*)>', $opts)
    $closeOpts = [System.Text.RegularExpressions.RegexOptions]::IgnoreCase -bor [System.Text.RegularExpressions.RegexOptions]::Singleline
    foreach ($m in $tagRx.Matches($Html)) {
        $tag = $m.Groups[1].Value.ToLowerInvariant()
        $attrs = Get-HtmlTagAttributes $m.Groups[2].Value
        if (-not $attrs.ContainsKey('name')) { continue }
        $name = [string]$attrs['name']
        if ([string]::IsNullOrWhiteSpace($name)) { continue }
        $type = ''
        if ($attrs.ContainsKey('type')) { $type = ([string]$attrs['type']).Trim().ToLowerInvariant() }
        if ([string]::IsNullOrWhiteSpace($type)) {
            if ($tag -eq 'button') { $type = 'submit' } else { $type = 'text' }
        }
        $label = ''
        if ($tag -eq 'button') {
            $rest = $Html.Substring($m.Index + $m.Length)
            $innerMatch = [regex]::Match($rest, '^(.*?)</button\s*>', $closeOpts)
            if ($innerMatch.Success) {
                $label = [regex]::Replace($innerMatch.Groups[1].Value, '<[^>]*>', ' ')
                $label = [System.Net.WebUtility]::HtmlDecode($label)
                $label = ([regex]::Replace($label, '\s+', ' ')).Trim()
            }
        }
        $value = ''
        if ($attrs.ContainsKey('value')) {
            $value = [string]$attrs['value']
        } elseif ($tag -eq 'button') {
            $value = $label
        }
        $checked = [bool]$attrs.ContainsKey('checked')
        [void]$inputs.Add([pscustomobject]@{
            Type = $type
            Name = $name
            Value = $value
            Checked = $checked
            Label = $label
        })
    }
    return $inputs.ToArray()
}

function Test-NitcSophosPage {
    param([string]$Url, [string]$Body)
    try {
        $u = [System.Uri]$Url
        if ($u.Port -eq 8090) { return $true }
        if ($u.AbsolutePath.IndexOf('httpclient.html', [System.StringComparison]::OrdinalIgnoreCase) -ge 0) { return $true }
    } catch {
    }
    if (-not [string]::IsNullOrEmpty($Body)) {
        if ($Body.IndexOf('httpclient.html', [System.StringComparison]::OrdinalIgnoreCase) -ge 0) { return $true }
    }
    return $false
}

function Get-NitcSophosMessage {
    param([string]$Body)
    if ([string]::IsNullOrEmpty($Body)) { return $null }
    $opts = [System.Text.RegularExpressions.RegexOptions]::IgnoreCase -bor [System.Text.RegularExpressions.RegexOptions]::Singleline
    $m = [regex]::Match($Body, '<message\b[^>]*>\s*<!\[CDATA\[(.*?)\]\]>\s*</message\s*>', $opts)
    if ($m.Success) {
        return ([System.Net.WebUtility]::HtmlDecode($m.Groups[1].Value)).Trim()
    }
    $m2 = [regex]::Match($Body, '<message\b[^>]*>(.*?)</message\s*>', $opts)
    if ($m2.Success) {
        return ([System.Net.WebUtility]::HtmlDecode($m2.Groups[1].Value)).Trim()
    }
    return $null
}

function Join-NitcUrlQuery {
    param([string]$Url, [string]$Query)
    if ([string]::IsNullOrEmpty($Query)) { return $Url }
    if ($Url.Contains('?')) {
        if ($Url.EndsWith('?') -or $Url.EndsWith('&')) { return $Url + $Query }
        return $Url + '&' + $Query
    }
    return $Url + '?' + $Query
}

function Invoke-NitcProbeOnce {
    param([string]$Url, [int]$TimeoutMs)
    $urlText = [string]$Url
    $out = [ordered]@{
        Status = 'Failed'
        PortalUrl = $null
        Body = $null
        Reason = ''
        ProbeUrl = $urlText
        Retryable = $false
    }
    if ([string]::IsNullOrWhiteSpace($urlText)) {
        $out.Reason = 'No probe URL configured.'
        $out.Retryable = $true
        return [pscustomobject]$out
    }
    $uri = $null
    if (-not [System.Uri]::TryCreate($urlText, [System.UriKind]::Absolute, [ref]$uri) -or ($uri.Scheme -ne 'http' -and $uri.Scheme -ne 'https')) {
        $out.Reason = 'Invalid probe URL.'
        return [pscustomobject]$out
    }
    $probeHost = $uri.Host
    $resp = Send-NitcHttpRequest -Uri $uri.AbsoluteUri -Method 'GET' -TimeoutMs $TimeoutMs
    if (-not $resp.Ok) {
        $out.Reason = [string]$resp.Error
        $out.Retryable = $true
        return [pscustomobject]$out
    }
    $code = [int]$resp.StatusCode
    $body = [string]$resp.Body
    if ($code -eq 204) {
        $out.Status = 'Online'
        $out.Reason = 'HTTP 204'
        return [pscustomobject]$out
    }
    if ($code -ge 300 -and $code -lt 400 -and -not [string]::IsNullOrWhiteSpace($resp.Location)) {
        $decodedLocation = [System.Net.WebUtility]::HtmlDecode([string]$resp.Location).Trim()
        $target = Resolve-NitcUrl -BaseUri $uri.AbsoluteUri -Relative $decodedLocation
        $targetHost = Get-NitcUriHost $target
        if ($targetHost -ne $null -and $targetHost -ieq $probeHost) {
            $targetUri = $null
            if ([System.Uri]::TryCreate($target, [System.UriKind]::Absolute, [ref]$targetUri)) {
                if ($targetUri.Scheme -eq 'https' -and $uri.Scheme -eq 'http') {
                    $out.Status = 'Online'
                    $out.Reason = 'Redirect upgrade to HTTPS on same host'
                    return [pscustomobject]$out
                }
            }
        }
        $out.Status = 'Captive'
        $out.PortalUrl = [string]$target
        $out.Reason = 'HTTP redirect'
        $capturedBody = $body
        if ([string]::IsNullOrEmpty($capturedBody)) {
            $fetchUrl = [string]$target
            for ($hop = 0; $hop -lt 4; $hop++) {
                $fetchResp = Send-NitcHttpRequest -Uri $fetchUrl -Method 'GET' -TimeoutMs $TimeoutMs
                if (-not $fetchResp.Ok) { break }
                if (-not [string]::IsNullOrEmpty([string]$fetchResp.Body)) {
                    $capturedBody = [string]$fetchResp.Body
                }
                if ($fetchResp.StatusCode -ge 300 -and $fetchResp.StatusCode -lt 400 -and -not [string]::IsNullOrWhiteSpace($fetchResp.Location)) {
                    $fetchDecoded = [System.Net.WebUtility]::HtmlDecode([string]$fetchResp.Location).Trim()
                    $fetchNext = Resolve-NitcUrl -BaseUri $fetchUrl -Relative $fetchDecoded
                    if ([string]::IsNullOrWhiteSpace($fetchNext) -or $fetchNext -eq $fetchUrl) { break }
                    $fetchUrl = $fetchNext
                    continue
                }
                break
            }
        }
        $out.Body = $capturedBody
        return [pscustomobject]$out
    }
    $redirect = Get-HtmlRedirect -Html $body -BaseUri $uri.AbsoluteUri
    if (-not [string]::IsNullOrWhiteSpace($redirect)) {
        $out.Status = 'Captive'
        $out.PortalUrl = [string]$redirect
        $out.Body = $body
        $out.Reason = 'HTML redirect'
        return [pscustomobject]$out
    }
    $forms = @(Get-HtmlForms -Html $body -BaseUri $uri.AbsoluteUri)
    $hasPassword = $false
    foreach ($f in $forms) {
        if ($f -ne $null -and $f.HasPassword) { $hasPassword = $true; break }
    }
    if ($hasPassword) {
        $out.Status = 'Captive'
        $out.PortalUrl = $uri.AbsoluteUri
        $out.Body = $body
        $out.Reason = 'Password form'
        return [pscustomobject]$out
    }
    if ($code -ge 200 -and $code -lt 300) {
        $out.Status = 'Online'
        $out.Reason = ('HTTP ' + [string]$code)
        return [pscustomobject]$out
    }
    $out.Status = 'Failed'
    $out.Reason = ('HTTP ' + [string]$code)
    $out.Retryable = ($code -ge 500 -and $code -lt 600)
    return [pscustomobject]$out
}

<#
.SYNOPSIS
Returns the per-user installation paths for NITC WiFi Auto Login.
#>
function Get-NitcWifiPaths {
    [CmdletBinding()]
    param()
    $installDir = Join-Path $env:LOCALAPPDATA 'NitcWifi'
    $logDir = Join-Path $installDir 'logs'
    return [pscustomobject]@{
        InstallDir = $installDir
        ConfigPath = (Join-Path $installDir 'config.json')
        CredentialPath = (Join-Path $installDir 'credentials.dat')
        StatePath = (Join-Path $installDir 'state.json')
        LogDir = $logDir
        LogPath = (Join-Path $logDir 'nitc-wifi.log')
        TaskName = 'NitcWifi-AutoLogin'
    }
}

<#
.SYNOPSIS
Returns $true when the current process is running elevated.
#>
function Test-IsElevated {
    [CmdletBinding()]
    param()
    try {
        $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object System.Security.Principal.WindowsPrincipal($identity)
        return [bool]$principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch {
        return $false
    }
}

<#
.SYNOPSIS
Checks whether a host is an allowed captive-portal host.
.DESCRIPTION
Allows RFC1918 private IPv4 addresses, loopback 127/8, link-local 169.254/16,
nitc.ac.in and subdomains, and exact (case-insensitive) matches in ExtraHosts.
#>
function Test-AllowedPortalHost {
    [CmdletBinding()]
    param(
        [string]$HostName,
        [string[]]$ExtraHosts = @()
    )
    if ([string]::IsNullOrWhiteSpace($HostName)) { return $false }
    $h = $HostName.Trim().ToLowerInvariant()
    if ($h.StartsWith('[') -and $h.EndsWith(']') -and $h.Length -gt 2) {
        $h = $h.Substring(1, $h.Length - 2)
    }
    if ($ExtraHosts -ne $null) {
        foreach ($entry in $ExtraHosts) {
            if ([string]::IsNullOrWhiteSpace($entry)) { continue }
            $candidate = ([string]$entry).Trim().ToLowerInvariant()
            if ($candidate.StartsWith('[') -and $candidate.EndsWith(']') -and $candidate.Length -gt 2) {
                $candidate = $candidate.Substring(1, $candidate.Length - 2)
            }
            if ($candidate -ne '' -and $candidate -eq $h) { return $true }
        }
    }
    if ($h -eq 'nitc.ac.in' -or $h.EndsWith('.nitc.ac.in')) { return $true }
    if ($h -notmatch '^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$') { return $false }
    $ip = $null
    if (-not [System.Net.IPAddress]::TryParse($h, [ref]$ip)) { return $false }
    if ($ip.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork) { return $false }
    $b = $ip.GetAddressBytes()
    if ($b.Length -ne 4) { return $false }
    if ($b[0] -eq 10) { return $true }
    if ($b[0] -eq 172 -and $b[1] -ge 16 -and $b[1] -le 31) { return $true }
    if ($b[0] -eq 192 -and $b[1] -eq 168) { return $true }
    if ($b[0] -eq 127) { return $true }
    if ($b[0] -eq 169 -and $b[1] -eq 254) { return $true }
    return $false
}

<#
.SYNOPSIS
Parses HTML forms and their inputs.
#>
function Get-HtmlForms {
    [CmdletBinding()]
    param(
        [string]$Html,
        [string]$BaseUri
    )
    $forms = New-Object System.Collections.ArrayList
    if ([string]::IsNullOrEmpty($Html)) { return $forms.ToArray() }
    # Ignore markup that only exists inside embedded scripts or styles. Portal
    # pages often contain logout or redirect forms as JavaScript strings.
    $cleanHtml = [regex]::Replace($Html, '(?is)<script\b[^>]*>.*?</script\s*>', ' ')
    $cleanHtml = [regex]::Replace($cleanHtml, '(?is)<style\b[^>]*>.*?</style\s*>', ' ')
    $opts = [System.Text.RegularExpressions.RegexOptions]::IgnoreCase -bor [System.Text.RegularExpressions.RegexOptions]::Singleline
    $formRx = [regex]::new('<form\b((?:"[^"]*"|''[^'']*''|[^''">])*)>(.*?)(?:</form\s*>|\z)', $opts)
    foreach ($m in $formRx.Matches($cleanHtml)) {
        $attrs = Get-HtmlTagAttributes $m.Groups[1].Value
        $actionAttr = ''
        if ($attrs.ContainsKey('action')) { $actionAttr = [string]$attrs['action'] }
        if ([string]::IsNullOrWhiteSpace($actionAttr)) {
            $action = [string]$BaseUri
        } else {
            $action = Resolve-NitcUrl -BaseUri $BaseUri -Relative $actionAttr
        }
        $method = 'get'
        if ($attrs.ContainsKey('method') -and -not [string]::IsNullOrWhiteSpace([string]$attrs['method'])) {
            $method = ([string]$attrs['method']).Trim().ToLowerInvariant()
        }
        $inputs = @(Get-NitcHtmlInputs -Html $m.Groups[2].Value)
        $hasPassword = $false
        foreach ($inp in $inputs) {
            if ($inp.Type -eq 'password') { $hasPassword = $true; break }
        }
        [void]$forms.Add([pscustomobject]@{
            Action = $action
            Method = $method
            Inputs = $inputs
            HasPassword = $hasPassword
        })
    }
    if ($forms.Count -eq 0) {
        $loose = @(Get-NitcHtmlInputs -Html $cleanHtml)
        $looseHasPassword = $false
        foreach ($inp in $loose) {
            if ($inp.Type -eq 'password') { $looseHasPassword = $true; break }
        }
        if ($looseHasPassword) {
            [void]$forms.Add([pscustomobject]@{
                Action = [string]$BaseUri
                Method = 'post'
                Inputs = $loose
                HasPassword = $true
            })
        }
    }
    return $forms.ToArray()
}

function Test-NitcLogoutForm {
    param([object]$Form)
    if ($null -eq $Form) { return $true }
    $text = [string]$Form.Action
    if ($null -ne $Form.Inputs) {
        foreach ($inp in @($Form.Inputs)) {
            if ($null -eq $inp) { continue }
            $text = $text + ' ' + [string]$inp.Name + '=' + [string]$inp.Value + ' ' + [string]$inp.Label
        }
    }
    return ($text -match '(?i)(logout|log_out|log-out|signout|sign_out|sign-out|disconnect)')
}

<#
.SYNOPSIS
Finds a meta-refresh or JavaScript redirect in HTML and resolves it.
#>
function Get-HtmlRedirect {
    [CmdletBinding()]
    param(
        [string]$Html,
        [string]$BaseUri
    )
    if ([string]::IsNullOrEmpty($Html)) { return $null }
    $opts = [System.Text.RegularExpressions.RegexOptions]::IgnoreCase
    $metaRx = [regex]::new('<meta\b((?:"[^"]*"|''[^'']*''|[^''">])*)>', $opts)
    foreach ($m in $metaRx.Matches($Html)) {
        $attrs = Get-HtmlTagAttributes $m.Groups[1].Value
        if (-not $attrs.ContainsKey('http-equiv') -or -not $attrs.ContainsKey('content')) { continue }
        if (([string]$attrs['http-equiv']).Trim().ToLowerInvariant() -ne 'refresh') { continue }
        $content = [string]$attrs['content']
        $url = $null
        $um = [regex]::Match($content, '(?i)\burl\s*=\s*(?:"([^"]*)"|''([^'']*)''|([^\s;]+))')
        if ($um.Success) {
            if ($um.Groups[1].Success) { $url = $um.Groups[1].Value }
            elseif ($um.Groups[2].Success) { $url = $um.Groups[2].Value }
            else { $url = $um.Groups[3].Value }
        } else {
            $idx = $content.IndexOf(';')
            if ($idx -ge 0) {
                $part = $content.Substring($idx + 1).Trim()
                if ($part.Length -ge 2 -and (($part.StartsWith('"') -and $part.EndsWith('"')) -or ($part.StartsWith("'") -and $part.EndsWith("'")))) {
                    $part = $part.Substring(1, $part.Length - 2)
                }
                $url = $part
            }
        }
        if (-not [string]::IsNullOrWhiteSpace($url)) {
            $decoded = [System.Net.WebUtility]::HtmlDecode($url).Trim()
            if ($decoded -ne '') {
                return Resolve-NitcUrl -BaseUri $BaseUri -Relative $decoded
            }
        }
    }
    $patterns = @(
        '(?is)location\s*\.\s*replace\s*\(\s*(["''])(.*?)\1',
        '(?is)location\s*\.\s*assign\s*\(\s*(["''])(.*?)\1',
        '(?is)(?:(?:window|document|top|parent|self)\s*\.\s*)*location(?:\s*\.\s*href)?\s*=(?!=)\s*(["''])(.*?)\1'
    )
    foreach ($pattern in $patterns) {
        $m = [regex]::Match($Html, $pattern)
        if ($m.Success) {
            $raw = $m.Groups[2].Value
            $decoded = [System.Net.WebUtility]::HtmlDecode($raw).Trim()
            if ($decoded -ne '') {
                return Resolve-NitcUrl -BaseUri $BaseUri -Relative $decoded
            }
        }
    }
    return $null
}

<#
.SYNOPSIS
Builds a URL-encoded form body with credentials filled in.
#>
function Get-HtmlFormBody {
    [CmdletBinding()]
    param(
        $Form,
        [string]$Username,
        [string]$Password
    )
    if ($Form -eq $null) { return '' }
    if ($Username -eq $null) { $Username = '' }
    if ($Password -eq $null) { $Password = '' }
    $inputs = @()
    if ($Form.Inputs -ne $null) { $inputs = @($Form.Inputs) }
    $userIndex = -1
    $firstTextualIndex = -1
    for ($i = 0; $i -lt $inputs.Count; $i++) {
        $inp = $inputs[$i]
        if ($inp -eq $null) { continue }
        $type = ([string]$inp.Type).Trim().ToLowerInvariant()
        if ($type -eq '') { $type = 'text' }
        if ($type -eq 'text' -or $type -eq 'email' -or $type -eq 'tel' -or $type -eq 'number' -or $type -eq 'search') {
            if ($firstTextualIndex -lt 0) { $firstTextualIndex = $i }
            $name = [string]$inp.Name
            if ($name -match '(?i)user|login|uid|email|name|id') { $userIndex = $i; break }
        }
    }
    if ($userIndex -lt 0) { $userIndex = $firstTextualIndex }
    $positiveSubmit = '(?i)log\s*in|sign\s*in|accept|connect|continue|submit'
    $negativeSubmit = '(?i)cancel|reset|forgot'
    $submitIndex = -1
    for ($i = 0; $i -lt $inputs.Count; $i++) {
        $inp = $inputs[$i]
        if ($inp -eq $null) { continue }
        $type = ([string]$inp.Type).Trim().ToLowerInvariant()
        if ($type -ne 'submit') { continue }
        $value = [string]$inp.Value
        $label = ''
        if ($inp.PSObject.Properties['Label'] -and $inp.Label -ne $null) { $label = [string]$inp.Label }
        $text = ($value + ' ' + $label).Trim()
        if ($text -match $positiveSubmit) { $submitIndex = $i; break }
    }
    if ($submitIndex -lt 0) {
        for ($i = 0; $i -lt $inputs.Count; $i++) {
            $inp = $inputs[$i]
            if ($inp -eq $null) { continue }
            $type = ([string]$inp.Type).Trim().ToLowerInvariant()
            if ($type -ne 'submit') { continue }
            $name = [string]$inp.Name
            $value = [string]$inp.Value
            $label = ''
            if ($inp.PSObject.Properties['Label'] -and $inp.Label -ne $null) { $label = [string]$inp.Label }
            $all = $name + ' ' + $value + ' ' + $label
            if ($all -notmatch $negativeSubmit) { $submitIndex = $i; break }
        }
    }
    $parts = New-Object System.Collections.ArrayList
    for ($i = 0; $i -lt $inputs.Count; $i++) {
        $inp = $inputs[$i]
        if ($inp -eq $null) { continue }
        $name = [string]$inp.Name
        if ([string]::IsNullOrWhiteSpace($name)) { continue }
        $type = ([string]$inp.Type).Trim().ToLowerInvariant()
        if ($type -eq '') { $type = 'text' }
        $value = ''
        if ($inp.Value -ne $null) { $value = [string]$inp.Value }
        $checked = $false
        if ($inp.PSObject.Properties['Checked'] -and $inp.Checked -ne $null) { $checked = [bool]$inp.Checked }
        $include = $false
        $outValue = ''
        if ($i -eq $userIndex) {
            $include = $true
            $outValue = $Username
        } elseif ($type -eq 'password') {
            $include = $true
            $outValue = $Password
        } elseif ($type -eq 'checkbox') {
            if ($checked) {
                $include = $true
                if ([string]::IsNullOrEmpty($value)) { $outValue = 'on' } else { $outValue = $value }
            }
        } elseif ($type -eq 'radio') {
            if ($checked) {
                $include = $true
                $outValue = $value
            }
        } elseif ($type -eq 'reset' -or $type -eq 'button' -or $type -eq 'file' -or $type -eq 'image') {
            $include = $false
        } elseif ($type -eq 'submit') {
            if ($i -eq $submitIndex) {
                $include = $true
                $outValue = $value
            }
        } else {
            $include = $true
            $outValue = $value
        }
        if ($include) {
            $encodedName = [System.Uri]::EscapeDataString($name)
            $encodedValue = [System.Uri]::EscapeDataString($outValue)
            [void]$parts.Add($encodedName + '=' + $encodedValue)
        }
    }
    return ($parts.ToArray() -join '&')
}

<#
.SYNOPSIS
Checks HTML text for known login failure phrases.
#>
function Test-LoginFailureHtml {
    [CmdletBinding()]
    param([string]$Html)
    if ([string]::IsNullOrEmpty($Html)) { return $false }
    $text = [regex]::Replace($Html, '(?is)<script\b[^>]*>.*?</script\s*>', ' ')
    $text = [regex]::Replace($text, '(?is)<style\b[^>]*>.*?</style\s*>', ' ')
    $text = [regex]::Replace($text, '<[^>]*>', ' ')
    $text = [System.Net.WebUtility]::HtmlDecode($text)
    $text = [regex]::Replace($text, '\s+', ' ')
    $pattern = '(?i)invalid\s+username|invalid\s+password|invalid\s+credentials|incorrect\s+username|incorrect\s+password|wrong\s+password|authentication\s+fail|login\s+fail|access\s+denied|not\s+valid'
    return [regex]::IsMatch($text, $pattern)
}

<#
.SYNOPSIS
Probes connectivity and classifies it as Online, Captive, or Failed.
#>
function Get-ConnectivityStatus {
    [CmdletBinding()]
    param(
        [string]$ProbeUrl,
        [string]$ProbeIpUrl,
        [int]$TimeoutMs = 5000,
        [int]$Retries = 1,
        [int]$RetryDelayMs = 1000
    )
    if ($Retries -lt 0) { $Retries = 0 }
    $first = $null
    for ($attempt = 0; $attempt -le $Retries; $attempt++) {
        $r = Invoke-NitcProbeOnce -Url $ProbeUrl -TimeoutMs $TimeoutMs
        if ($attempt -eq 0) { $first = $r }
        if ($r.Status -ne 'Failed' -or -not $r.Retryable) {
            $first = $r
            break
        }
        if ($attempt -lt $Retries -and $RetryDelayMs -gt 0) {
            Start-Sleep -Milliseconds $RetryDelayMs
        }
    }
    if ($first.Status -eq 'Failed' -and $first.Retryable -and -not [string]::IsNullOrWhiteSpace($ProbeIpUrl)) {
        $fallback = Invoke-NitcProbeOnce -Url $ProbeIpUrl -TimeoutMs $TimeoutMs
        if ($fallback.Status -eq 'Online' -or $fallback.Status -eq 'Captive') {
            return [pscustomobject][ordered]@{
                Status = $fallback.Status
                PortalUrl = $fallback.PortalUrl
                Body = $fallback.Body
                Reason = $fallback.Reason
                ProbeUrl = $fallback.ProbeUrl
            }
        }
    }
    return [pscustomobject][ordered]@{
        Status = $first.Status
        PortalUrl = $first.PortalUrl
        Body = $first.Body
        Reason = $first.Reason
        ProbeUrl = $first.ProbeUrl
    }
}

<#
.SYNOPSIS
Logs in to a captive portal using the supplied credentials.
#>
function Invoke-PortalLogin {
    [CmdletBinding()]
    param(
        [string]$PortalUrl,
        [string]$Username,
        [string]$Password,
        [string[]]$AllowedHosts = @(),
        [string]$FallbackPfsenseUrl = $null,
        [string]$ProbeUrl = $null,
        [string]$ProbeIpUrl = $null,
        [int]$TimeoutMs = 6000,
        [int]$VerifyDelayMs = 1200,
        [int]$MaxTotalSeconds = 90
    )
    if ($Username -eq $null) { $Username = '' }
    if ($Password -eq $null) { $Password = '' }
    $startUrl = [string]$PortalUrl
    $extraHosts = @()
    if ($AllowedHosts -ne $null) {
        foreach ($entry in $AllowedHosts) {
            if (-not [string]::IsNullOrWhiteSpace($entry)) {
                $extraHosts += ([string]$entry).Trim()
            }
        }
    }
    $result = [ordered]@{
        Success = $false
        Message = ''
        PageUrl = $startUrl
        Submitted = $false
    }
    $startUri = $null
    if ([string]::IsNullOrWhiteSpace($startUrl) -or -not [System.Uri]::TryCreate($startUrl, [System.UriKind]::Absolute, [ref]$startUri) -or ($startUri.Scheme -ne 'http' -and $startUri.Scheme -ne 'https')) {
        $result.Message = 'Invalid portal URL.'
        return [pscustomobject]$result
    }
    $startResolved = $startUri.AbsoluteUri
    $result.PageUrl = $startResolved
    if ($MaxTotalSeconds -lt 5) { $MaxTotalSeconds = 5 }
    $overallDeadline = [DateTime]::UtcNow.AddSeconds($MaxTotalSeconds)
    # Keep a few seconds for the final verification probe.
    $requestDeadline = $overallDeadline.AddSeconds(-8)
    if ($requestDeadline -le [DateTime]::UtcNow) { $requestDeadline = $overallDeadline.AddSeconds(-1) }
    $startHost = $startUri.Host
    if (-not (Test-AllowedPortalHost -HostName $startHost -ExtraHosts $extraHosts)) {
        $result.Message = ('Portal host not allowed: ' + $startHost)
        return [pscustomobject]$result
    }
    if ([string]::IsNullOrWhiteSpace($ProbeUrl)) {
        $ProbeUrl = 'http://connectivitycheck.gstatic.com/generate_204'
    }
    if ([string]::IsNullOrWhiteSpace($ProbeIpUrl)) {
        $ProbeIpUrl = 'http://1.1.1.1/'
    }
    $script:NitcTlsExtraHosts = $extraHosts
    Initialize-NitcHttpTls
    try {
        $cookieContainer = New-Object System.Net.CookieContainer
        $currentUrl = $startResolved
        $body = $null
        $submitted = $false
        $pageUrl = $null
        $rejected = $false
        $noForm = $false
        $failureMessage = ''
        $termsSignatures = @{}
        for ($step = 0; $step -lt 8; $step++) {
            if ([DateTime]::UtcNow -ge $requestDeadline) {
                $failureMessage = 'Login timed out.'
                break
            }
            if ($body -eq $null) {
                $resp = Invoke-NitcPortalRequest -Uri $currentUrl -Method 'GET' -CookieContainer $cookieContainer -TimeoutMs $TimeoutMs -ExtraHosts $extraHosts -Deadline $requestDeadline
                if (-not $resp.Ok) {
                    $noForm = $true
                    $failureMessage = ('Portal request failed: ' + [string]$resp.Error)
                    break
                }
                $currentUrl = [string]$resp.Url
                $body = [string]$resp.Body
            }
            $pageHost = Get-NitcUriHost $currentUrl
            if ($pageHost -eq $null -or -not (Test-AllowedPortalHost -HostName $pageHost -ExtraHosts $extraHosts)) {
                $noForm = $true
                break
            }
            if (Test-NitcSophosPage -Url $currentUrl -Body $body) {
                $sophosUri = [System.Uri]$currentUrl
                $endpoint = (New-Object System.UriBuilder($sophosUri.Scheme, $sophosUri.Host, $sophosUri.Port, '/login.xml')).Uri.AbsoluteUri
                $endpointHost = Get-NitcUriHost $endpoint
                if ($endpointHost -eq $null -or -not (Test-AllowedPortalHost -HostName $endpointHost -ExtraHosts $extraHosts)) {
                    $failureMessage = 'Portal login endpoint not allowed.'
                    break
                }
                $pageUrl = $currentUrl
                $epoch = [DateTime]'1970-01-01T00:00:00Z'
                $ms = [long][Math]::Floor(([DateTime]::UtcNow - $epoch).TotalMilliseconds)
                $sophosBody = 'mode=191&username=' + [System.Uri]::EscapeDataString($Username) + '&password=' + [System.Uri]::EscapeDataString($Password) + '&a=' + [string]$ms + '&producttype=0'
                $submitted = $true
                $resp = Invoke-NitcPortalRequest -Uri $endpoint -Method 'POST' -Body $sophosBody -CookieContainer $cookieContainer -Referer $currentUrl -TimeoutMs $TimeoutMs -ExtraHosts $extraHosts -Deadline $requestDeadline
                if (-not $resp.Ok) {
                    $failureMessage = ('Portal request failed: ' + [string]$resp.Error)
                    break
                }
                $sophosMessage = Get-NitcSophosMessage -Body ([string]$resp.Body)
                if ($sophosMessage -ne $null -and -not [string]::IsNullOrWhiteSpace($sophosMessage)) {
                    if ($sophosMessage -notmatch '(?i)signed\s+in|logged\s+in|logged\s+on|success|welcome') {
                        $rejected = $true
                        $failureMessage = 'Portal rejected the credentials.'
                    }
                }
                if (Test-LoginFailureHtml -Html ([string]$resp.Body)) {
                    $rejected = $true
                    $failureMessage = 'Portal rejected the credentials.'
                }
                break
            }
            $forms = @(Get-HtmlForms -Html $body -BaseUri $currentUrl)
            $pwForm = $null
            foreach ($f in $forms) {
                if ($f -ne $null -and $f.HasPassword) { $pwForm = $f; break }
            }
            if ($pwForm -ne $null) {
                if ($submitted) { break }
                $formPageUrl = $currentUrl
                $pageUrl = $formPageUrl
                $actionUrl = [string]$pwForm.Action
                $actionHost = Get-NitcUriHost $actionUrl
                if ($actionHost -eq $null -or -not (Test-AllowedPortalHost -HostName $actionHost -ExtraHosts $extraHosts)) {
                    $failureMessage = 'Portal action host not allowed.'
                    break
                }
                $fill = Get-HtmlFormBody -Form $pwForm -Username $Username -Password $Password
                $submitted = $true
                if ([string]$pwForm.Method -eq 'get') {
                    $submitUrl = Join-NitcUrlQuery -Url $actionUrl -Query $fill
                    $resp = Invoke-NitcPortalRequest -Uri $submitUrl -Method 'GET' -CookieContainer $cookieContainer -Referer $formPageUrl -TimeoutMs $TimeoutMs -ExtraHosts $extraHosts -Deadline $requestDeadline
                } else {
                    $resp = Invoke-NitcPortalRequest -Uri $actionUrl -Method 'POST' -Body $fill -CookieContainer $cookieContainer -Referer $formPageUrl -TimeoutMs $TimeoutMs -ExtraHosts $extraHosts -Deadline $requestDeadline
                }
                if (-not $resp.Ok) {
                    $failureMessage = ('Portal request failed: ' + [string]$resp.Error)
                    break
                }
                $currentUrl = [string]$resp.Url
                $body = [string]$resp.Body
                if (Test-LoginFailureHtml -Html $body) {
                    $rejected = $true
                    $failureMessage = 'Portal rejected the credentials.'
                    break
                }
                continue
            }
            $redirect = Get-HtmlRedirect -Html $body -BaseUri $currentUrl
            if (-not [string]::IsNullOrWhiteSpace($redirect)) {
                $redirectHost = Get-NitcUriHost $redirect
                if ($redirectHost -eq $null -or -not (Test-AllowedPortalHost -HostName $redirectHost -ExtraHosts $extraHosts)) {
                    $noForm = $true
                    break
                }
                $currentUrl = [string]$redirect
                $body = $null
                continue
            }
            if ((-not $submitted) -and ($forms.Count -gt 0)) {
                $form0 = $null
                foreach ($candidateForm in $forms) {
                    if ($null -ne $candidateForm -and (-not (Test-NitcLogoutForm -Form $candidateForm))) {
                        $form0 = $candidateForm
                        break
                    }
                }
                if ($null -eq $form0) {
                    $noForm = $true
                    break
                }
                $actionUrl = [string]$form0.Action
                $actionHost = Get-NitcUriHost $actionUrl
                if ($actionHost -eq $null -or -not (Test-AllowedPortalHost -HostName $actionHost -ExtraHosts $extraHosts)) {
                    $failureMessage = 'Portal action host not allowed.'
                    break
                }
                $sig = ([string]$form0.Method).ToLowerInvariant() + ' ' + $actionUrl
                if ($termsSignatures.ContainsKey($sig)) {
                    $noForm = $true
                    break
                }
                $termsSignatures[$sig] = $true
                $fill = Get-HtmlFormBody -Form $form0 -Username $Username -Password $Password
                if ([string]$form0.Method -eq 'get') {
                    $submitUrl = Join-NitcUrlQuery -Url $actionUrl -Query $fill
                    $resp = Invoke-NitcPortalRequest -Uri $submitUrl -Method 'GET' -CookieContainer $cookieContainer -Referer $currentUrl -TimeoutMs $TimeoutMs -ExtraHosts $extraHosts -Deadline $requestDeadline
                } else {
                    $resp = Invoke-NitcPortalRequest -Uri $actionUrl -Method 'POST' -Body $fill -CookieContainer $cookieContainer -Referer $currentUrl -TimeoutMs $TimeoutMs -ExtraHosts $extraHosts -Deadline $requestDeadline
                }
                if (-not $resp.Ok) {
                    $failureMessage = ('Portal request failed: ' + [string]$resp.Error)
                    break
                }
                $currentUrl = [string]$resp.Url
                $body = [string]$resp.Body
                if (Test-LoginFailureHtml -Html $body) {
                    $rejected = $true
                    $failureMessage = 'Portal rejected the credentials.'
                    break
                }
                continue
            }
            $noForm = $true
            break
        }
        if ((-not $submitted) -and ([DateTime]::UtcNow -lt $requestDeadline) -and -not [string]::IsNullOrWhiteSpace($FallbackPfsenseUrl)) {
            $fbUri = $null
            if ([System.Uri]::TryCreate($FallbackPfsenseUrl, [System.UriKind]::Absolute, [ref]$fbUri) -and ($fbUri.Scheme -eq 'http' -or $fbUri.Scheme -eq 'https') -and (Test-AllowedPortalHost -HostName $fbUri.Host -ExtraHosts $extraHosts)) {
                $fbResolved = $fbUri.AbsoluteUri
                $pageUrl = $fbResolved
                $fbBody = 'auth_user=' + [System.Uri]::EscapeDataString($Username) + '&auth_pass=' + [System.Uri]::EscapeDataString($Password) + '&redirurl=' + [System.Uri]::EscapeDataString([string]$ProbeUrl) + '&accept=Login'
                $submitted = $true
                $resp = Invoke-NitcPortalRequest -Uri $fbResolved -Method 'POST' -Body $fbBody -CookieContainer $cookieContainer -TimeoutMs $TimeoutMs -ExtraHosts $extraHosts -Deadline $requestDeadline
                if (-not $resp.Ok) {
                    $failureMessage = ('Portal request failed: ' + [string]$resp.Error)
                } else {
                    $fbResponseBody = [string]$resp.Body
                    if (Test-LoginFailureHtml -Html $fbResponseBody) {
                        $rejected = $true
                        $failureMessage = 'Portal rejected the credentials.'
                    } else {
                        $fbRedirect = Get-HtmlRedirect -Html $fbResponseBody -BaseUri ([string]$resp.Url)
                        if (-not [string]::IsNullOrWhiteSpace($fbRedirect)) {
                            $fbRedirectHost = Get-NitcUriHost $fbRedirect
                            if ($fbRedirectHost -ne $null -and (Test-AllowedPortalHost -HostName $fbRedirectHost -ExtraHosts $extraHosts)) {
                                $fbFollow = Invoke-NitcPortalRequest -Uri ([string]$fbRedirect) -Method 'GET' -CookieContainer $cookieContainer -Referer ([string]$resp.Url) -TimeoutMs $TimeoutMs -ExtraHosts $extraHosts -Deadline $requestDeadline
                                if ($fbFollow.Ok -and (Test-LoginFailureHtml -Html ([string]$fbFollow.Body))) {
                                    $rejected = $true
                                    $failureMessage = 'Portal rejected the credentials.'
                                }
                            }
                        }
                    }
                }
            }
        }
        if ($VerifyDelayMs -gt 0) {
            $sleepMs = $VerifyDelayMs
            $remainingForSleep = [int][Math]::Floor(($overallDeadline - [DateTime]::UtcNow).TotalMilliseconds)
            if ($remainingForSleep -lt $sleepMs) { $sleepMs = [Math]::Max(0, $remainingForSleep) }
            if ($sleepMs -gt 0) { Start-Sleep -Milliseconds $sleepMs }
        }
        $probeTimeoutMs = $TimeoutMs
        $remainingForProbe = [int][Math]::Floor(($overallDeadline - [DateTime]::UtcNow).TotalMilliseconds)
        if ($remainingForProbe -lt $probeTimeoutMs) { $probeTimeoutMs = [Math]::Max(500, $remainingForProbe) }
        $probe = Get-ConnectivityStatus -ProbeUrl $ProbeUrl -ProbeIpUrl $ProbeIpUrl -TimeoutMs $probeTimeoutMs -Retries 0
        $success = ($probe.Status -eq 'Online')
        $message = ''
        if ($success) {
            $message = 'Signed in.'
        } elseif ($rejected) {
            $message = 'Portal rejected the credentials.'
        } elseif ($submitted) {
            $message = 'Submitted, but still offline.'
        } elseif ($noForm -or [string]::IsNullOrWhiteSpace($failureMessage)) {
            $message = 'No login form found on ' + $startHost + '.'
        } else {
            $message = $failureMessage
        }
        if ([string]::IsNullOrWhiteSpace($pageUrl)) { $pageUrl = $startResolved }
        $result.Success = [bool]$success
        $result.Message = $message
        $result.PageUrl = [string]$pageUrl
        $result.Submitted = [bool]$submitted
        return [pscustomobject]$result
    } catch {
        $result.Message = 'Login failed: ' + (Get-NitcErrorText $_.Exception)
        return [pscustomobject]$result
    } finally {
        $script:NitcTlsExtraHosts = @()
    }
}

<#
.SYNOPSIS
Probes candidate URLs for a captive portal page.
#>
function Find-NitcPortal {
    [CmdletBinding()]
    param(
        [string[]]$CandidateUrls = @(),
        [string[]]$AllowedHosts = @(),
        [int]$TimeoutMs = 4000,
        [int]$MaxTotalSeconds = 30
    )
    $extraHosts = @()
    if ($AllowedHosts -ne $null) {
        foreach ($entry in $AllowedHosts) {
            if (-not [string]::IsNullOrWhiteSpace($entry)) {
                $extraHosts += ([string]$entry).Trim()
            }
        }
    }
    $script:NitcTlsExtraHosts = $extraHosts
    Initialize-NitcHttpTls
    try {
        if ($CandidateUrls -eq $null) { return $null }
        if ($MaxTotalSeconds -lt 5) { $MaxTotalSeconds = 5 }
        $findDeadline = [DateTime]::UtcNow.AddSeconds($MaxTotalSeconds)
        $requestDeadline = $findDeadline
        foreach ($candidate in $CandidateUrls) {
            if ([DateTime]::UtcNow -ge $findDeadline) { break }
            if ([string]::IsNullOrWhiteSpace($candidate)) { continue }
            $candUrl = ([string]$candidate).Trim()
            $candUri = $null
            if (-not [System.Uri]::TryCreate($candUrl, [System.UriKind]::Absolute, [ref]$candUri) -or ($candUri.Scheme -ne 'http' -and $candUri.Scheme -ne 'https')) { continue }
            if (-not (Test-AllowedPortalHost -HostName $candUri.Host -ExtraHosts $extraHosts)) { continue }
            try {
                $cookieContainer = New-Object System.Net.CookieContainer
                $resp = Invoke-NitcPortalRequest -Uri $candUri.AbsoluteUri -Method 'GET' -CookieContainer $cookieContainer -TimeoutMs $TimeoutMs -ExtraHosts $extraHosts -Deadline $requestDeadline
                if ($resp -eq $null -or -not $resp.Ok) { continue }
                $finalUrl = [string]$resp.Url
                $body = [string]$resp.Body
                $isPortal = Test-NitcSophosPage -Url $finalUrl -Body $body
                if (-not $isPortal) {
                    if (-not [string]::IsNullOrWhiteSpace((Get-HtmlRedirect -Html $body -BaseUri $finalUrl))) {
                        $isPortal = $true
                    }
                }
                if (-not $isPortal) {
                    $forms = @(Get-HtmlForms -Html $body -BaseUri $finalUrl)
                    foreach ($f in $forms) {
                        if ($f -ne $null -and $f.HasPassword) { $isPortal = $true; break }
                    }
                }
                if ($isPortal) {
                    return [pscustomobject]@{
                        Url = $finalUrl
                        Body = $body
                    }
                }
            } catch {
            }
        }
    } finally {
        $script:NitcTlsExtraHosts = @()
    }
    return $null
}

<#
.SYNOPSIS
Returns the first physical Wi-Fi adapter, or $null.
#>
function Get-WifiAdapter {
    [CmdletBinding()]
    param()
    $adapters = $null
    try {
        $adapters = @(Get-NetAdapter -Physical -ErrorAction Stop)
    } catch {
        try {
            $adapters = @(Get-NetAdapter -ErrorAction Stop)
        } catch {
            return $null
        }
    }
    if ($adapters -eq $null -or $adapters.Count -eq 0) { return $null }
    foreach ($adapter in $adapters) {
        if ($adapter -eq $null) { continue }
        if ($adapter.PSObject.Properties['Virtual'] -and $adapter.Virtual -eq $true) { continue }
        if ($adapter.PSObject.Properties['HardwareInterface'] -and $adapter.HardwareInterface -eq $false) { continue }
        $desc = ''
        if ($adapter.PSObject.Properties['InterfaceDescription']) { $desc = [string]$adapter.InterfaceDescription }
        $media = ''
        if ($adapter.PSObject.Properties['MediaType']) { $media = [string]$adapter.MediaType }
        $pmedia = ''
        if ($adapter.PSObject.Properties['PhysicalMediaType']) { $pmedia = [string]$adapter.PhysicalMediaType }
        $isWifi = ($media -eq 'Native 802.11') -or ($pmedia -eq 'Native 802.11') -or ($desc -match '(?i)Wi-?Fi|Wireless|WLAN')
        if ($isWifi) {
            return [pscustomobject]@{
                Name = [string]$adapter.Name
                InterfaceDescription = $desc
                Status = [string]$adapter.Status
                MediaType = $media
                PhysicalMediaType = $pmedia
            }
        }
    }
    return $null
}

<#
.SYNOPSIS
Returns the current Wi-Fi connection profile for an interface, or $null.
#>
function Get-WifiConnection {
    [CmdletBinding()]
    param([string]$InterfaceAlias)
    if ([string]::IsNullOrWhiteSpace($InterfaceAlias)) { return $null }
    try {
        $profiles = @(Get-NetConnectionProfile -InterfaceAlias $InterfaceAlias -ErrorAction Stop)
        if ($profiles.Count -eq 0) { return $null }
        $profile = $profiles[0]
        $alias = $InterfaceAlias
        if ($profile.PSObject.Properties['InterfaceAlias'] -and -not [string]::IsNullOrWhiteSpace([string]$profile.InterfaceAlias)) {
            $alias = [string]$profile.InterfaceAlias
        }
        $ipv4 = ''
        if ($profile.PSObject.Properties['IPv4Connectivity']) { $ipv4 = [string]$profile.IPv4Connectivity }
        return [pscustomobject]@{
            Ssid = [string]$profile.Name
            InterfaceAlias = $alias
            IPv4Connectivity = $ipv4
        }
    } catch {
        return $null
    }
}

<#
.SYNOPSIS
Lists visible Wi-Fi SSIDs using netsh.
#>
function Get-VisibleSsids {
    [CmdletBinding()]
    param([string]$InterfaceAlias)
    $ssids = New-Object System.Collections.ArrayList
    try {
        $netsh = Join-Path $env:SystemRoot 'System32\netsh.exe'
        if (-not (Test-Path -LiteralPath $netsh)) { $netsh = 'netsh.exe' }
        $argLine = 'wlan show networks mode=bssid'
        if (-not [string]::IsNullOrWhiteSpace($InterfaceAlias)) {
            $argLine = $argLine + ' interface="' + (ConvertTo-NitcCmdArg $InterfaceAlias) + '"'
        }
        # Launch netsh directly instead of using a native pipeline: under a
        # caller's $ErrorActionPreference = 'Stop', any warning netsh writes to
        # stderr would otherwise become a terminating error and discard stdout.
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $netsh
        $psi.Arguments = $argLine
        $psi.UseShellExecute = $false
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.CreateNoWindow = $true
        $proc = New-Object System.Diagnostics.Process
        $proc.StartInfo = $psi
        [void]$proc.Start()
        $stdout = $proc.StandardOutput.ReadToEnd()
        $stderr = $proc.StandardError.ReadToEnd()
        if (-not $proc.WaitForExit(15000)) {
            try { $proc.Kill() } catch { }
            $proc.Dispose()
            return @()
        }
        $exitCode = $proc.ExitCode
        $proc.Dispose()
        if ($exitCode -ne 0) { return @() }
        $lines = New-Object System.Collections.ArrayList
        foreach ($part in ($stdout -split '\r?\n')) {
            [void]$lines.Add($part)
        }
        $rx = [regex]'^\s*SSID\s+\d+\s*:\s*(.*)$'
        foreach ($line in $lines) {
            $m = $rx.Match([string]$line)
            if ($m.Success) {
                $ssid = $m.Groups[1].Value.Trim()
                if ($ssid -ne '') { [void]$ssids.Add($ssid) }
            }
        }
    } catch {
        return @()
    }
    return $ssids.ToArray()
}

<#
.SYNOPSIS
Connects to a Wi-Fi network using netsh and waits for the connection.
#>
function Connect-NitcWifi {
    [CmdletBinding()]
    param(
        [string]$Ssid,
        [string]$ProfileName = '',
        [string]$InterfaceAlias,
        [int]$TimeoutSec = 15
    )
    if ([string]::IsNullOrWhiteSpace($ProfileName)) { $ProfileName = $Ssid }
    $result = [ordered]@{
        Connected = $false
        Ssid = [string]$Ssid
        Message = ''
    }
    try {
        $netsh = Join-Path $env:SystemRoot 'System32\netsh.exe'
        if (-not (Test-Path -LiteralPath $netsh)) { $netsh = 'netsh.exe' }
        $argLine = 'wlan connect name="' + (ConvertTo-NitcCmdArg $ProfileName) + '" ssid="' + (ConvertTo-NitcCmdArg $Ssid) + '" interface="' + (ConvertTo-NitcCmdArg $InterfaceAlias) + '"'
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $netsh
        $psi.Arguments = $argLine
        $psi.UseShellExecute = $false
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.CreateNoWindow = $true
        $proc = New-Object System.Diagnostics.Process
        $proc.StartInfo = $psi
        [void]$proc.Start()
        $stdout = $proc.StandardOutput.ReadToEnd()
        $stderr = $proc.StandardError.ReadToEnd()
        $proc.WaitForExit()
        $exitCode = $proc.ExitCode
        $proc.Dispose()
    } catch {
        $result.Message = Get-NitcErrorText $_.Exception
        return [pscustomobject]$result
    }
    if ($exitCode -ne 0) {
        $msg = [regex]::Replace(([string]$stdout + ' ' + [string]$stderr), '\s+', ' ').Trim()
        if ([string]::IsNullOrWhiteSpace($msg)) { $msg = ('netsh failed with exit code ' + [string]$exitCode + '.') }
        $result.Message = $msg
        return [pscustomobject]$result
    }
    $deadline = [DateTime]::UtcNow.AddSeconds([Math]::Max(0, $TimeoutSec))
    while ($true) {
        $conn = Get-WifiConnection -InterfaceAlias $InterfaceAlias
        if ($conn -ne $null -and [string]$conn.Ssid -eq [string]$Ssid) {
            $result.Connected = $true
            $result.Ssid = [string]$conn.Ssid
            $result.Message = 'Connected.'
            return [pscustomobject]$result
        }
        if ([DateTime]::UtcNow -ge $deadline) { break }
        Start-Sleep -Milliseconds 250
    }
    $result.Message = 'Timed out waiting to connect to ' + [string]$Ssid + '.'
    return [pscustomobject]$result
}

<#
.SYNOPSIS
Builds an open WLANProfile XML string for the given SSID.
#>
function New-NitcWifiProfileXml {
    [CmdletBinding()]
    param(
        [string]$Ssid,
        [string]$ProfileName = ''
    )
    if ([string]::IsNullOrWhiteSpace($ProfileName)) { $ProfileName = $Ssid }
    $escaped = [System.Security.SecurityElement]::Escape([string]$Ssid)
    $escapedProfile = [System.Security.SecurityElement]::Escape([string]$ProfileName)
    $xml = @"
<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
  <name>$escapedProfile</name>
  <SSIDConfig>
    <SSID>
      <name>$escaped</name>
    </SSID>
    <nonBroadcast>false</nonBroadcast>
  </SSIDConfig>
  <connectionType>ESS</connectionType>
  <connectionMode>auto</connectionMode>
  <MSM>
    <security>
      <authEncryption>
        <authentication>open</authentication>
        <encryption>none</encryption>
        <useOneX>false</useOneX>
      </authEncryption>
    </security>
  </MSM>
</WLANProfile>
"@
    return $xml
}

<#
.SYNOPSIS
Builds a Task Scheduler 1.4 XML definition for the auto-login task.
#>
function New-NitcWifiTaskXml {
    [CmdletBinding()]
    param(
        [string]$InstallDir,
        [ValidateSet('Highest', 'Limited')]
        [string]$RunLevel,
        [int]$PollMinutes,
        [string]$UserId = $null,
        [string]$Ssid = 'MBH2_WiFi'
    )
    if ([string]::IsNullOrWhiteSpace($UserId)) {
        try {
            $UserId = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        } catch {
            $UserId = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
        }
    }
    $runLevelXml = 'LeastPrivilege'
    if ($RunLevel -eq 'Highest') { $runLevelXml = 'HighestAvailable' }
    $userIdXml = ConvertTo-NitcXmlText ([string]$UserId)
    $installDirText = [string]$InstallDir
    $installDirXml = ConvertTo-NitcXmlText $installDirText
    $vbsPath = $installDirText.TrimEnd('\') + '\run-hidden.vbs'
    $argsText = '"' + $vbsPath + '"'
    $argsXml = ConvertTo-NitcXmlText $argsText
    $startBoundary = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [System.Globalization.CultureInfo]::InvariantCulture)
    $interval = 'PT' + [string]$PollMinutes + 'M'
    $subscription = '<QueryList><Query Id="0" Path="Microsoft-Windows-NetworkProfile/Operational"><Select Path="Microsoft-Windows-NetworkProfile/Operational">*[System[EventID=10000]]</Select></Query></QueryList>'
    $subscriptionXml = ConvertTo-NitcXmlText $subscription
    $descriptionText = 'NITC WiFi auto login for ' + [string]$Ssid + ' captive portal.'
    $descriptionXml = ConvertTo-NitcXmlText $descriptionText
    $wscriptExe = 'wscript.exe'
    if (-not [string]::IsNullOrWhiteSpace($env:SystemRoot)) {
        $wscriptExe = Join-Path $env:SystemRoot 'System32\wscript.exe'
    }
    $wscriptXml = ConvertTo-NitcXmlText $wscriptExe
    $xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>$descriptionXml</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <Delay>PT10S</Delay>
      <UserId>$userIdXml</UserId>
    </LogonTrigger>
    <EventTrigger>
      <Enabled>true</Enabled>
      <Subscription>$subscriptionXml</Subscription>
      <Delay>PT5S</Delay>
    </EventTrigger>
    <TimeTrigger>
      <Repetition>
        <Interval>$interval</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>$startBoundary</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>$userIdXml</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>$runLevelXml</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT3M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>$wscriptXml</Command>
      <Arguments>$argsXml</Arguments>
      <WorkingDirectory>$installDirXml</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@
    return $xml
}

function Initialize-NitcProtectedData {
    try {
        Add-Type -AssemblyName System.Security -ErrorAction Stop
    } catch {
        try {
            Add-Type -AssemblyName System.Security.Cryptography.ProtectedData -ErrorAction Stop
        } catch {
        }
    }
}

<#
.SYNOPSIS
Saves credentials encrypted with DPAPI for the current user.
#>
function Save-NitcWifiCredentials {
    [CmdletBinding()]
    param(
        [string]$Path,
        [string]$Username,
        [string]$Password
    )
    if ([string]::IsNullOrWhiteSpace($Path)) { throw 'Credential path is required.' }
    if ($Username -eq $null) { $Username = '' }
    if ($Password -eq $null) { $Password = '' }
    Initialize-NitcProtectedData
    $parent = Split-Path -Parent $Path
    if (-not [string]::IsNullOrWhiteSpace($parent) -and -not [System.IO.Directory]::Exists($parent)) {
        [void][System.IO.Directory]::CreateDirectory($parent)
    }
    $payload = [ordered]@{
        Username = [string]$Username
        Password = [string]$Password
    }
    $json = $payload | ConvertTo-Json -Compress
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    $plainBytes = $utf8.GetBytes([string]$json)
    $encrypted = [System.Security.Cryptography.ProtectedData]::Protect($plainBytes, $null, [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
    $base64 = [Convert]::ToBase64String($encrypted)
    [System.IO.File]::WriteAllText($Path, $base64, [System.Text.Encoding]::ASCII)
}

<#
.SYNOPSIS
Reads and decrypts credentials saved for the current user.
#>
function Read-NitcWifiCredentials {
    [CmdletBinding()]
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { throw 'Credential path is required.' }
    if (-not [System.IO.File]::Exists($Path)) {
        throw ('Credentials file not found: ' + $Path)
    }
    Initialize-NitcProtectedData
    $base64 = $null
    try {
        $base64 = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::ASCII).Trim()
    } catch {
        throw ('Could not read credentials file: ' + $Path + ' - ' + (Get-NitcErrorText $_.Exception))
    }
    if ([string]::IsNullOrWhiteSpace($base64)) {
        throw ('Credentials file is corrupt (empty): ' + $Path)
    }
    $encrypted = $null
    try {
        $encrypted = [Convert]::FromBase64String($base64)
    } catch {
        throw ('Credentials file is corrupt (invalid encoding): ' + $Path)
    }
    $plainBytes = $null
    try {
        $plainBytes = [System.Security.Cryptography.ProtectedData]::Unprotect($encrypted, $null, [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
    } catch {
        throw ('Credentials file could not be decrypted (corrupt or belongs to another user): ' + $Path)
    }
    $json = $null
    try {
        $json = [System.Text.Encoding]::UTF8.GetString($plainBytes)
        $obj = $json | ConvertFrom-Json
    } catch {
        throw ('Credentials file is corrupt (invalid payload): ' + $Path)
    }
    if ($obj -eq $null -or -not $obj.PSObject.Properties['Username'] -or -not $obj.PSObject.Properties['Password']) {
        throw ('Credentials file is corrupt (missing fields): ' + $Path)
    }
    return [pscustomobject]@{
        Username = [string]$obj.Username
        Password = [string]$obj.Password
    }
}

<#
.SYNOPSIS
Appends a single-line entry to the NITC WiFi log, rolling over by size.
#>
function Write-NitcWifiLog {
    [CmdletBinding()]
    param(
        [string]$Message,
        [ValidateSet('INFO', 'WARN', 'ERROR')]
        [string]$Level = 'INFO',
        [string]$LogPath = $null,
        [int]$MaxBytes = 524288
    )
    try {
        if ([string]::IsNullOrWhiteSpace($LogPath)) {
            $LogPath = (Get-NitcWifiPaths).LogPath
        }
        $dir = Split-Path -Parent $LogPath
        if (-not [string]::IsNullOrWhiteSpace($dir) -and -not [System.IO.Directory]::Exists($dir)) {
            [void][System.IO.Directory]::CreateDirectory($dir)
        }
        if ([System.IO.File]::Exists($LogPath)) {
            try {
                $info = New-Object System.IO.FileInfo($LogPath)
                if ($info.Length -gt $MaxBytes) {
                    $oldPath = $LogPath + '.old'
                    if ([System.IO.File]::Exists($oldPath)) {
                        [System.IO.File]::Delete($oldPath)
                    }
                    [System.IO.File]::Move($LogPath, $oldPath)
                }
            } catch {
            }
        }
        $text = ''
        if ($Message -ne $null) { $text = [string]$Message }
        $text = [regex]::Replace($text, '[\r\n]+', ' ')
        $levelText = ([string]$Level).ToUpperInvariant()
        $timestamp = [DateTime]::Now.ToString('yyyy-MM-dd HH:mm:ss', [System.Globalization.CultureInfo]::InvariantCulture)
        $line = $timestamp + ' [' + $levelText + '] ' + $text + "`r`n"
        $utf8 = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::AppendAllText($LogPath, $line, $utf8)
    } catch {
    }
}

Export-ModuleMember -Function @(
    'Get-NitcWifiPaths',
    'Test-IsElevated',
    'Test-AllowedPortalHost',
    'Get-HtmlForms',
    'Get-HtmlRedirect',
    'Get-HtmlFormBody',
    'Test-LoginFailureHtml',
    'Get-ConnectivityStatus',
    'Invoke-PortalLogin',
    'Find-NitcPortal',
    'Get-WifiAdapter',
    'Get-WifiConnection',
    'Get-VisibleSsids',
    'Connect-NitcWifi',
    'New-NitcWifiProfileXml',
    'New-NitcWifiTaskXml',
    'Save-NitcWifiCredentials',
    'Read-NitcWifiCredentials',
    'Write-NitcWifiLog'
)
