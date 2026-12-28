param(
    [string]$PortA = 'COM3',
    [string]$StationHost = '192.168.137.1',
    [string]$WebHost = '127.0.0.1'
)
$ErrorActionPreference = 'Stop'
$restoreTimeout = $false
Push-Location -LiteralPath $PSScriptRoot
try {
    if (-not (Test-Path .local/bench/Scripts/python.exe)) { throw 'Create the Python environment as described in README.md.' }
    $WebHost = $WebHost.Trim().TrimEnd('\')
    $listeners = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    $occupied = @($listeners | Where-Object { $_.Port -in 5000,8883 -and $_.Address.IPAddressToString -eq $StationHost })
    if ($occupied.Count) {
        $connections = Get-NetTCPConnection -State Listen -LocalPort 5000,8883,8000 -ErrorAction SilentlyContinue
        $control = $connections | Where-Object { $_.LocalAddress -eq $StationHost -and $_.LocalPort -eq 5000 } | Select-Object -First 1
        $web = $connections | Where-Object { $_.LocalPort -eq 8000 -and $control -and $_.OwningProcess -eq $control.OwningProcess } | Select-Object -First 1
        if ($web) {
            Write-Host "Gateway already running (PID $($web.OwningProcess)). Open https://$($web.LocalAddress):8000"
            Write-Warning 'This terminal did not start a new gateway. Logs appear in the original terminal. To load code updates, stop the original gateway with Ctrl+C when idle and run this command again.'
            if ($web.LocalAddress -ne $WebHost) {
                Write-Warning "Requested web address $WebHost differs. Wait for IDLE, export your CSV, then stop the previous gateway before changing addresses."
            }
            return
        }
        throw "A project port is busy on $StationHost. Check for a running test or OTA updater before launching."
    }
    $addresses=[Net.Dns]::GetHostAddresses([Net.Dns]::GetHostName()).IPAddressToString
    if ($StationHost -eq '192.168.137.1' -and ($addresses -match '^172[.]20[.]10[.]')) {
        if ($StationHost -notin $addresses) { throw 'Turn on the Windows mobile hotspot first.' }
        Write-Host 'Two networks detected. Confirm iPhone relay on the dashboard after B authenticates.'
        try {
            Add-Type -AssemblyName System.Runtime.WindowsRuntime
            $tether=[Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]
            if ($tether::IsNoConnectionsTimeoutEnabled()) {
                $null=$tether::DisableNoConnectionsTimeoutAsync()
                $restoreTimeout=$true
            }
        } catch {
            Write-Warning 'Keep the laptop hotspot on. You can disable its idle timeout in Mobile hotspot settings.'
        }
    }
    Write-Host "Starting gateway with live benchmark logs and Run History at https://${WebHost}:8000"
    & .local/bench/Scripts/python.exe -u -B -X utf8 operator/server.py --port-a $PortA --station-host $StationHost --host $WebHost
    if ($LASTEXITCODE -ne 0) { throw 'Gateway exited. See the first error above for the cause.' }
} finally {
    if ($restoreTimeout) { $null=$tether::EnableNoConnectionsTimeoutAsync() }
    Pop-Location
}
