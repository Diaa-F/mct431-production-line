# Production protocol changes

> 22 December update. See the [secure inspection extension](secure_station.md) for current firmware, TLS, idle and recovery, relay, dashboard and OTA behavior. The baseline evidence below predates this extension.

All multibyte fields are big-endian. This is production traffic. The six-page official brief defines a separate fixed benchmark ATR on page 4 and mentions ATR in the page 5 serial requirement. The current production messages use typed SLIP frames. Do not claim exact ATR compliance for these frames. Keep the page 4 benchmark record identical across transports when implementing benchmarking.

## Identity and control

Each batch gets a nonzero random 32-bit session and its own UUID evidence folder. The part key is (session, part_id). Part numbers restart at one for the examiner's rule. The gateway reserves 16-bit operator command IDs for its process lifetime. Config and Start use the same parent ID with distinct message types. Repeated operator IDs are rejected. No durable replay protection across arbitrary power loss is claimed.

## A over USB UART at 115200 8N1

SLIP wraps type(1), sequence(2), length(2), payload and CRC-16/CCITT-FALSE(2) over the preceding fields. The leading END discards boot text. The test vector 123456789 gives 0x29B1.

| Hex type | Payload in wire order |
|---|---|
| 10 Config | session(4), target(4), cycle_ms(2) |
| 10 Restore | fresh serial token(4), target(4), cycle_ms(2), confirmed count(4), queue full(1) |
| 11 Start, 12 Pause, 13 Resume, 14 Stop | session(4) |
| 02 ACK | status(1), original type(1), session(4), with command ID echoed in sequence |
| 20 Produced | part_id(4), station_ms(4), session(4) |
| 21 Part ACK | part_id(4), full(1), session(4) |
| 70 Heartbeat | state(1), acknowledged parts(4) |
| 7F Hello | empty |

Status 0 means executed, 1 duplicate, 2 rejected. A keeps one unacknowledged part and retries up to three times at 500 ms. The gateway acknowledges duplicate parts without enqueueing them twice. The filling part is retained. Full throttles production. An ACK with ID zero and space available releases throttling. The gateway refreshes it on heartbeats while space remains. Overflow enters FAULT.

## B over TCP port 5000

A two-byte length counts the type byte and payload. The gateway sends 01 Rule with command_id(4), N(2), K(2), Tinsp_ms(2), session(4). Reply 02 echoes command_id(4), status(1), session(4). Only B computes live verdicts. FAIL occurs when (part_id + K) mod N equals zero. Test scripts independently check recorded output.

| Hex type | Payload | Meaning |
|---|---|---|
| 10 | job_id(4), part_id(4), session(4) | Request |
| 14 | same as request | B confirms receipt |
| 11 | job_id(4), part_id(4), status(1) | Application acceptance or rejection |
| 12 | job_id(4), part_id(4), verdict(1) | Completion, 0 FAIL or 1 PASS |
| 13 | job_id(4) | Result acknowledgement |
| 70 | uptime_s(4), inspected(4) | Heartbeat |

Job IDs increase from a randomized gateway starting point. B uses one inspection worker, a high-water mark and 16 cached results. A repeated active job is acknowledged without restarting the timer. Older uncached jobs are refused. The gateway checks session on receipt and both active IDs on acceptance and result. The latter two frames do not carry the full session. Ordered TCP and reconfiguration are assumptions.

The gateway uses monotonic time for deadlines. Receipt and acceptance each allow one second. Pre-acceptance retries reuse IDs, up to three retries in total. Completion expires at acceptance plus Tinsp plus two seconds. Missing heartbeats for six seconds, identifier conflict, unacknowledged commands or timeout cause FAULT. A late verdict cannot clear FAULT. Only a connection-related hold may recover automatically after both heartbeats and checkpoint reconciliation. See [recovery](recovery.md) for the serial token change and B journal. An explicit Stop clears outstanding work. The gateway permits an accepted job to finish during pause.

The production CSV uses gateway wall-clock timestamps and includes scheduling and network delays. It cannot measure isolated firmware execution time or substitute for the formal benchmark.
