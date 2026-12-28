"""Physical production recovery with a filtered Wireshark trace. Stop the dashboard first."""
import argparse
import re
import serial
import socket
import threading
import subprocess
import time
from pathlib import Path
from hardware_smoke import Gateway, wait_for

root = Path(__file__).resolve().parents[1]
def reset(port):
    port.dtr=False
    port.rts=True
    time.sleep(.15)
    port.rts=False

def exercise(args):
    g=Gateway(serial_port="COM3",host="192.168.137.1",queue_capacity=3)
    capture=None
    prefix=root/"captures/hardware"/args.name
    assert not prefix.with_suffix(".pcapng").exists()
    g.start()
    try:
        wait_for(g._ready,40,"Waiting for both ESPs")
        ip=g.tcp_link.client_addr[0]
        path=prefix.with_suffix(".pcapng")
        capture=subprocess.Popen(["C:/Program Files/Wireshark/dumpcap.exe","-q","-i",args.interface,
            "-f",f"host {ip} and host 192.168.137.1 and tcp port 5000","-a","duration:95","-w",str(path)])
        wait_for(lambda:path.exists() or capture.poll() is not None,120,"Capture startup timeout")
        assert capture.poll() is None
        time.sleep(.7)
        for cmd,kind in enumerate(args.cases,1):
            wait_for(g._ready,30,"Stale link")
            assert g.start_batch(cmd,7,180,900,3,1)
            print("RUN",kind,g.run_dir.name,g.session,flush=True)
            def third_job_accepted():
                with g.lock:
                    return (g.inspected_count==2 and g.active_job and
                            g.active_job["part_id"]==3 and g.active_job["acceptance"])
            wait_for(third_job_accepted,10,"Third job")
            with g.lock:
                before=g.session
                job=g.active_job["job_id"]
                assert g.recovery_count==0
            if kind=="paused":
                assert g.pause_batch(100+cmd)
            g.add_log(f"TEST {kind} interruption during accepted job {job}")
            if kind=="committed":
                # Withhold the application callback after B has durably committed.
                got_result = threading.Event()
                original = g.tcp_link.on_completion
                def withhold(j,p,v):
                    if j == job:
                        got_result.set()
                    else:
                        original(j,p,v)
                g.tcp_link.on_completion=withhold
                try:
                    assert got_result.wait(3)
                    with serial.Serial("COM4",115200,timeout=.3) as port:
                        reset(port)
                    if g.tcp_link.is_connected:
                        g.tcp_link.client_sock.shutdown(socket.SHUT_RDWR)
                finally:
                    g.tcp_link.on_completion=original
            elif kind=="A":
                reset(g.serial_link.ser)
            elif kind=="B":
                with serial.Serial("COM4",115200,timeout=.3) as port:
                    reset(port)
            elif kind=="port":
                with g.lock:
                    g.serial_link.close()
                    g.next_open=time.monotonic()+3
            else:
                g.tcp_link.client_sock.shutdown(socket.SHUT_RDWR)
            wait_for(lambda:g.recovery_count>0,32,"Checkpoint recovery failed")
            if kind=="paused":
                time.sleep(1.3)
                assert g.state=="PAUSED" and g.inspected_count==3
                assert g.resume_batch(200+cmd)
            wait_for(lambda:g.state=="IDLE",18,"Batch not complete")
            with g.lock:
                assert g.recovery_count==1 and g.session==before and g.inspected_count==g.produced_count==len(g.job_history)==7
                assert g.job_history[2]["job_id"]==job
                assert [j["part_id"] for j in g.job_history]==list(range(1,8))
                assert len({j["job_id"] for j in g.job_history})==7
                assert all(j["verdict"]==("FAIL" if (j["part_id"]+1)%3==0 else "PASS") for j in g.job_history)
                print("VERIFIED",kind,g.run_dir.name,g.recovery_count,g.accepted_count,g.rejected_count,flush=True)
    finally:
        if g.state!="IDLE":
            g.stop_batch(900)
        g.stop()
        if capture:
            assert capture.wait(timeout=105)==0

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("name")
    parser.add_argument("interface")
    parser.add_argument("cases",nargs="+",choices=["A","B","port","paused","tcp","committed"])
    args=parser.parse_args()
    assert re.fullmatch(r"recovery-[0-9]+",args.name)
    exercise(args)
