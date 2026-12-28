"""Cross-check recovered job IDs, UART offsets and B verdicts against production CSVs."""
import csv
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from gateway.serial_link import SlipDecoder, crc16_ccitt

def verify(name):
    base=ROOT/"captures/hardware"/name
    log=base.with_suffix(".log").read_text()
    ip=re.search(r"connected from ([\d.]+):",log)[1]
    cmd=[shutil.which("tshark") or "C:/Program Files/Wireshark/tshark.exe",
         "-n","-r",str(base.with_suffix(".pcapng")),"-T","fields",
         "-e","frame.number","-e","ip.src","-e","tcp.payload"]
    frames=[]
    for line in subprocess.check_output(cmd,text=True).splitlines():
        num,src,payload=line.split("\t")
        if payload:
            frames.append((num,src==ip,bytes.fromhex(payload.replace(":",""))))
    def match(inbound,fmt,*args):
        key=struct.pack(">"+fmt,*args)
        return " ".join(n for n,direction,p in frames if inbound==direction and key in p)
    output=[]
    for kind,key,token in re.findall(r"^RUN (\w+) (\w{32}) (\d+)",log,re.M):
        assert f"VERIFIED {kind} {key} " in log
        path=ROOT/"results/production"/key
        with (path/"batch.csv").open(newline="") as stream:
            rows=list(csv.DictReader(stream))
        decoders={"RX":SlipDecoder(),"TX":SlipDecoder()}
        seen,config={},[]
        for n,line in enumerate((path/"serial.log").read_text().splitlines(),1):
            _,direction,data=line.split()
            for msg in decoders[direction].feed(bytes.fromhex(data)):
                if len(msg)<7 or crc16_ccitt(msg[:-2])!=int.from_bytes(msg[-2:],"big"):
                    continue
                if direction=="RX" and msg[0]==32 and len(msg)==19:
                    seen.setdefault(int.from_bytes(msg[5:9],"big"),[]).append(str(n))
                if direction=="TX" and msg[0]==16 and len(msg)==22:
                    config.append((n,int.from_bytes(msg[15:19],"big")))
        assert config and len(rows)==len(set(r["job_id"] for r in rows))==7
        for part,row in enumerate(rows,1):
            job=int(row["job_id"])
            assert part==int(row["part_id"]) and row["session"]==token
            assert row["verdict"]==("FAIL" if (part+1)%3==0 else "PASS")
            req,receipt=[match(t==20,"HBIII",13,t,job,part,int(token)) for t in (16,20)]
            accept=match(True,"HBII",10,17,job,part)
            result=match(True,"HBIIB",10,18,job,part,int(row["verdict"]=="PASS"))
            ack=match(False,"HBI",5,19,job)
            assert all([req,receipt,accept,result,ack]),(kind,part,req,receipt,accept,result,ack)
            output.append([kind,key,token,part,job," ".join(seen[part]),*config[-1],req,receipt,accept,result,ack,row["verdict"]])
        if kind=="committed":
            retry=output[-5]
            assert len(retry[11].split()) >= 2
            assert match(True,"HBIIB",10,17,int(retry[4]),3,1)
        print(kind,key,"offset",config[-1],"7 matched")
    assert output
    with base.with_suffix(".csv").open("w",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["case","run","session","part","job","serial_RX_line","restore_TX_line","offset",
                         "request","receipt","acceptance","verdict_frames","result_ack","verdict"])
        writer.writerows(output)

if __name__=="__main__":
    verify(sys.argv[1] if len(sys.argv)>1 else "recovery-04")
