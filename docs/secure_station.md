> **Discussion setup** — [Two-hotspot demonstration](Discussion_hotspots.md). B joins the iPhone, the Lenovo runs both network interfaces and the gateway stays on 192.168.137.1. Check the route before Start.

> **December 23 security update** — Read [console setup](Console_access.md) before starting. HTTPS and WSS use 8000. The live broker uses MQTTS on 8883. Historical packet examples keep their original ports.

# Inspection station extensions

The five items from Notes_261222_082208.pdf extend the course implementation. The measured protocol matrix predates these changes. Do not use its TCP timings as TLS timings.

## Run the system

Turn on the laptop's 2.4 GHz hotspot. Keep COM3 free for A. B needs power and its provisioned Wi-Fi network. Both boards are already programmed. From the phase2 folder in PowerShell run

```powershell
powershell -ExecutionPolicy Bypass -File .\run-production.ps1
```

Open https://127.0.0.1:8000 and wait for both heartbeats. The dashboard labels the inspection link Mutual TLS after authentication. It shows the most recently reported slot and power state. The heartbeat can take three seconds to reflect a change. Enter N, K and the target to preview the expected totals for parts numbered from 1. The progress bar shows accepted and rejected portions of the full target. Freeze log affects only the log display. Use Pause to pause the batch. Export the CSV after the last verdict. Keep the gateway process open while recovering a batch.

## Idle and sensor handling

ESP32 B uses software idle to retain Wi-Fi, TLS and the inspection journal. After 30 seconds without work and no active job or update, the inspection task checks every 100 ms and the heartbeat interval increases from 1.5 to 3 seconds. The gateway timeout is six seconds. A dropped link holds inspection. Repeated failed TLS connects wait 1, 2, 4 and then 8 seconds. Wi-Fi backoff caps at 16 seconds. The heartbeat resumes after authentication. This is not deep sleep. No current or energy saving was measured.

Inspection is simulated. GPIO27 on B is an active-low fault input with an internal pull-up for a compatible dry contact. The lab test used a timed software injection through the authenticated channel. A low input or the simulation blocks inspection. Clearing it restarts the inspection delay for a pending job. The gateway retains the queue and part IDs, pauses A and requires fresh heartbeats before restoring the batch. A paused batch remains paused. The checkpoint in the gateway is in RAM. A gateway process restart loses it. No external sensor was tested.

To reproduce with the production server stopped, run the following. The test waits for idle, starts 12 parts, injects a four-second sensor fault after two results and closes the B connection after five. It checks all part IDs and final counts.

```powershell
.\.local\bench\Scripts\python.exe -B tests\secure_hardware.py
```

## Encryption and credentials

The gateway uses Python ssl. B uses ESP-TLS with mbedTLS and checks gateway.mct431 against the local CA. The gateway requires a valid client certificate issued by that CA. The two leaf certificates have separate keys and usages. The CA private key was discarded. The board lacks a trusted wall clock and its current mbedTLS build does not validate certificate dates. The gateway checks the client certificate dates. The pair was issued for 730 days. Replace the pair together before expiry. Keep the board, flash images and private keys private. The build embeds Wi-Fi and TLS credentials. Secure boot and flash encryption were not provisioned.

The B production channel encrypts rule settings, jobs, verdicts, heartbeats and updates. The dashboard now uses HTTPS/WSS with operator login. Operator and hardware benchmark MQTT use TLS on 8883. B starts its MQTTS client only during MQTT benchmarks. USB serial and the TCP, UDP and Modbus echo endpoints keep their original formats. Readiness now carries the selected two-byte test ID so a retained reply from the previous test cannot start a different run. Do not send sensitive data through benchmark mode.

## Firmware maintenance

The one-time USB migration preserved NVS at 0x9000. The inspection board has 4 MiB flash, two 0x1e0000 app slots and OTA metadata at 0x3d0000. Do not flash the old single-slot build. On a fresh installation only, provision the local Wi-Fi and MQTT files as described in README and generate the paired certificates once with the ESP-IDF Python environment using python config/init_tls.py. The script refuses to replace existing files. Keep config/*.local.pem and the matching firmware/esp32_b_inspection/main/*.local.pem files out of submissions. The original pre-migration backup is private in .local/B-before-ota.bin.

In the ESP-IDF 6.1 shell build from phase2 with

```powershell
idf.py -C firmware/esp32_b_inspection -B "$PWD/.local/buildConsole" build
```

Finish the batch and stop the gateway before updating. Keep B powered and connected to the hotspot. Run from phase2 in PowerShell

```powershell
.\.local\bench\Scripts\python.exe -B gateway\update_b.py .local\buildConsole\esp32_b_inspection.bin
```

The updater listens in place of the gateway. It validates the image header and project name, transfers 1024-byte chunks with acknowledgements over mutual TLS and checks the new slot and heartbeat. The board writes only the inactive slot, aborts an interrupted transfer and runs ESP-IDF image validation before selecting it. A pending image confirms after authentication. The currently deployed build requests rollback if it remains unconfirmed without a link for 90 seconds. The rollback path was not deliberately triggered. Only use a trusted local build. Transport authentication does not independently sign firmware or prevent downgrades.

## Evidence

See captures/hardware/secure-test.log, secure-final.log, ota-tls.log, ota-ready.log, secure-compatibility.log and secure-mqtt.log. The application records in secure-ui.pcapng belong to the eight-part demonstration. In Wireshark choose Decode As TLS for TCP port 5000 if another dissector appears. Filter with tls && frame.number <= 30. Frame 7 requests a certificate, frame 11 carries the client certificate and frame 26 shows encrypted application data. The capture discloses network metadata. The earlier cleartext captures document the original framing.
