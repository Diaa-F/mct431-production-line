# Phase 2 requirement traceability

> 22 December update. See the [secure inspection extension](secure_station.md) for current firmware, TLS, idle and recovery, relay, dashboard and OTA behavior. The baseline evidence below predates this extension.

Authority: `PROJECT_ROOT/02_Course_References/Project_Description/MCT431 Project Fall 26.pdf`.

See production verification and run IDs and [wire formats and deadline policy](production_protocol.md). Results distinguish offline checks from physical evidence. No benchmark claims are based on production runs.

See [ATR and benchmark runner](benchmark.md) and offline results. Offline verification does not satisfy physical measurement requirements.

See hardware verification, capture index and remaining campaigns.

## General requirements

| ID | Requirement | Current evidence | Remaining work |
|---|---|---|---|
| I | Two operator-selectable modes | Local production and benchmark modes with switching guards tested | Separate operator PC |
| II | Target, unique IDs and counts | Session + part ID, hardware batches and isolated CSVs | Station reset tested. Gateway restart remains outside recovery scope |
| III | Runtime validated N/K, B-only verdicts with matching IDs | Real rule ACKs and matching job events across three rules | [Matched requests and results](recovery.md) |
| IV | Bounded FIFO and documented full behavior | Physical 3/3 throttle, pause, resume and offline overflow | Regression passed (local archive) |
| V | Runtime timings in both rate orders | Physical 100/350, 450/100 and 100/6100 ms, offline 60000 ms deadline | Timing sweep and measured queue plots |
| VI | Four states and completion | Physical IDLE, RUNNING, PAUSED and injected FAULT with explicit reset | [Updated diagram and capture](recovery.md) |
| VII | Correlation, ACK, bounded retry and three events | Physical job receipt 0x14, acceptance and completion, serial ACK echoes type and session | Separate per-hop lifecycle evidence for every control command |
| VIII | At-most-once execution | Replayed part and active job tested, command ID guard, B high-water mark | Verify execution counts on B, eviction, restart and replay boundaries |
| IX | Safe stale and disconnect handling | Late final verdict physically rejected, paused disconnect unit test | [Recovery guide and packet evidence](recovery.md) |
| X | MQTT authentication and command validation | Integrated MQTT ACL, command checks, audit and negative tests passed | Separate-PC repeat |
| XI | Simple manufacturing simulation | Preserved software rule and counters | Maintain scope |

Page 5 serial ATR wording remains open. Production UART uses typed, CRC-protected frames. Page 4 ATR is implemented in Python and portable C and cross-checked offline. Physical runs verified all six transports. A echoes SLIP-encoded ATR in benchmark mode.

## Phase 2 requirements

| M2 ID | Requirement | Status | Planned evidence |
|---|---|---|---|
| M2-1 | Benchmark candidates, then choose Modbus TCP, MQTT QoS 1 or retained TCP for ESP32 B production link; keep IDs, ACK, completion, stale and duplicate protection | Custom TCP selected in the comparison | Benchmark results, decision matrix, chosen adapter, production regression |
| M2-2 | Add MQTT operator status/commands while keeping HTTP/WebSocket; authenticate and validate | Integrated MQTT command, status and rejection checks complete | MQTT topic spec, auth config, accepted/rejected command captures/logs |
| M2-3 | Benchmark USB serial, TCP, UDP, MQTT QoS 0/1 and Modbus TCP using ATR and full matrix | Offline codecs and runner tested. 108 physical normal runs verified (local archive), plus offline and pilot checks | Separate wired USB results, MQTT application RTT and QoS comparison, Modbus write/read accounting and fresh sequence validation. Save raw CSV, annotated captures and plots |
| M2-4 | Fault tests: omit, duplicate, corrupt-after-CRC, disconnect/reconnect and unauthorized MQTT command | 432 physical runs plus integrated MQTT rejection audit (local archive) | Use the audited counts, recovery table and MQTT rejection log in the report |
| M2-5 | Recommend protocol per production task and defend final production-link choice | Decision and measured plots | Defend tradeoffs during live demonstration |

## ATR and matrix acceptance

| Item | Required value |
|---|---|
| Header | `test_id:2`, `seq:4`, `payload_len:2`, big-endian |
| Payload sizes | 16, 64, 128 bytes |
| Payload generator | `payload[i] = (seq + i) mod 256` |
| Integrity | CRC-16/CCITT over header + payload |
| Messages | 500 per run |
| Requested rates | 10 and 50 messages/s; record achieved rate |
| Repetitions | 3 per condition |
| Variants | USB serial, TCP, UDP, MQTT QoS 0, MQTT QoS 1, Modbus TCP |
| RTT | Mean, median, p95 in ms, one monotonic clock |
| Variability | Standard deviation and jitter in ms |
| Goodput | Correct unique payload bytes/s; exclude overhead/retries/duplicates |
| Success | Valid response before stated deadline, percent |
| Errors | Missing, corrupted, duplicate, out-of-order/late counts |
| Recovery | Interruption to first correct post-reconnection response, seconds |

## Submission traceability

| Deliverable | Planned location |
|---|---|
| Source/config/harness | `phase2/` with safe example config |
| Reproducible setup/test instructions | `phase2/docs/` |
| Architecture/state diagrams | [Mermaid architecture and state diagrams](recovery.md) |
| Message specification | ATR, MQTT topics and Modbus register map in `phase2/docs/` |
| Raw CSV | Offline checks in `phase2/results/offline/`. Reserve `phase2/results/raw/` for physical benchmarks |
| Wireshark/serial evidence | `phase2/captures/` plus evidence index |
| Plots and interpretation | `phase2/results/plots/` and report |
| Protocol-choice justification | Protocol comparison and task selection |
| Contribution list | Specific tasks only; no percentages |
| Oral defense | Live four-device demonstration and individual explanation by every member |
