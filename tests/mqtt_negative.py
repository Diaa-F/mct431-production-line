"""Run while the integrated lab server is IDLE. No command should execute."""
import asyncio
import sys
import json
from pathlib import Path
import aiomqtt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from protocols.live_mqtt import COMMAND, RESULT, STATUS, trust_context


async def check(host):
    def login(role):
        key=(ROOT/"config"/(role+".local.key")).read_text().strip()
        return aiomqtt.Client(host,8883,tls_context=trust_context(),username=role,password=key)
    async with login("operator") as operator, login("station") as station:
        await operator.subscribe(RESULT,qos=1)
        await operator.subscribe(STATUS,qos=1)
        async with asyncio.timeout(5):
            async for msg in operator.messages:
                if str(msg.topic)==STATUS:
                    status=json.loads(msg.payload)
                    break
        assert status["state"]=="IDLE" and status["mode"]=="production"
        await operator.unsubscribe(STATUS)
        probe=json.dumps(dict(operation="pause", command_id=status["next_command_id"]))
        await station.publish(COMMAND,probe,qos=1)
        await operator.publish(COMMAND,probe,qos=1,retain=True)
        await operator.publish(COMMAND,probe,qos=0)
        await asyncio.sleep(.4)
        await operator.publish(COMMAND,b'{"operation":"start","command_id":0}',qos=1)
        async with asyncio.timeout(5):
            async for msg in operator.messages:
                if str(msg.topic)==RESULT:
                    assert json.loads(msg.payload)=={"success":False,"reason":"invalid command"}
                    break
        print("Unauthorized, retained and QoS 0 probes caused no dispatch. Malformed start explicitly rejected.")


if __name__=="__main__":
    if sys.platform=="win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(check(sys.argv[1]))
