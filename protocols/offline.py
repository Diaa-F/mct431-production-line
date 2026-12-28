"""Local-only endpoints. TCP, UDP, MQTT and Modbus use real loopback sockets."""
import asyncio
import struct
from contextlib import AsyncExitStack, asynccontextmanager

from gateway.serial_link import SlipDecoder, slip_encode
from protocols.mqtt_local import REQUEST, REPLY, listen, local_broker

VARIANTS = ("serial", "tcp", "udp", "mqtt0", "mqtt1", "modbus")
HOST = "127.0.0.1"
MBAP = struct.Struct(">HHHB")
RESPONSE_BASE = 100


def frame(data):
    return struct.pack(">H", len(data)) + data


async def read_frame(reader):
    size, = struct.unpack(">H", await reader.readexactly(2))
    if not 1 <= size <= 138:
        raise ValueError("invalid TCP record length")
    return await reader.readexactly(size)


async def read_adu(reader):
    tx, protocol, length, unit = MBAP.unpack(await reader.readexactly(7))
    if protocol or unit != 1 or not 2 <= length <= 254:
        raise ValueError("invalid MBAP header")
    return tx, await reader.readexactly(length - 1)


def adu(tx, pdu):
    return MBAP.pack(tx, 0, len(pdu)+1, 1) + pdu


class Registers:
    """FC16 at 0 commits one request. FC03 at 100 reads its validated reply."""
    def __init__(self, receive):
        self.receive = receive
        self.result = None

    def apply(self, pdu):
        if not pdu:
            raise ValueError("empty PDU")
        fc = pdu[0]
        if fc == 16:
            self.result = None  # even a failed write invalidates the previous response
            if len(pdu) < 6:
                return bytes([0x90, 3])
            address, count, size = struct.unpack(">HHB", pdu[1:6])
            if address or count not in (13, 37, 69) or size != count*2 or size != len(pdu)-6:
                return bytes([0x90, 3])
            self.result = self.receive(pdu[6:])
            return pdu[:5] if self.result is not None else bytes([0x90, 3])
        if fc == 3 and len(pdu) == 5:
            address, count = struct.unpack(">HH", pdu[1:])
            if address == RESPONSE_BASE and self.result and count*2 == len(self.result):
                return bytes([3, count*2]) + self.result
            return bytes([0x83, 2])
        return bytes([fc | 0x80, 1])


class Datagram(asyncio.DatagramProtocol):
    def __init__(self, handle, errors):
        self.handle, self.errors = handle, errors

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        try:
            response = self.handle(data)
            if response is not None:
                self.transport.sendto(response, addr)
        except Exception as exc:
            self.errors.append(exc)

    def error_received(self, exc):
        self.errors.append(exc)


async def close_writer(writer):
    writer.close()
    await writer.wait_closed()


class Link:
    def __init__(self, receive, reply):
        self.receive, self.reply = receive, reply
        self.tasks, self.errors = [], []
        self.writes = self.reads = self.tx = 0

    def spawn(self, coro):
        self.tasks.append(asyncio.create_task(coro))

    def check(self):
        if self.errors:
            raise self.errors[0]
        for task in self.tasks:
            if task.done():
                task.result()
                raise ConnectionError("offline reader exited unexpectedly")

    async def stop(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def tcp(self, stack, modbus, target=None):
        async def station(reader, writer):
            registers = Registers(self.receive)
            try:
                while True:
                    if modbus:
                        tx, pdu = await read_adu(reader)
                        writer.write(adu(tx, registers.apply(pdu)))
                    else:
                        response = self.receive(await read_frame(reader))
                        if response is None:
                            continue
                        writer.write(frame(response))
                    await writer.drain()
            finally:
                writer.close()

        if target is None:
            server = await asyncio.start_server(
                lambda r, w: self.spawn(station(r, w)), HOST, 0)
            await stack.enter_async_context(server)
            target = (HOST, server.sockets[0].getsockname()[1])
        reader, writer = await asyncio.wait_for(asyncio.open_connection(*target), 5)
        stack.push_async_callback(close_writer, writer)

        async def responses():
            while True:
                self.reply(await read_frame(reader))

        async def send(data):
            writer.write(frame(data))
            await writer.drain()

        async def transaction(pdu):
            self.tx = (self.tx + 1) & 0xffff
            writer.write(adu(self.tx, pdu))
            await writer.drain()
            tx, result = await read_adu(reader)
            if tx != self.tx:
                raise ValueError("stale Modbus transaction")
            return result

        async def exchange(data):
            count = len(data)//2
            request = struct.pack(">BHHB", 16, 0, count, len(data)) + data
            self.writes += 1
            ack = await transaction(request)
            if ack == bytes([0x90, 3]):
                return
            if ack != request[:5]:
                raise ValueError("invalid write response")
            self.reads += 1
            response = await transaction(struct.pack(">BHH", 3, RESPONSE_BASE, count))
            if response[:2] != bytes([3, len(data)]) or len(response) != len(data)+2:
                raise ValueError("invalid register read")
            if response[2:8] != data[:6]:
                raise ValueError("stale Modbus register contents")
            self.reply(response[2:])

        if modbus:
            self.send = exchange
        else:
            self.spawn(responses())
            self.send = send

    async def udp(self, stack):
        loop = asyncio.get_running_loop()
        dst, _ = await loop.create_datagram_endpoint(
            lambda: Datagram(self.receive, self.errors), local_addr=(HOST, 0))
        stack.callback(dst.close)
        src, _ = await loop.create_datagram_endpoint(
            lambda: Datagram(self.reply, self.errors), remote_addr=dst.get_extra_info("sockname"))
        stack.callback(src.close)

        async def send(data):
            src.sendto(data)
        self.send = send

    async def mqtt(self, stack, qos):
        enter = stack.enter_async_context
        connect = await enter(local_broker())
        station = await enter(connect("station"))
        gateway = await enter(connect("gateway"))
        await station.subscribe(REQUEST, qos=qos)
        await gateway.subscribe(REPLY, qos=qos)

        async def handle(data):
            result = self.receive(data)
            if result is not None:
                await station.publish(REPLY, result, qos=qos)

        async def response(data):
            self.reply(data)

        async def send(data):
            await gateway.publish(REQUEST, data, qos=qos)

        self.spawn(listen(station, REQUEST, qos, handle))
        self.spawn(listen(gateway, REPLY, qos, response))
        self.send = send

    def serial(self, stack):
        import serial
        ports = [stack.enter_context(serial.serial_for_url("loop://", baudrate=115200, timeout=.5))
                 for _ in range(2)]

        def transfer(port, data):
            wire = slip_encode(data)
            port.write(wire)
            decoder = SlipDecoder()
            packets = decoder.feed(port.read(3)) + decoder.feed(port.read(len(wire)-3))
            if len(packets) != 1:
                raise ValueError("SLIP boundary error")
            return packets[0]

        def exchange(data):
            result = self.receive(transfer(ports[0], data))
            if result is not None:
                self.reply(transfer(ports[1], result))

        async def send(data):
            exchange(data)

        self.serial_exchange = exchange
        self.send = send


@asynccontextmanager
async def open_link(name, receive, reply):
    async with AsyncExitStack() as stack:
        link = Link(receive, reply)
        try:
            if name == "serial":
                link.serial(stack)
            elif name in ("tcp", "modbus"):
                await link.tcp(stack, name == "modbus")
            elif name == "udp":
                await link.udp(stack)
            elif name in ("mqtt0", "mqtt1"):
                await link.mqtt(stack, int(name[-1]))
            else:
                raise ValueError(name)
            yield link
            link.check()
        finally:
            await link.stop()
