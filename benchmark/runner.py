"""Offline measurement engine. All times originate at the gateway monotonic clock."""
import asyncio
import csv
import math
import statistics
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass
from itertools import product

from benchmark.atr import SIZES, InvalidRecord, decode, encode
from protocols.offline import VARIANTS, open_link

FAULTS = ("omit", "duplicate", "corrupt", "disconnect")
NS = 1_000_000_000


@dataclass(frozen=True)
class Case:
    test_id: int
    protocol: str
    size: int
    rate: int
    repetition: int
    fault: str = "normal"
    count: int = 500
    deadline_ms: int = 500
    paced: bool = True

    def __post_init__(self):
        if (self.protocol not in VARIANTS or self.size not in SIZES or self.rate not in (10, 50)
                or self.fault not in ("normal", *FAULTS) or self.repetition not in (1, 2, 3)
                or not 3 <= self.count <= 500 or not 1 <= self.deadline_ms <= 60000
                or not 0 <= self.test_id <= 65535):
            raise ValueError("invalid benchmark condition")


def matrix(protocols=VARIANTS, sizes=SIZES, rates=(10, 50), repetitions=3,
           faults=("normal",), count=500, deadline_ms=500, paced=True):
    for i, fields in enumerate(product(faults, protocols, sizes, rates, range(1, repetitions+1)), 1):
        fault, protocol, size, rate, repetition = fields
        yield Case(i, protocol, size, rate, repetition, fault, count, deadline_ms, paced)


class Measurements:
    def __init__(self, case):
        self.case = case
        self.sent, self.arrived = {}, {}
        self.events = []
        self.highest = -1
        self.corrupt = self.duplicates = self.stale = self.reordered = 0
        self.interrupted = self.reconnected = self.recovered = None
        self.writes = self.reads = 0

    def event(self, ns, kind, seq=None, data=b"", detail=""):
        self.events.append((self.case.test_id, ns, kind, seq, data.hex(), detail))

    def request(self, ns, seq, data):
        self.sent.setdefault(seq, ns)
        self.event(ns, "send", seq, data)

    def validate(self, ns, data, side):
        try:
            test_id, seq, size = decode(data)
        except InvalidRecord as exc:
            self.corrupt += 1
            self.event(ns, "corrupt", None, data, f"{side}/{exc}")
            return None
        if test_id != self.case.test_id or size != self.case.size or seq not in self.sent:
            self.stale += 1
            self.event(ns, "unmatched", seq, data, side)
            return None
        return seq

    def station(self, data):
        now = time.perf_counter_ns()
        seq = self.validate(now, data, "station")
        if seq is None:
            return None
        self.event(now, "station", seq, data)
        return data

    def reply(self, data, ns=None):
        now = time.perf_counter_ns() if ns is None else ns
        seq = self.validate(now, data, "gateway")
        if seq is None:
            return
        if seq in self.arrived:
            self.duplicates += 1
            self.event(now, "duplicate", seq, data)
            return
        self.arrived[seq] = now
        if self.reconnected is not None and self.sent[seq] >= self.reconnected and self.recovered is None:
            self.recovered = now
        reordered = seq < self.highest
        self.reordered += reordered
        self.highest = max(seq, self.highest)
        self.event(now, "late" if self.late(seq) else "valid", seq, data,
                   "out_of_order" if reordered else "")

    def late(self, seq):
        return self.arrived[seq] - self.sent[seq] > self.case.deadline_ms * 1_000_000

    def rows(self):
        for seq in range(self.case.count):
            start = self.sent.get(seq)
            end = self.arrived.get(seq)
            if start is None:
                status = "omitted"
            elif end is None:
                status = "missing"
            else:
                status = "late" if self.late(seq) else "valid"
            yield (self.case.test_id, seq, start, end, status,
                   None if end is None else (end-start)/1e6)

    def summary(self):
        c = self.case
        times = list(self.sent.values())
        rtts = [(self.arrived[s]-self.sent[s])/1e6 for s in sorted(self.arrived)]
        late = sum(self.late(s) for s in self.arrived)
        jitter = [abs(a-b) for a, b in zip(rtts, rtts[1:])]
        end = max(self.arrived.get(s, t+c.deadline_ms*1_000_000) for s, t in self.sent.items())
        duration = (end-times[0])/NS
        return dict(source="offline", test_id=c.test_id, protocol=c.protocol,
                    payload_bytes=c.size, requested_hz=c.rate, repetition=c.repetition,
                    fault=c.fault, paced=c.paced, deadline_ms=c.deadline_ms, planned=c.count,
                    sent_unique=len(times), sends=sum(e[2] == "send" for e in self.events),
                    achieved_hz=(len(times)-1)*NS/(times[-1]-times[0]) if times[-1]>times[0] else None,
                    unique_valid=len(rtts), on_time=len(rtts)-late,
                    success_pct=100*(len(rtts)-late)/c.count, duration_s=duration,
                    goodput_Bps=c.size*len(rtts)/duration if duration else None,
                    mean_ms=statistics.fmean(rtts) if rtts else None,
                    median_ms=statistics.median(rtts) if rtts else None,
                    p95_ms=sorted(rtts)[math.ceil(.95*len(rtts))-1] if rtts else None,
                    stddev_ms=statistics.pstdev(rtts) if rtts else None,
                    jitter_ms=statistics.fmean(jitter) if jitter else None,
                    omitted=c.count-len(times), missing=c.count-len(rtts), corrupted=self.corrupt,
                    duplicate=self.duplicates, out_of_order=self.reordered, late=late, unmatched=self.stale,
                    recovery_s=(self.recovered-self.interrupted)/NS if self.recovered is not None else None,
                    modbus_writes=self.writes, modbus_reads=self.reads)

    def save(self, folder):
        with (folder/"events.csv").open("x", newline="", encoding="utf8") as file:
            writer = csv.writer(file)
            writer.writerow(("test_id","monotonic_ns","event","seq","atr_hex","detail"))
            writer.writerows(self.events)
        with (folder/"records.csv").open("x", newline="", encoding="utf8") as file:
            writer = csv.writer(file)
            writer.writerow(("test_id","seq","send_ns","reply_ns","status","rtt_ms"))
            writer.writerows(self.rows())


def wait_seconds(origin, seq, rate, now):
    """Absolute slots prevent accumulated relative-sleep drift."""
    return max(0, origin + seq*(NS // rate) - now) / NS


async def run(case, folder=None, *, adapter=open_link, progress=None):
    m = Measurements(case)
    clock = time.perf_counter_ns
    injection = case.count // 3
    records = [encode(case.test_id, i, case.size) for i in range(case.count)]

    async def drain(link, expected):
        # Bound in-flight packets during accelerated testing and leave a duplicate observation window.
        limit = clock() + case.deadline_ms * 1_000_000
        while len(m.arrived)+m.duplicates+m.corrupt < expected and clock() < limit:
            link.check()
            await asyncio.sleep(.001)
        link.check()

    try:
        async with AsyncExitStack() as stack:
            async def connect():
                return await stack.enter_async_context(adapter(case.protocol, m.station, m.reply))
            link = await connect()
            origin = clock()
            expected = 0
            for seq, data in enumerate(records):
                if case.paced:
                    delay = wait_seconds(origin, seq, case.rate, clock())
                    if delay > 0:
                        await asyncio.sleep(delay)
                elif seq and seq % 16 == 0:
                    await drain(link, expected)
                link.check()
                if progress and seq % 5 == 0:
                    progress(m, seq)
                action = case.fault if seq == injection else "normal"
                if action == "disconnect":
                    await drain(link, expected)
                    m.interrupted = clock()
                    m.event(m.interrupted, "disconnect", seq)
                    m.writes += link.writes
                    m.reads += link.reads
                    await stack.aclose()
                    await asyncio.sleep(.1)
                    link = await connect()
                    m.reconnected = clock()
                    m.event(m.reconnected, "reconnect", seq)
                    origin += m.reconnected-m.interrupted
                if action == "omit":
                    m.event(clock(), "omit", seq, data)
                    continue
                if action == "corrupt":
                    m.event(clock(), "inject_corruption", seq, data, "flip payload byte 0 after CRC")
                    data = data[:8] + bytes([data[8]^1]) + data[9:]
                for _ in range(2 if action == "duplicate" else 1):
                    m.request(clock(), seq, data)
                    await asyncio.wait_for(link.send(data), timeout=5)
                    expected += 1
            await drain(link, expected)
            if len(m.arrived) < len(m.sent):
                last_deadline = max(t for s,t in m.sent.items() if s not in m.arrived) + case.deadline_ms*1_000_000
                await asyncio.sleep(max(0, (last_deadline-clock())/NS))
            await asyncio.sleep(.03)
            link.check()
            m.writes += link.writes
            m.reads += link.reads
    finally:
        if folder:
            m.save(folder)
    if progress:
        progress(m, case.count)
    summary = m.summary()
    if adapter is not open_link:
        summary["source"] = "hardware"
    return summary
