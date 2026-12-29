# Test-Helpers.ps1 - shared assertions and helpers for Windows unit tests.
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
