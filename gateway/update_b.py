"""Run instead of the production server, after completing the batch."""
import argparse
from pathlib import Path
import socket
import struct
from tcp_link import station_context
from relay import DiscussionRelay


def get(sock, n):
    data = bytearray()
    while len(data)<n:
        part = sock.recv(n-len(data))
        if not part:
            raise ConnectionError("Station disconnected")
        data.extend(part)
    return bytes(data)


def receive(sock, expected):
    while True:
        size = int.from_bytes(get(sock,2),"big")
        if not 1<=size<=512:
            raise ValueError("Invalid message size")
        packet = get(sock,size)
        if packet[0]==expected:
            return packet[1:]
        if packet[0]!=0x70:
            raise ValueError("Unexpected station message")


def send(sock, kind, data):
    sock.sendall(struct.pack(">HB",len(data)+1,kind)+data)
    if receive(sock,0x63)!=b"\0":
        raise RuntimeError("Station rejected update")


def connect(listener, ctx):
    client, addr=listener.accept()
    client.settimeout(15)
    client.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
    sock=ctx.wrap_socket(client,server_side=True)
    slot=receive(sock,0x64)
    print(addr[0],sock.version(),slot.decode(),flush=True)
    return sock,slot


def run(host, image):
    data = image.read_bytes()
    if not 288<len(data)<=0x1e0000 or data[0]!=0xe9 or data[80:112].split(b"\0")[0]!=b"esp32_b_inspection":
        raise ValueError("Expected the inspection ESP-IDF application binary")
    ctx=station_context()
    with socket.socket() as listener, DiscussionRelay(host,ports=(5000,)) as relay:
        listener.bind((host,5000))
        listener.listen(1)
        listener.settimeout(60)
        sock,old=connect(listener,ctx)
        with sock:
            send(sock,0x60,struct.pack(">I",len(data)))
            for offset in range(0,len(data),1024):
                send(sock,0x61,data[offset:offset+1024])
                if offset%131072==0:
                    print(offset,len(data),flush=True)
            send(sock,0x62,b"")
        sock,new=connect(listener,ctx)
        with sock:
            if {old,new}!={b"ota_0",b"ota_1"} or len(receive(sock,0x70)) not in (9,11):
                raise RuntimeError("Reboot verification failed")
            print("Verified slot change and authenticated heartbeat",len(data))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("image",type=Path)
    parser.add_argument("--host",default="192.168.137.1")
    args=parser.parse_args()
    run(args.host,args.image)


