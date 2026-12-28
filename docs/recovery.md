# Recovering a production batch after one ESP disconnects

Keep the gateway running. Reconnect A on its original serial port or reconnect B to the laptop hotspot. The operator shows a recovery hold in FAULT. The queue stays locked until both stations send fresh heartbeats and acknowledge their restored settings. A previously running batch then continues automatically. A previously paused batch still needs Resume. Cancel batch requests Stop and abandons the checkpoint.

The production system requires both boards. A single remaining board cannot start a new batch. During a hold B may finish an accepted inspection locally. The gateway refuses unsolicited results until it reconciles the original job.

## Production architecture

```mermaid
flowchart LR
  A[ESP32 A - production] <-->|USB serial 115200 / SLIP| G[Gateway - bounded FIFO and job state]
  G <-->|Custom TCP 5000| B[ESP32 B - inspection and NVS journal]
  G <-->|HTTP / WebSocket| O[Operator browser]
  G <-->|MQTT status and commands| M[Broker 1883]
  M <-->|Role-based access| C[Operator client]
  G --> E[Per-batch CSV and event logs]
```

## Recovery state transitions

```mermaid
stateDiagram-v2
  [*] --> IDLE
  IDLE --> RUNNING: Both ready and Start acknowledged
  RUNNING --> PAUSED: Pause
  PAUSED --> RUNNING: Resume
  RUNNING --> FAULT: Link loss or invalid job
  PAUSED --> FAULT: Link loss
  FAULT --> RUNNING: Recoverable and previously running
  FAULT --> PAUSED: Recoverable and previously paused
  FAULT --> IDLE: Stop acknowledged or station absent
  RUNNING --> IDLE: Target inspected or Stop
  PAUSED --> IDLE: Target inspected or Stop
```

## What the gateway preserves

1. A read failure, a broken TCP link, a stale heartbeat or loss of A's production state suspends new dispatches. A lost inspection deadline accompanied by a missing heartbeat forces B to establish a fresh connection. The gateway remembers the prior state, original batch session, counts, FIFO and active job. It tries to pause A if reachable. The serial reader retries the configured port every two seconds. B retries Wi-Fi after two seconds and reconnects to TCP.
2. Both links must supply fresh heartbeats. The active part followed by the FIFO must equal the consecutive range from inspected + 1 through produced. Otherwise the gateway latches a fault. An unrelated invalid result, queue overflow or rejected restore cannot restart the line.
3. B receives the original configuration ID, rule and session. A receives an extended Config with a fresh serial token, original target and cycle, confirmed production count and throttle flag. The serial token fences old frames. The logical batch session and production CSV stay the same. A starts at the next unconfirmed number. A full FIFO blocks production until space is available. If the target is already produced, only inspection continues.
4. The gateway resends the same job and part IDs for an unresolved inspection. It requires fresh receipt and acceptance before counting a result. B retains a live timer across a TCP disconnect. Across a reboot B reloads the last job from NVS. It commits pending work before acceptance and commits a verdict before transmission. A matching completed job returns the cached verdict. An unfinished simulated inspection restarts its timer on the same ID. This does not preserve elapsed milliseconds through power loss.
5. Stop clears the hold. The gateway keeps the batch checkpoint in memory. Closing or rebooting the gateway, wiping B's NVS, changing the serial port or replacing the board is outside the tested recovery guarantee. The NVS journal holds one job because only one inspection can be outstanding. The design adds two persistent writes per inspection. Long-term flash endurance has not been measured.

See the [production wire format](production_protocol.md). The 500 ms benchmark deadline is separate from production deadlines. A successful write, TCP acknowledgment or receipt alone cannot count a part.

## Evidence and limitations

The first recovery capture (local archive) and frame index (local archive) cover four batches. The final firmware enables TCP_NODELAY on the production connection. Two earlier standard regressions completed 12 parts with one retry each and tripped the zero-retry assertion. The unchanged regression (local archive) then passed. This does not isolate the cause of the earlier network delays. A subsequent diagnostic run, recovery-03, revealed a same-tick idle heartbeat and an unsynchronized test read. It is excluded from the final evidence.

The firmware tests use reset pulses, closure of A's serial handle and shutdown of B's TCP connection. They reproduce link and state loss without physically unplugging cables. They do not establish recovery after a gateway restart. A serial boot message can produce a rejected frame before the next valid boundary.


## Final verification on 21 December 2026

Production capture (local archive) · Frame and serial index (local archive) · Execution log (local archive) · Comparison and plots

The command-line dumpcap filter restricted capture to TCP port 5000 between 192.168.137.1 and 192.168.137.139. The driver reported 399 captured packets with zero drops. TShark compared the wire bytes against each saved CSV. The frame index lists all matching frame numbers, including retransmissions. Serial line numbers refer to the last chunk of the corresponding SLIP message.

The five final runs used 7 parts, 180 ms production, 900 ms inspection, N = 3, K = 1 and a FIFO of 3. The third job was interrupted after acceptance. Every restore configured A at offset 6, retained two completed verdicts and continued with the original job ID. Each batch completed with five PASS and two FAIL decisions. Each link below opens the original batch evidence directory with config.json, events.log, serial.log, jobs.jsonl and batch.csv.

| Test | Interrupted job | Evidence in recovery-04.pcapng |
|---|---:|---|
| Reset A (local archive) | 884943010 | Requests 19 and 30. B returned PASS at 26 and 34. Gateway ACK 35. |
| Reset B during inspection (local archive) | 884943017 | Original acceptance 90. Duplicate status 108, verdict 110 and ACK 111. |
| Disconnect B while paused (local archive) | 884943024 | Requests 163 and 180. Completion 184. The saved log shows PAUSED until command 203. |
| Reopen COM3 (local archive) | 884943031 | Requests 240 and 253. Result replay 256. ACK 258. |
| Reset B after a saved result (local archive) | 884943038 | Withheld frame 317 from the dispatcher. B marked the replay as duplicate in 338. PASS 340, ACK 341 and one CSV row. |

### Reproduce the checks

From phase2, run the following with Wireshark installed. The first three commands only read evidence or regenerate derived files. The report builder uses matplotlib 3.11.2. The protocol totals and per-condition tables are [protocols.csv](../results/plots/protocols.csv) and [conditions.csv](../results/plots/conditions.csv). Each plot has PNG and SVG versions.

```powershell
python -B tests/check_recovery_trace.py recovery-04
python -B docs/build_comparison.py
.local/bench/Scripts/python.exe -B tests/test_reliability.py
```

To record a new test, stop the web server, verify COM3 is A and COM4 is B, enable the hotspot on 192.168.137.1 and use an unused capture number. The hardware script pulses both reset lines in separate tests. It connects to port 5000 and uses a 95-second capture window. The board IP must remain stable for this capture filter.

```powershell
$iface = (Get-NetAdapter -IncludeHidden | Where-Object ifIndex -eq (Get-NetIPAddress -IPAddress 192.168.137.1).InterfaceIndex).InterfaceGuid
.local/bench/Scripts/python.exe -B -u tests/recovery_hardware.py recovery-05 "\Device\NPF_$iface" A B paused port committed
python -B tests/check_recovery_trace.py recovery-05
```
