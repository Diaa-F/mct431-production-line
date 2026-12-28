"""Hardware-only paths. Gateway owns the COM port and TCP control session."""
import asyncio
import csv
import json
import secrets
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from benchmark.runner import Case, run
from gateway.serial_link import slip_encode
from protocols.offline import Link, Datagram
from protocols.live_mqtt import REQUEST, REPLY, READY
from protocols.mqtt_local import listen

ROOT = Path(__file__).resolve().parents[1]


async def select(g, test_id, mqtt=False):
    loop = asyncio.get_running_loop()
    ack = asyncio.Event()
    g.tcp_link.on_mode = lambda value: loop.call_soon_threadsafe(ack.set) if value == test_id else None
    try:
        for _ in range(3):
            if not g.tcp_link.send_packet(0x30, test_id.to_bytes(2,"big") + (bytes([1]) if mqtt else b"")):
                raise ConnectionError("Control connection lost")
            try:
                await asyncio.wait_for(ack.wait(), 1)
                return
            except TimeoutError:
                pass
        raise TimeoutError("No benchmark mode acknowledgement from B")
    finally:
        g.tcp_link.on_mode = None


class Hardware:
    def __init__(self, g, client):
        self.g, self.client = g, client
        self.next_id = secrets.randbelow(32768)

    @asynccontextmanager
    async def connect(self, protocol, receive, reply, test_id):
        g = self.g
        loop = asyncio.get_running_loop()
        link = Link(None, reply)
        ip = g.tcp_link.client_addr[0]
        async with AsyncExitStack() as stack:
            if protocol == "serial":
                port = g.serial_link
                port.on_atr = lambda raw: loop.call_soon_threadsafe(reply, raw)
                stack.callback(setattr,port,"on_atr",None)
                async def send(data):
                    wire = slip_encode(data)
                    with port.tx_lock:
                        if port.ser.write(wire) != len(wire):
                            raise IOError("Incomplete UART write")
                link.send = send
            elif protocol in ("tcp","modbus"):
                mb = protocol == "modbus"
                await link.tcp(stack, mb, (ip, 502 if mb else 5100))
            elif protocol == "udp":
                transport, _ = await loop.create_datagram_endpoint(
                    lambda: Datagram(reply,link.errors), remote_addr=(ip,5101))
                stack.callback(transport.close)
                async def send(data):
                    transport.sendto(data)
                link.send = send
            else:
                qos = int(protocol[-1])
                async with self.client("runner") as control:
                    await control.subscribe(READY, qos=1)
                    async with asyncio.timeout(15):
                        async for msg in control.messages:
                            if msg.payload == test_id.to_bytes(2,"big"):
                                break
                conn = await stack.enter_async_context(self.client("runner"))
                await conn.subscribe(REPLY,qos=qos)
                async def response(data):
                    reply(data)
                link.spawn(listen(conn,REPLY,qos,response))
                async def send(data):
                    await conn.publish(REQUEST,data,qos=qos)
                link.send = send
            try:
                yield link
                link.check()
            finally:
                await link.stop()

    def progress(self, m, seq, link=None):
        if not self.g._ready():
            raise ConnectionError("Lost station heartbeat")
        stats = m.summary() if m.sent else {}
        stats["source"] = "hardware"
        if link and seq < m.case.count and m.case.protocol == "modbus":
            stats.update(modbus_writes=m.writes + link.writes, modbus_reads=m.reads + link.reads)
        ids = list(m.arrived)[-60:]
        self.g.benchmark = dict(status="running", seq=seq, total=m.case.count, stats=stats,
            samples=[(m.arrived[i]-m.sent[i])/1e6 for i in ids], sample_ids=ids)
        if seq and seq % 50 == 0:
            self.g.add_log(f"Benchmark {m.case.protocol} {seq}/{m.case.count} | "
                           f"{stats['unique_valid']} valid, {stats['late']} late")
        else:
            self.g._notify_update()

    async def execute(self, protocol, size, rate, count=500, repetition=1, fault="normal"):
        g = self.g
        self.next_id = (self.next_id+1) % 32768
        case = Case(32768+self.next_id,protocol,size,rate,repetition,fault=fault,count=count)
        openings = 0
        active_link = None
        @asynccontextmanager
        async def adapter(name, receive, reply):
            nonlocal openings, active_link
            openings += 1
            if name == "serial" and openings > 1:
                await asyncio.to_thread(g.serial_link.open)
                async with asyncio.timeout(6):
                    while not g.last_serial_heartbeat:
                        await asyncio.sleep(.02)
            async with self.connect(name, receive, reply, case.test_id) as link:
                active_link = link
                yield link
            if name == "serial" and fault == "disconnect" and openings == 1:
                await asyncio.to_thread(g.serial_link.close)
                g.last_serial_heartbeat = None

        folder = ROOT/"results/raw"/uuid4().hex
        try:
            folder.mkdir(parents=True)
            (folder/"plan.json").write_text(json.dumps(asdict(case),indent=2))
            # Keep benchmark I/O out of an earlier production run.
            g.serial_link.trace = None
            if protocol == "serial":
                def trace(direction, data):
                    import time
                    with (folder/"serial.log").open("a",encoding="ascii") as out:
                        print(time.perf_counter_ns(),direction,data.hex(),file=out)
                g.serial_link.trace = trace
            endpoint = "ESP32 A via USB" if protocol == "serial" else f"ESP32 B {g.tcp_link.client_addr[0]}"
            g.add_log(f"Benchmark {protocol} | {endpoint} | {size} B, {rate} Hz, "
                      f"{count} records, repetition {repetition}, {fault}")
            await select(g,case.test_id,protocol.startswith("mqtt"))
            try:
                summary = await run(case,folder,adapter=adapter,progress=lambda m, seq: self.progress(m, seq, active_link))
            finally:
                await select(g,0)
            with (folder/"summary.csv").open("x", newline="") as f:
                writer = csv.DictWriter(f,fieldnames=summary.keys())
                writer.writeheader()
                writer.writerow(summary)
            g.benchmark.update(status="finished", stats=summary, run_id=folder.name)
            p95 = summary["p95_ms"]
            latency = "no replies" if p95 is None else f"p95 {p95:.2f} ms"
            g.add_log(f"Benchmark {protocol} complete | {summary['on_time']}/{count} on time, "
                      f"{summary['missing']} missing, {latency} | saved results/raw/{folder.name}")
            return summary
        except (Exception,asyncio.CancelledError) as exc:
            g.benchmark = dict(status="aborted",error=str(exc) or "Cancelled")
            g.add_log(f"Benchmark {protocol} aborted | {g.benchmark['error']}")
            raise
        finally:
            g.serial_link.trace = None
            g._notify_update()
