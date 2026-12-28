"""Authenticated operator and benchmark topics for the private lab hotspot."""
import asyncio
from contextvars import ContextVar
import json
import secrets
import ssl
import time
from pathlib import Path
from contextlib import asynccontextmanager
from amqtt.contexts import Action
from amqtt.broker import Broker
from amqtt.plugins.base import BaseTopicPlugin
import aiomqtt

ROOT = Path(__file__).resolve().parents[1]
REQUEST, REPLY, READY = ("mct431/atr/"+x for x in ("request","reply","ready"))
COMMAND, STATUS, RESULT = ("mct431/operator/"+x for x in ("command","status","result"))
PUBLISH = {"operator":{COMMAND}, "gateway":{STATUS, RESULT}, "station":{REPLY,READY}, "runner":{REQUEST}}
SUBSCRIBE = {"operator":{STATUS,RESULT}, "gateway":{COMMAND}, "station":{REQUEST}, "runner":{REPLY,READY}}


def audit(event):
    file = ROOT/"results"/"operator-events.jsonl"
    with file.open("a", encoding="utf8") as out:
        print(json.dumps(dict(time_ns=time.time_ns(), event=event)), file=out)


class LabBroker(Broker):
    # aMQTT 0.11.3 otherwise forwards at subscription QoS, upgrading QoS 0.
    published_qos = ContextVar("published_qos", default=None)

    async def _publish_retained_messages_for_subscription(self, subscription, session):
        # The broker can replay existing subscriptions on connect. Only explicit
        # readiness subscribers may receive this retained control message.
        if (subscription[0] == READY and session.username == "runner" and
                any(s is session for s, _ in self._subscriptions.get(READY, []))):
            await super()._publish_retained_messages_for_subscription(subscription, session)

    async def _handle_message_delivery(self, client_session, handler, wait_deliver):
        message = wait_deliver.result()
        if message and message.topic == COMMAND and (
                message.qos != 1 or message.publish_packet.retain_flag):
            audit("rejected retained or wrong-QoS command")
            return True
        token = self.published_qos.set(message.qos if message else None)
        try:
            return await super()._handle_message_delivery(client_session, handler, wait_deliver)
        finally:
            self.published_qos.reset(token)

    async def _broadcast_message(self, session, topic, data, force_qos=None):
        if topic in (REQUEST, REPLY):
            force_qos = self.published_qos.get()
        await super()._broadcast_message(session, topic, data, force_qos)


from protocols.mqtt_local import LocalUsers

class LiveUsers(LocalUsers):
    async def authenticate(self, *, session):
        allowed = await super().authenticate(session=session)
        if not allowed:
            audit("MQTTS credentials rejected")
        return allowed


class Policy(BaseTopicPlugin):
    async def topic_filtering(self, *, session=None, topic=None, action=None):
        role = session.username if session else None
        permissions = PUBLISH if action == Action.PUBLISH else SUBSCRIBE
        ok = topic in permissions.get(role, set())
        if not ok:
            audit(dict(denied=action.name, role=role, topic=topic))
        return ok


def trust_context():
    return ssl.create_default_context(cafile=str(ROOT/"config/console-ca.local.pem"))


def credentials():
    result = {}
    for name in ("operator","station"):
        path = ROOT/"config"/(name+".local.key")
        if not path.exists() and name == "operator":
            with path.open("x") as f:
                f.write(secrets.token_hex(16))
        result[name] = path.read_text().strip()
        if len(result[name]) < 24:
            raise ValueError("Missing private MQTT key")
    result.update({name:secrets.token_hex(16) for name in ("gateway","runner","observer")})
    return result


@asynccontextmanager
async def broker(host):
    passwords = credentials()
    service = LabBroker({"listeners":{"default":{"type":"tcp","bind":f"{host}:8883",
        "ssl":True,"certfile":str(ROOT/"config/broker.local.pem"),
        "keyfile":str(ROOT/"config/broker-key.local.pem")}},
        "plugins":{"protocols.live_mqtt.LiveUsers":{"passwords":passwords},
                   "protocols.live_mqtt.Policy":{}}})
    await service.start()
    def client(role):
        return aiomqtt.Client(host, 8883, tls_context=trust_context(), username=role, password=passwords[role],
                              identifier=role+"-"+secrets.token_hex(4), clean_session=True, timeout=5)
    try:
        yield client
    finally:
        await service.shutdown()


async def operator_loop(client, gateway, dispatch):
    async with client("gateway") as channel:
        await channel.subscribe(COMMAND, qos=1)
        async def telemetry():
            while True:
                state = gateway.get_status()
                state.pop("recent_logs", None)
                await channel.publish(STATUS, json.dumps(state), qos=1)
                await asyncio.sleep(1)
        task = asyncio.create_task(telemetry())
        try:
            async for msg in channel.messages:
                response = {"success":False}
                try:
                    data = json.loads(msg.payload)
                    if msg.retain or msg.qos != 1 or type(data) is not dict:
                        raise ValueError
                    op = data.pop("operation")
                    if type(op) is not str or op not in ("start","pause","resume","stop"):
                        raise ValueError
                    response.update(await dispatch(op,data))
                except (KeyError, TypeError, ValueError, UnicodeError, RecursionError):
                    response["reason"]="invalid command"
                audit(response)
                await channel.publish(RESULT,json.dumps(response),qos=1)
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)

