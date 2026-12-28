# Guided demonstrations with real hardware. The main gateway stays in its own terminal.
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $python = '.\.local\bench\Scripts\python.exe'
    $operator = '.\operator\mqtt_operator.py'
    if (-not (Test-Path -LiteralPath $python)) { throw 'Missing the project Python environment.' }
    Write-Host 'MCT431 guided demonstration. Use one gateway in Terminal 1.'
    Write-Host 'The menu waits between choices. It never pauses the line or disconnects a device.'
    while ($true) {
        Write-Host ''
        Write-Host '1  Read live station and broker status'
        Write-Host '2  Start a normal 12-part batch over MQTTS'
        Write-Host '3  Start a 30-part batch for manual A or B disconnection'
        Write-Host '4  Show benchmark and Run History instructions'
        Write-Host '5  Run the three local TLS checks'
        Write-Host '6  Show the sensor demonstration instructions'
        Write-Host '7  Open saved discussion evidence in File Explorer'
        Write-Host '8  Watch connected idle and Wi-Fi modem sleep for up to 45 seconds'
        Write-Host '9  Explain the offline timer-wake test and show the last recorded test'
        Write-Host 'Q  Leave this menu without stopping the gateway'
        $choice = Read-Host 'Select an option'
        if ($choice -eq 'q') { break }
        try {
            if ($choice -in '1','2','3') {
                $json = & $python -B -X utf8 $operator status
                if ($LASTEXITCODE -ne 0 -or -not $json) { throw 'No MQTT status. Check Terminal 1 and both hotspots.' }
                $s = ($json -join [Environment]::NewLine) | ConvertFrom-Json
                $s | Select-Object mode,state,ready,esp32_a_connected,esp32_b_connected,inspection_route,inspection_peer,inspection_tls,firmware_slot,inspection_power,inspection_radio,inspection_timer_wake,inspected_count,target_count,accepted_count,rejected_count,recovery_count,fault_reason | Format-List
                if ($s.inspection_route -ne 'iPhone relay') {
                    Write-Warning 'The current route does not demonstrate the iPhone relay.'
                }
                if ($choice -eq '1') { continue }
                if ($s.mode -ne 'production' -or $s.state -ne 'IDLE' -or -not $s.ready -or -not $s.inspection_tls) {
                    Write-Warning 'Select Production, finish the current run and wait for both stations and mutual TLS.'
                    continue
                }
                if ($choice -eq '2') {
                    Write-Host 'Starting 12 parts. Expect 8 passes and 4 failures. Export the batch CSV when finished.'
                    & $python -B -X utf8 $operator start --batch 12 350 900 3 1
                } else {
                    Write-Host 'Starting 30 parts. After 3 verdicts disconnect ONE board. Wait for recovery hold.'
                    Write-Host 'Reconnect the same board to the same port. Keep Terminal 1 running. Expect 20 passes and 10 failures.'
                    & $python -B -X utf8 $operator start --batch 30 550 1400 3 1
                }
                if ($LASTEXITCODE -ne 0) { throw 'Command unconfirmed. Check the dashboard before sending another command.' }
                Write-Host 'Watch the GUI and Terminal 2. Use 1 to check progress or final counts.'
            } elseif ($choice -eq '4') {
                Write-Host 'In the idle dashboard choose Benchmark > Modbus TCP > 16 B > 10 Hz > repetition 1 > Run 500 records.'
                Write-Host 'Watch the 50-record terminal messages. Inspect one reply and compare it with the 500 ms limit.'
                Write-Host 'Open Results > Run History > Outside campaign. Select the newest matching row > Compare run.'
                Write-Host 'Optional: repeat with MQTT QoS 1 at the same size and rate. Return to Production when idle.'
            } elseif ($choice -eq '5') {
                & $python -B -X utf8 .\tests\test_station_tls.py -v
                if ($LASTEXITCODE -ne 0) { throw 'TLS checks did not pass. Keep the output for diagnosis.' }
            } elseif ($choice -eq '6') {
                Write-Host 'This is a separate physical test. Export the batch first and wait for IDLE with no active benchmark.'
                Write-Host 'Stop the viewer and gateway with Ctrl+C in their own terminals. Run this in Terminal 1:'
                Write-Host '.\.local\bench\Scripts\python.exe -B -X utf8 tests\secure_hardware.py --port COM3 --host 192.168.137.1'
                Write-Host 'Wait for Sensor hold 2 and PASS sensor and link recovery. Restart the gateway and viewer afterward.'
            } elseif ($choice -eq '8') {
                $deadline = (Get-Date).AddSeconds(45)
                do {
                    $json = & $python -B -X utf8 $operator status
                    if ($LASTEXITCODE -ne 0 -or -not $json) { throw 'No broker status. Start the gateway first.' }
                    $s = ($json -join [Environment]::NewLine) | ConvertFrom-Json
                    if (!$s.inspection_tls -or $s.mode -ne 'production' -or $s.state -ne 'IDLE') {
                        throw 'Wait for an authenticated, idle production line.'
                    }
                    Write-Host "$(Get-Date -Format HH:mm:ss)  B $($s.inspection_power)  radio $($s.inspection_radio)  last boot by timer $($s.inspection_timer_wake)"
                    if ($s.inspection_power -eq 'Idle' -and $s.inspection_radio -eq 'MIN_MODEM') {
                        Write-Host 'Connected idle verified. Choose 2 to start work, then 1 to see the active radio.'
                        break
                    }
                    if ((Get-Date) -ge $deadline) { throw 'Connected idle was not observed. Check activity and firmware.' }
                    Start-Sleep -Seconds 2
                } while ($true)
            } elseif ($choice -eq '9') {
                Write-Host 'Saved hardware evidence follows. This choice does not interrupt the gateway.'
                Get-Content .\captures\hardware\power-sleep.log | Select-String 'POWER offline|POWER deep sleep|DEEPSLEEP_RESET'
                Get-Content .\captures\hardware\power-wake.log | Select-String 'timer wake|PASS' | Select-Object -Last 4
                Write-Host 'For a live repeat, export results and stop the gateway only at IDLE with no fault, update or benchmark.'
                Write-Host 'Keep both hotspots on. Watch COM4 at 115200 for POWER offline after at least 90 seconds.'
                Write-Host 'During the 15-second sleep, start the following separate listener. Do not reset B.'
                Write-Host '.\.local\bench\Scripts\python.exe -B -u tests\power_hardware.py --require-wake'
                Write-Host 'After PASS restart the production gateway. No electrical current was measured.'
            } elseif ($choice -eq '7') {
                Invoke-Item -LiteralPath (Resolve-Path -LiteralPath '.\captures\hardware').Path
                Write-Host 'Open discussion-recovery.log or discussion-wifi.pcapng. MQTT TLS frames 89 and 101.'
            }
        } catch {
            Write-Warning $_.Exception.Message
        }
    }
} finally {
    Pop-Location
}
