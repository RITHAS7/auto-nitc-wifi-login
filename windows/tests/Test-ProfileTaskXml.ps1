# Test-ProfileTaskXml.ps1 - Wi-Fi profile and scheduled task XML unit tests.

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

    $customAlias = 'CampusProfile'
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
    $text = New-NitcWifiTaskXml -InstallDir $installDir -PollSeconds 300 -UserId $sid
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
    $taskCustom = [xml](New-NitcWifiTaskXml -InstallDir $installDir -PollSeconds 30 -UserId $sid -Ssid 'CampusNet')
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
        Assert-Equal 'LeastPrivilege' (Get-NodeText (Get-ChildNode $principal 'RunLevel')) 'principal RunLevel is LeastPrivilege'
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

    # Default UserId and limited runlevel with the 30-second default
    $text2 = New-NitcWifiTaskXml -InstallDir 'C:\NitcWifi' -PollSeconds 30
    $task2 = [xml]$text2
    Assert-Equal 'LeastPrivilege' (Get-NodeText (Get-FirstNode $task2 'RunLevel')) 'run level is LeastPrivilege'
    $timeNodes = @($task2.GetElementsByTagName('TimeTrigger'))
    Assert-Equal 2 $timeNodes.Count '30-second polling uses two staggered triggers'
    if ($timeNodes.Count -eq 2) {
        $firstRep = Get-ChildNode $timeNodes[0] 'Repetition'
        $secondRep = Get-ChildNode $timeNodes[1] 'Repetition'
        Assert-Equal 'PT1M' (Get-NodeText (Get-ChildNode $firstRep 'Interval')) 'first trigger repeats every minute'
        Assert-Equal 'PT1M' (Get-NodeText (Get-ChildNode $secondRep 'Interval')) 'second trigger repeats every minute'
        $firstStart = [datetime]::Parse((Get-NodeText (Get-ChildNode $timeNodes[0] 'StartBoundary')), [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::RoundtripKind)
        $secondStart = [datetime]::Parse((Get-NodeText (Get-ChildNode $timeNodes[1] 'StartBoundary')), [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::RoundtripKind)
        Assert-Equal 30 ([Math]::Abs(($secondStart.ToUniversalTime() - $firstStart.ToUniversalTime()).TotalSeconds)) 'triggers are staggered by 30 seconds'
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
