"""Check the recorded pilot against the raw response timestamps, without excluding late data."""
import csv
import re
import sys
import statistics
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from benchmark.atr import decode

OUT=ROOT/"captures/hardware"

def rows(path):
    with path.open(newline="",encoding="utf8") as file:
        return list(csv.DictReader(file))

for name,expected in (("atr-final",6),("hardware-faults",24)):
    keys=re.findall(r"^\w+ ([0-9a-f]{32}) ",(OUT/(name+".log")).read_text(encoding="utf8"),re.M)
    assert len(set(keys))==expected
    report=[]
    for key in keys:
        folder=ROOT/"results/raw"/key
        s,=rows(folder/"summary.csv")
        records=rows(folder/"records.csv")
        events=rows(folder/"events.csv")
        assert s["source"]=="hardware"
        assert len(records)==int(s["planned"])
        arrivals={}
        for event in events:
            if event["event"] in ("valid","late"):
                seq=int(event["seq"])
                assert seq not in arrivals
                assert decode(bytes.fromhex(event["atr_hex"]))==(int(s["test_id"]),seq,int(s["payload_bytes"]))
                arrivals[seq]=int(event["monotonic_ns"])
        times=[]
        for seq,r in enumerate(records):
            assert seq==int(r["seq"])
            if seq in arrivals:
                assert arrivals[seq]==int(r["reply_ns"])
                times.append((arrivals[seq]-int(r["send_ns"]))/1e6)
                assert float(r["rtt_ms"])==times[-1]
        assert abs(statistics.mean(times)-float(s["mean_ms"]))<1e-6
        assert sum(t<=float(s["deadline_ms"]) for t in times)==int(s["on_time"])
        assert len(times)==len(records)-int(s["fault"] in ("omit","corrupt"))
        assert int(s["duplicate"])==int(s["fault"]=="duplicate")
        assert bool(s["recovery_s"])==(s["fault"]=="disconnect")
        report.append(dict(run=key,**s))
    with (OUT/(name+".csv")).open("w",newline="",encoding="utf8") as f:
        writer=csv.DictWriter(f,fieldnames=report[0].keys())
        writer.writeheader()
        writer.writerows(report)
    print(name,expected,"runs",sum(int(s["unique_valid"]) for s in report),"valid",
          sum(int(s["on_time"]) for s in report),"on time")
