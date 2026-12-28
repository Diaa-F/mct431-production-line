"""Recreate the frame index for the paired ESP capture using Wireshark tshark."""
import csv
import re
import struct
import subprocess
import shutil
from pathlib import Path

root = Path(__file__).resolve().parents[1]
folder = root / "captures/hardware"
log = (folder / "paired-run.log").read_text()
runs = dict(re.findall(r"^(\w+) ([0-9a-f]{32}) ", log, re.M))
cmd = [shutil.which("tshark") or "C:/Program Files/Wireshark/tshark.exe",
       "-n", "-r", str(folder / "paired.pcapng"), "-T", "fields"]
for field in ("frame.number","ip.src","tcp.srcport","tcp.dstport","udp.srcport","udp.dstport","tcp.payload","udp.payload"):
    cmd.extend(["-e",field])
frames = []
for line in subprocess.check_output(cmd, text=True).splitlines():
    num, src, ts, td, us, ud, tcp, udp = line.split("\t")
    frames.append((num, src, (ts,td,us,ud), bytes.fromhex((tcp or udp).replace(":",""))))

def match(port, outbound, needle, qos=None):
    source = "192.168.137.1" if outbound else "192.168.137.179"
    hits = []
    for num, src, ports, data in frames:
        if src == source and str(port) in ports and needle in data:
            if qos is not None:
                topic = b"mct431/atr/" + (b"request" if outbound else b"reply")
                offset = data.rfind(topic,0,data.index(needle))
                assert offset >= 4 and data[offset-4] & 0xf6 == 0x30 + 2*qos
            hits.append(num)
    return " ".join(hits)

def rows(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))

index = []
for row in rows(root/"results/production"/runs["Production"]/"batch.csv"):
    job, part, session = (int(row[k]) for k in ("job_id","part_id","session"))
    fields = [match(5000, t==16, struct.pack(">HBIII",13,t,job,part,session)) for t in (16,20)]
    fields += [match(5000,False,struct.pack(">HBIIB",10,t,job,part,v))
               for t,v in ((17,0),(18,row["verdict"]=="PASS"))]
    assert all(fields), fields
    index.append(["production",session,job,*fields,row["verdict"]])
assert len(index)==6
for proto, port in dict(serial=None,tcp=5100,udp=5101,mqtt0=1883,mqtt1=1883,modbus=502).items():
    path = root/"results/raw"/runs[proto]
    events = rows(path/"events.csv")
    sent = {r["seq"]:bytes.fromhex(r["atr_hex"]) for r in events if r["event"]=="send"}
    assert len(sent)==40 and sent=={r["seq"]:bytes.fromhex(r["atr_hex"]) for r in events if r["event"]=="valid"}
    if proto=="serial":
        stream = b"".join(bytes.fromhex(s.split()[2]) for s in (path/"serial.log").read_text().splitlines() if " RX " in s)
        records = [b.replace(b"\xdb\xdc",b"\xc0").replace(b"\xdb\xdd",b"\xdb") for b in stream.split(b"\xc0") if b]
        records = [r for r in records if r[0] != 0x70]  # Interleaved production heartbeat
        assert records==list(sent.values())
        print("serial",len(records))
        continue
    qos = int(proto[-1]) if port==1883 else None
    pairs = 0
    for seq, data in sent.items():
        tx, rx = (match(port,d,data,qos) for d in (True,False))
        pairs += bool(tx and rx)
        index.append([proto,int.from_bytes(data[:2],"big"),seq,tx,"","",rx,""])
    print(proto,pairs)
    assert pairs > 0
with (folder/"frames.csv").open("w",newline="") as f:
    writer = csv.writer(f)
    writer.writerow(["link","session_or_test","job_or_seq","request","receipt","acceptance","reply","verdict"])
    writer.writerows(index)

