# Test-PortalParsing.ps1 - HTML form, redirect and failure-text unit tests.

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
