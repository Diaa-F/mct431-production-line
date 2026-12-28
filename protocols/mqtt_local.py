"""Ephemeral, loopback-only broker and two independent MQTT 3.1.1 clients."""
import asyncio
import hmac
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass

import aiomqtt
from amqtt.broker import Broker
from amqtt.contexts import Action
from amqtt.plugins.base import BaseAuthPlugin, BaseTopicPlugin

REQUEST = "mct431/offline/atr/request"
REPLY = "mct431/offline/atr/reply"
COMMAND = "mct431/offline/operator/command"
PUBLISHERS = {REQUEST: "gateway", REPLY: "station", COMMAND: "operator"}
READERS = {REQUEST: "station", REPLY: "gateway", COMMAND: "gateway"}


class LocalUsers(BaseAuthPlugin):
    @dataclass
    class Config:
        passwords: dict[str, str]

    async def authenticate(self, *, session):
        secret = self.context.config.passwords.get(session.username)
        return bool(secret and hmac.compare_digest(secret.encode(), (session.password or "").encode()))


class LocalTopics(BaseTopicPlugin):
    async def topic_filtering(self, *, session=None, topic=None, action=None):
        roles = PUBLISHERS if action == Action.PUBLISH else READERS
        return bool(session and topic in roles and roles[topic] == session.username)


@asynccontextmanager
async def local_broker():
    passwords = {user: secrets.token_hex(16) for user in ("station", "gateway", "operator", "observer")}
    broker = Broker({"listeners": {"default": {"type": "tcp", "bind": "127.0.0.1:0"}},
                     "plugins": {"protocols.mqtt_local.LocalUsers": {"passwords": passwords},
                                 "protocols.mqtt_local.LocalTopics": {}}})
    await broker.start()
    try:
        port = broker._servers["default"].instance.sockets[0].getsockname()[1]

        def client(user):
            return aiomqtt.Client("127.0.0.1", port, identifier=user, username=user,
                                  password=passwords[user], clean_session=True, timeout=5)
        yield client
    finally:
        await broker.shutdown()


async def listen(client, topic, qos, handle):
    async for msg in client.messages:
        if str(msg.topic) != topic or msg.qos != qos or msg.retain:
            raise ValueError(f"unexpected MQTT envelope {msg.topic} qos={msg.qos} retain={msg.retain}")
        await handle(bytes(msg.payload))


async def command_check():
    """The probe has no connection to production equipment."""
    import json
    events = []
    async with local_broker() as connect:
        async with connect("gateway") as gateway, connect("operator") as operator, connect("observer") as observer:
            await gateway.subscribe(COMMAND, qos=1)
            # A permitted observer login has no permission to publish commands.
            await observer.publish(COMMAND, b'{"id":1,"op":"pause"}', qos=1)
            try:
                await asyncio.wait_for(anext(gateway.messages), .35)
            except asyncio.TimeoutError:
                events.append("observer command 1 rejected: no delivery")
            else:
                raise AssertionError("unauthorized command reached gateway")
            for body in (b'{"id":0,"op":"bad"}', b'{"id":2,"op":"pause"}'):
                await operator.publish(COMMAND, body, qos=1)
                message = await asyncio.wait_for(anext(gateway.messages), 2)
                if message.payload != body:
                    raise AssertionError("unexpected or delayed unauthorized command")
                try:
                    cmd = json.loads(message.payload)
                    valid = (type(cmd) is dict and set(cmd) == {"id", "op"}
                             and type(cmd["id"]) is int and 1 <= cmd["id"] <= 65535
                             and cmd["op"] in ("pause", "resume", "stop"))
                except (ValueError, UnicodeError):
                    valid = False
                events.append("operator command accepted (dry run)" if valid else "invalid command rejected")
    if events[1:] != ["invalid command rejected", "operator command accepted (dry run)"]:
        raise AssertionError(events)
    return events
