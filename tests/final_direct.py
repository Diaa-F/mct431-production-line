"""Exercise station B on the direct link or through a separate TLS passthrough."""
import argparse
import time
from hardware_smoke import Gateway, wait_for


def exercise(host, port):
    g = Gateway(serial_port=port, host=host, queue_capacity=3)
    import threading,struct
    link=g.tcp_link
    write,consume=link.send_packet,link._handle_message
    lock=threading.Lock()
    def trace(direction,t,payload):
        frame=struct.pack(">HB",len(payload)+1,t)+payload
        with lock,open("captures/hardware/final-frames.csv","a") as f:
            print(time.time_ns(),direction,f"{t:02x}",frame.hex(),sep=",",file=f)
    def send(t,payload=b""):
        trace("TX",t,payload)
        return write(t,payload)
    def receive(t,payload):
        trace("RX",t,payload)
        return consume(t,payload)
    link.send_packet=send
    link._handle_message=receive
    with open("captures/hardware/final-frames.csv","w") as f:print("unix_ns,direction,type,wire_hex",file=f)
    g.start()
    try:
        wait_for(g._ready, 55, "Stations not ready")
        link = g.tcp_link
        assert link.client_sock.getpeercert() and link.slot in ("ota_0","ota_1")
        print("Authenticated",link.client_addr,link.client_sock.version(),link.slot,flush=True)
        wait_for(lambda: link.power=="Idle",40,"Missing idle heartbeat")
        print("Idle verified", flush=True)
        assert g.start_batch(1, 12, 500, 350, 3, 1)
        wait_for(lambda: g.inspected_count>=2,8,"Missing results")
        assert link.send_packet(0x65,bytes([4]))
        wait_for(lambda: g.recover_state and link.power=="Sensor fault",3,"Fault not held")
        before=g.inspected_count
        time.sleep(2)
        assert g.inspected_count==before
        print("Sensor hold", before, flush=True)
        wait_for(lambda:g.inspected_count>=5,18,"No recovery after sensor clear")
        with link.lock:
            link._disconnect_client()
        wait_for(lambda:g.state=="IDLE",40,"Network recovery failed")
        assert [j["part_id"] for j in g.job_history]==list(range(1,13))
        assert (g.accepted_count,g.rejected_count)==(8,4)
        print("PASS sensor and link recovery",g.run_dir,flush=True)
    finally:
        g.stop()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--host",default="192.168.137.1")
    parser.add_argument("--port",default="COM3")
    args=parser.parse_args()
    exercise(args.host,args.port)

