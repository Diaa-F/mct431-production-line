# MCT431 · ESP32 production line

Two ESP32s model a factory line. Station A produces parts, a Python gateway queues them, and station B returns an inspection decision for each part. The browser dashboard shows the line in motion and lets an operator pause a batch, investigate faults and compare six communication methods.

![Production paused with five parts queued and three inspected](docs/images/console-paused.png)

## Follow one part

1. **Produce.** [Station A](firmware/esp32_a_production) sends a framed job over USB serial. The [gateway](gateway) checks the frame and queues the job.
2. **Inspect.** The gateway sends the job over a persistent TCP connection with mutual TLS. [Station B](firmware/esp32_b_inspection) applies the inspection rule and returns the decision with the job ID.
3. **Track.** The [operator console](operator) updates over HTTPS and secure WebSockets. The Python process hosts the MQTT broker for authenticated commands and events. The gateway tracks completed jobs to prevent double counting after retries.

| Operator sign-in | Batch results and event log |
| --- | --- |
| ![Sign-in form](docs/images/console-login.png) | ![Completed batch and event history](docs/images/console-complete.png) |

## Protocol benchmarks

The [runner](benchmark) uses the same application test record across serial, TCP, UDP, MQTT QoS 0, MQTT QoS 1 and Modbus TCP. The hardware run below sent 500 records at 50 messages per second. All 500 MQTT QoS 0 responses arrived on time in this run.

![MQTT QoS 0 hardware run showing throughput and round-trip time](docs/images/console-mqtt0.png)

Across the original normal-operation trials, TCP and Modbus TCP both delivered 9,000 of 9,000 records on time. Modbus had a lower 95th-percentile round trip. TCP had a lower median and carried the existing job and acknowledgement messages directly. We chose TCP for inspection and later added mutual TLS. The chart shows the **original baseline**, before that security change.

![Latency and deadline misses by protocol](results/plots/02-latency.png)

[Summary CSV](results/plots/protocols.csv) · [Per-condition CSV](results/plots/conditions.csv) · [Recovery](docs/recovery.md) · [PlantUML sources](docs/diagrams/)

## Fresh checkout

Use PowerShell with Python 3.11. Run these commands once in a new checkout. They create local credentials for testing and for a new pair of boards. Existing hardware requires its matching credentials.

~~~powershell
py -3.11 -m venv .local/bench
$py = '.\.local\bench\Scripts\python.exe'
& $py -m pip install -r requirements.txt
& $py config/init_station.py
& $py config/init_tls.py
& $py config/init_console.py
& $py -B -m unittest discover -s tests -p 'test_*.py'
& $py -B tests/test_protocol_units.py
~~~

These tests run without boards. See the [offline benchmark](docs/benchmark.md) for local experiments.

### Hardware setup

Use ESP-IDF 6.1 for the ESP32. Copy the two templates below and edit the copies with your own network settings. Keep generated keys, configured headers and built images private.

~~~powershell
$main = 'firmware/esp32_b_inspection/main'
Copy-Item config/config_b.example.h "$main/config_local.h"
Copy-Item config/discussion.example.h "$main/discussion_local.h"
~~~

Build each firmware project from its own directory in an ESP-IDF shell using `idf.py build`. Check the serial port and partition layout before programming a dedicated board. See [station security and OTA](docs/secure_station.md) and [network layout](docs/Discussion_hotspots.md).

For the documented Windows hotspot setup, the gateway has address 192.168.137.1. Substitute station A's current COM port. Run one gateway from the repository root.

~~~powershell
.\run-production.ps1 -PortA COM10 -WebHost 192.168.137.1
~~~

Follow [console access](docs/Console_access.md) before opening https://192.168.137.1:8000. Run `.\run-demo.ps1` in a second terminal for the guided demo. See [power and recovery](docs/Power_demo.md) for sleep and wake checks.

The screenshots and engineering notes document the test setup. Port numbers, historical paths and network addresses in those notes are examples. Raw captures, private run folders and academic submissions stay outside this repository.
