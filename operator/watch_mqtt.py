"""Read-only display of the two operator topics. No gateway or station control."""
import asyncio
import json
import ssl
import sys
from datetime import datetime
from pathlib import Path

import aiomqtt

CONFIG = Path(__file__).resolve().parents[1] / "config"
STATUS = "mct431/operator/status"
RESULT = "mct431/operator/result"


def describe(s):
    b = s.get("benchmark") or {}
    route = s.get("inspection_route", "unknown")
    if s.get("mode") == "benchmark":
        stats = b.get("stats") or {}
        return (f"Benchmark {stats.get('protocol', '-')} {b.get('status', 'idle')} "
                f"{b.get('seq', 0)}/{b.get('total', 500)} | "
                f"on time {stats.get('on_time', 0)} | late {stats.get('late', 0)} | {route}")
    a = "up" if s.get("esp32_a_connected") else "down"
    b_link = "up" if s.get("esp32_b_connected") else "down"
    reason = s.get("fault_reason") or ""
    return (f"{s['state']} | A {a} B {b_link} | {route} | "
            f"{s.get('inspection_power', '-')} | queue {s['queue_depth']} | "
            f"inspected {s['inspected_count']}/{s['target_count']} | "
            f"pass {s['accepted_count']} fail {s['rejected_count']} | "
            f"recoveries {s.get('recovery_count', 0)} {reason}")


async def watch():
    context = ssl.create_default_context(cafile=str(CONFIG / "console-ca.local.pem"))
    key = (CONFIG / "operator.local.key").read_text().strip()
    async with aiomqtt.Client("192.168.137.1", 8883, tls_context=context,
                              username="operator", password=key, timeout=8) as client:
        for topic in (STATUS, RESULT):
            await client.subscribe(topic, qos=1)
        print("MQTTS connected on 8883. Monitoring operator status and results. Ctrl+C exits this viewer.", flush=True)
        messages = aiter(client.messages)
        while True:
            message = await asyncio.wait_for(anext(messages), 8)
            data = json.loads(message.payload)
            topic = str(message.topic)
            if topic == STATUS:
                line = describe(data)
            elif topic == RESULT:
                line = (f"command {data.get('command_id', '-')} {data.get('operation', '-')} "
                        f"success={data.get('success')} state={data.get('state', '-')}")
            else:
                continue
            print(datetime.now().strftime("%H:%M:%S"), topic, f"QoS {message.qos}", line, flush=True)


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(watch())
    except KeyboardInterrupt:
        pass
    except (OSError, TimeoutError, aiomqtt.MqttError, StopAsyncIteration) as error:
        sys.exit(f"Viewer stopped ({type(error).__name__}). Check the gateway, hotspot and paired credentials. Restart the viewer after the gateway.")

