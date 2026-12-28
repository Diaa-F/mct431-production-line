# Power and recovery demonstration

Run from phase2 with the Windows mobile hotspot and iPhone personal hotspot on.
A uses COM3. B uses Wi-Fi. COM4 is optional for logs. Keep the IDE serial monitor off COM3.

1. Run `powershell -ExecutionPolicy Bypass -File .\run-production.ps1 -WebHost 192.168.137.1`. If B displays Direct, reset only B when the production line is idle, with no benchmark or update. Verify the iPhone relay before claiming the two-network path.
2. In another terminal run `powershell -ExecutionPolicy Bypass -File .\run-demo.ps1`. Choose 8 for the connected idle check. Then choose 2 and 1 to verify that activity resumes. The timer flag describes how B booted. A false value after a physical reset is normal.
3. Option 9 reads saved logs. During real sleep B cannot send a heartbeat. Distinguish DEEPSLEEP_RESET and timer wake in the UART trace from the later authenticated heartbeat.
4. For a physical repeat, export the batch and stop the gateway at IDLE with no benchmark, update, fault or outstanding job. Leave both networks on. Watch COM4 at 115200 without resetting the board. Wait at least 90 seconds plus the connection retry interval for POWER offline. During the 15-second sleep run the listener below.

```powershell
.\.local\bench\Scripts\python.exe -B -u tests\power_hardware.py --require-wake
```

The listener exits after it sees active operation and two connected idle heartbeats. For the separate production recovery test use the following command with the regular gateway stopped.

```powershell
.\.local\bench\Scripts\python.exe -B -u tests\secure_hardware.py --port COM3 --host 192.168.137.1
```

This test holds on a simulated fault and closes B's inspection connection after five decisions. It expects 12 unique IDs, eight accepted and four rejected. Restart the production gateway afterward. Do not run a second instance against the same serial port.

The firmware may repeat the sleep and boot cycle while the server is unavailable. Automatic deep sleep is inhibited during work, a pending NVS job, a sensor fault, a benchmark, an OTA update or an unverified boot. A change in heartbeat frequency does not measure energy consumption. For an electrical measurement, use an instrument on the board supply and integrate voltage times current across equal intervals including startup and reconnection. Document USB bridge and LED loads.
