"""Audit completed physical runs independently of runner.summary, retaining losses."""
import argparse
import csv
import itertools
import json
import math
import re
import statistics as st
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from benchmark.atr import encode

PROTOCOLS = ("serial", "tcp", "udp", "mqtt0", "mqtt1", "modbus")
OUT = ROOT / "captures/hardware"


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def verify(key):
    folder = ROOT / "results/raw" / key
    summary, = read(folder / "summary.csv")
    plan = json.loads((folder / "plan.json").read_text())
    test = plan["test_id"]
    size = plan["size"]
    fault = plan["fault"]
    assert plan["paced"] and plan["count"] == 500 and plan["deadline_ms"] == 500
    assert summary["source"] == "hardware" and summary["paced"] == "True"
    for field, value in (("payload_bytes",size),("requested_hz",plan["rate"]),("test_id",test),
                         ("protocol",plan["protocol"]),("repetition",plan["repetition"]),
                         ("planned",500),("deadline_ms",500),("fault",fault)):
        assert summary[field] == str(value), (key,field)
    events = read(folder / "events.csv")
    records = read(folder / "records.csv")
    assert len(records) == 500
    sends, replies, marks = {}, {}, {}
    counts = Counter()
    highest = -1
    reordered = 0
    for event in events:
        assert int(event["test_id"]) == test
        kind = event["event"]
        counts[kind] += 1
        ns = int(event["monotonic_ns"])
        if kind in ("corrupt", "unmatched"):
            continue
        seq = int(event["seq"])
        assert 0 <= seq < 500
        if kind in ("omit","inject_corruption","disconnect","reconnect"):
            assert seq == 166 and kind not in marks
            marks[kind] = ns
            continue
        raw = encode(test,seq,size)
        if kind == "send" and fault == "corrupt" and seq == 166:
            raw = raw[:8] + bytes([raw[8]^1]) + raw[9:]
        assert event["atr_hex"] == raw.hex(), (key,seq,kind)
        if kind == "send":
            assert seq not in sends or (seq == 166 and fault == "duplicate")
            sends.setdefault(seq,ns)
        elif kind == "duplicate":
            assert seq in replies
        else:
            assert seq not in replies and ns >= sends[seq]
            assert kind == ("late" if ns-sends[seq] > 500_000_000 else "valid")
            replies[seq] = ns
            reordered += seq < highest
            highest = max(highest,seq)
    assert set(marks) == {"normal":set(),"duplicate":set(),"omit":{"omit"},
                          "corrupt":{"inject_corruption"},"disconnect":{"disconnect","reconnect"}}[fault]
    assert set(sends) == set(range(500)) - ({166} if fault=="omit" else set())
    assert counts["send"] == len(sends) + (fault=="duplicate")
    times = []
    for seq,row in enumerate(records):
        assert int(row["seq"]) == seq and int(row["test_id"]) == test
        assert row["send_ns"] == str(sends.get(seq,"")) and row["reply_ns"] == str(replies.get(seq,""))
        status = "omitted" if seq not in sends else "missing"
        if seq in replies:
            t = (replies[seq]-sends[seq])/1e6
            times.append(t)
            assert float(row["rtt_ms"]) == t
            status = "late" if t > 500 else "valid"
        else:
            assert not row["rtt_ms"]
        assert row["status"] == status
    duration = (max(replies.get(i,t+500_000_000) for i,t in sends.items())-sends[0])/1e9
    metrics = dict(sent_unique=len(sends),sends=counts["send"],unique_valid=len(times),
                   late=counts["late"],on_time=counts["valid"],success_pct=100*counts["valid"]/500,
                   missing=500-len(times),omitted=500-len(sends),corrupted=counts["corrupt"],
                   unmatched=counts["unmatched"],duplicate=counts["duplicate"],out_of_order=reordered,
                   achieved_hz=(len(sends)-1)*1e9/(sends[499]-sends[0]),
                   duration_s=duration,goodput_Bps=size*len(times)/duration)
    if times:
        metrics.update(mean_ms=st.mean(times),median_ms=st.median(times),
                       p95_ms=sorted(times)[math.ceil(.95*len(times))-1],stddev_ms=st.pstdev(times))
    if len(times)>1:
        metrics["jitter_ms"]=st.mean(abs(a-b) for a,b in zip(times,times[1:]))
    if fault == "disconnect":
        recovery = [t for i,t in replies.items() if sends[i] >= marks["reconnect"]]
        if recovery:
            metrics["recovery_s"]=(min(recovery)-marks["disconnect"])/1e9
        else:
            assert not summary["recovery_s"]
    for name,value in metrics.items():
        assert math.isclose(float(summary[name]),value,abs_tol=1e-8), (key,name,value,summary[name])
    return dict(run=key,**summary)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("logs",type=Path,nargs="+")
    parser.add_argument("--partial",action="store_true")
    parser.add_argument("--faults",action="store_true")
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit("Run without -O to enable integrity checks")
    faults = ("omit","duplicate","corrupt","disconnect") if args.faults else ("normal",)
    required = set(itertools.product(faults, PROTOCOLS, (16,64,128), (10,50), (1,2,3)))
    total = len(required)
    output = []
    for log in args.logs:
        for key in re.findall(r"^\w+ ([0-9a-f]{32}) ",log.read_text(encoding="utf-8-sig"),re.M):
            s = verify(key)
            condition = (s["fault"],s["protocol"],int(s["payload_bytes"]),int(s["requested_hz"]),int(s["repetition"]))
            assert condition in required, ("unexpected or repeated",condition)
            required.remove(condition)
            output.append(s)
    print(len(output),"of",total,"verified")
    for proto in PROTOCOLS:
        group = [r for r in output if r["protocol"] == proto]
        if group:
            print(proto,len(group),"runs",*(f"{k}={sum(int(r[k]) for r in group)}"
                  for k in ("on_time","late","missing","duplicate","out_of_order","corrupted")))
    if args.partial:
        return
    if required:
        raise SystemExit(f"Missing {len(required)} conditions, including {sorted(required)[:3]}")
    dest = OUT / ("matrix-faults.csv" if args.faults else "matrix-normal.csv")
    with dest.open("w",newline="",encoding="utf8") as stream:
        writer = csv.DictWriter(stream,fieldnames=output[0].keys())
        writer.writeheader()
        writer.writerows(output)


if __name__ == "__main__":
    main()
