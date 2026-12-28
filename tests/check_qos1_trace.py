"""Index supplemental QoS 1 PUBLISH and PUBACK frames against raw ATR records."""
import csv
import re
import shutil
import subprocess
from verify_matrix import ROOT, OUT, read
from benchmark.atr import encode

run, = re.findall(r"^mqtt1 ([0-9a-f]{32}) ", (OUT/"qos1-run.log").read_text(), re.M)
folder = ROOT/"results/raw"/run
summary, = read(folder/"summary.csv")
cmd = [shutil.which("tshark") or "C:/Program Files/Wireshark/tshark.exe", "-n",
       "-r", str(OUT/"qos1.pcapng"), "-T","fields"]
for field in ("frame.number","ip.src","mqtt.msgtype","mqtt.topic","mqtt.qos","mqtt.msgid","mqtt.msg"):
    cmd.extend(["-e",field])
frames = subprocess.check_output(cmd,text=True).splitlines()
pubs,acks = {},{}
for line in frames:
    frame,source,kind,topic,qos,mid,data = line.split("\t")
    assert kind in ("","3","4"),kind
    if kind=="4":
        acks[source,mid]=int(frame)
    if topic in ("mct431/atr/request","mct431/atr/reply"):
        assert kind=="3" and qos=="1"
        pubs[topic.split("/")[-1],bytes.fromhex(data)]=(int(frame),mid,source)

records=read(folder/"records.csv")
assert len(records)==40 and len(pubs)==80
output=[]
for row in records:
    seq=int(row["seq"])
    data=encode(int(summary["test_id"]),seq,64)
    req,rid,gateway=pubs["request",data]
    reply,pid,station=pubs["reply",data]
    assert gateway=="192.168.137.1" and station=="192.168.137.139"
    req_ack=acks[station,rid]
    reply_ack=acks[gateway,pid]
    assert req < reply and req < req_ack and reply < reply_ack
    output.append([run,row["test_id"],seq,req,req_ack,reply,reply_ack,row["rtt_ms"]])
with (OUT/"qos1-frames.csv").open("w",newline="") as stream:
    writer=csv.writer(stream)
    writer.writerow(["run","test_id","seq","request","request_puback","reply","reply_puback","application_rtt_ms"])
    writer.writerows(output)
print(len(output),"matched QoS 1 pairs with both PUBACKs")

