"""Authenticated MQTT operator for a separate PC on the private hotspot."""
import argparse
import ssl
import asyncio
import json
from pathlib import Path
import sys
import aiomqtt

BASE = "mct431/operator/"


async def execute(args):
    key = args.key.read_text().strip()
    async with aiomqtt.Client(args.host,8883,tls_context=ssl.create_default_context(cafile=str(args.ca)),username="operator",password=key) as client:
        await client.subscribe(BASE+"result",qos=1)
        await client.subscribe(BASE+"status",qos=1)
        async with asyncio.timeout(12):
            async for message in client.messages:
                data=json.loads(message.payload)
                if str(message.topic)==BASE+"status":
                    break
            if args.operation=="status":
                print(json.dumps(data,indent=2))
                return
            command=dict(operation=args.operation,command_id=data["next_command_id"])
            if args.operation=="start":
                if not args.batch:
                    raise ValueError("Provide --batch TARGET TPROD TINSP N K")
                command.update(zip(("target_count","cycle_time_ms","inspection_time_ms","rule_N","rule_K"),args.batch))
            await client.publish(BASE+"command",json.dumps(command),qos=1,retain=False)
            async for message in client.messages:
                if str(message.topic)==BASE+"result":
                    result=json.loads(message.payload)
                    if result.get("command_id")==command["command_id"]:
                        print(json.dumps(result))
                        if not result["success"]:
                            raise SystemExit(1)
                        return


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("operation",choices=("status","start","pause","resume","stop"))
    p.add_argument("--batch",type=int,nargs=5)
    p.add_argument("--host",default="192.168.137.1")
    p.add_argument("--ca",type=Path,default=Path(__file__).resolve().parents[1]/"config/console-ca.local.pem")
    p.add_argument("--key",type=Path,default=Path(__file__).resolve().parents[1]/"config/operator.local.key")
    if sys.platform=="win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(execute(p.parse_args()))
