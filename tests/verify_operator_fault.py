"""Exercise the real operator handler before the first controlled fault."""
import asyncio
import json
import sys
from pathlib import Path

from mqtt_negative import check
from protocols.live_mqtt import operator_loop, COMMAND

ROOT = Path(__file__).resolve().parents[1]

async def check_acl(gateway, client, host):
    sys.path.insert(0,str(ROOT/"operator"))
    import server
    server.gateway_instance = gateway
    path = ROOT/"results/operator-events.jsonl"
    start = path.stat().st_size if path.exists() else 0
    before = gateway.get_status()["next_command_id"]
    task = asyncio.create_task(operator_loop(client,gateway,server.mqtt_command))
    try:
        await check(host)
        await asyncio.sleep(.2)
        if task.done():
            await task
        assert gateway.state == "IDLE" and gateway.get_status()["next_command_id"] == before
        data = path.read_bytes()[start:]
        events = [json.loads(line)["event"] for line in data.splitlines()]
        assert {"role":"station","denied":"PUBLISH","topic":COMMAND} in events, events
        assert events.count("rejected retained or wrong-QoS command")==2
        assert {"success":False,"reason":"invalid command"} in events
        assert len(events)==4
        with (ROOT/"captures/hardware/faults-operator.jsonl").open("ab") as output:
            output.write(data)
        print("Operator audit verified, idle state and next command ID unchanged.",flush=True)
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)

