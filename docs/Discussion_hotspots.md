# Two-hotspot demonstration

## Connections

Join the Lenovo to the discussion iPhone Wi-Fi. Keep the iPhone's compatibility mode enabled for the 2.4 GHz ESP32. Leave Personal Hotspot enabled. On the laptop turn on Windows Mobile hotspot. The laptop needs both adapters active. The Windows hotspot's web address stays 192.168.137.1. ESP32 A uses COM3. ESP32 B needs power on COM4 and prefers the iPhone on boot.

The gateway runs on 192.168.137.1. A local relay also listens on the laptop's iPhone-side Wi-Fi address for ports 5000 and 8883. It forwards opaque TLS records for inspection and MQTT to the laptop hotspot address. B and the inspection service verify each other's certificates. B verifies the broker identity before using its MQTT station credential. No private keys are needed in the forwarding code.

The relay is limited to the two project ports and clients on 172.20.10.0/28. It never enables general IP forwarding or changes firewall rules. The two interfaces live on one computer. Windows may route the second connection internally. A separate physical gateway and an isolated pair with no authorized forwarding path were not tested.

## Start in Antigravity

Open phase2 and a PowerShell terminal. When the dashboard is already running, use it directly. Otherwise start one instance.

```powershell
powershell -ExecutionPolicy Bypass -File .\run-production.ps1
```

Use https://127.0.0.1:8000 on this laptop. Verify the trusted CA as in Console_access.md before signing in. If you want a separate operator on the Windows hotspot later, stop the local launcher at IDLE and restart with -WebHost 192.168.137.1. That browser uses https://192.168.137.1:8000. The extra laptop is still untested.

## Verify before Start

1. Confirm the iPhone Wi-Fi address with ipconfig and confirm the laptop hotspot is still 192.168.137.1.
2. Check for two green links, Mutual TLS and **iPhone relay** followed by a 172.20.10.x address. The measured addresses were 172.20.10.3 for B and 172.20.10.4 for the laptop. DHCP may change them. The relay sends a local UDP address hint on 43150 while waiting. B can also try the original .4 address. A certificate check is still required.
3. **Direct** means the board is using the original Windows hotspot fallback. That can run production but cannot prove the two-network item. B falls back after repeated association or connection failures. Start the gateway first, then tap EN on B while the line is idle to retry the iPhone. Check the 2.4 GHz band and ensure the phone allows local connections.
4. Demonstrate eight parts, 150 ms production and 550 ms inspection with N = 3, K = 1. Pause, select a part and resume. Verify that 2, 5 and 8 fail and the other five pass. Save the CSV.
5. At IDLE choose Benchmark, MQTT QoS 0 or Modbus TCP, 64 bytes and 10 messages per second. Each run schedules 500 records. MQTTS reaches the broker through the relay. For Modbus the gateway connects directly to the authenticated board's original address on the Wi-Fi side. The Modbus exchange uses test records and is not encrypted.

## Source and credentials

The two-network changes are in gateway/relay.py, gateway/tcp_link.py, gateway/update_b.py, the firmware for B and the dashboard route field. Use the private discussion_local.h only on the development PC. config/discussion.example.h is a template for fresh builds. Preserve the existing production and console certificates. Never include configured headers, passwords, flash images or keys in a submission.

The startup script requests a temporary no-client timeout change for a two-network run and restores it on normal exit if it changed it. Keep the laptop awake and verify Mobile hotspot remains on. When using a network other than the configured discussion hotspot, use the direct setup and check IP addresses again.
