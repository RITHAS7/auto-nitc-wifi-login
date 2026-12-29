# Test-Connectivity.ps1 - connectivity failure safety unit tests.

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
