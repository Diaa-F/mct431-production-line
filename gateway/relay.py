"""Fixed TCP forwarding for the discussion. The relay never terminates TLS."""
import asyncio
import ipaddress
import socket
import threading
import os
import subprocess


def only_time_wait(table, address, port):
    """Fail closed on any other TCP state or wildcard listener."""
    local = {f"{address}:{port}", f"0.0.0.0:{port}", f"[::]:{port}"}
    states = [row[3] for line in table.splitlines() if len(row := line.split()) >= 4
              and row[0] == "TCP" and row[1] in local]
    return bool(states) and set(states) == {"TIME_WAIT"}


async def listen(callback, address, port):
    try:
        return await asyncio.start_server(callback, address, port)
    except OSError as exc:
        if os.name != "nt" or exc.errno != 10048:
            raise
        out = await asyncio.to_thread(subprocess.check_output,
            [os.path.join(os.environ["SystemRoot"],"System32","netstat.exe"),"-ano","-p","tcp"],
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=2)
        if not only_time_wait(out.decode(errors="replace"),address,port):
            raise
        return await asyncio.start_server(callback,address,port,reuse_address=True)

PHONE = ipaddress.ip_network("172.20.10.0/28")
LAB = "192.168.137.1"

def phone_address():
    # Only use an address assigned to this computer. No remote probing.
    if os.environ.get("MCT431_DIRECT") == "1":
        return None
    try:
        return next((ip for ip in socket.gethostbyname_ex(socket.gethostname())[2]
                     if ipaddress.ip_address(ip) in PHONE), None)
    except OSError:
        return None

async def copy_stream(reader, writer):
    while True:
        data = await reader.read(16384)
        if not data:
            return
        writer.write(data)
        await writer.drain()

class DiscussionRelay:
    def __init__(self, host, ports=(5000,8883), log=print):
        self.host = host
        self.ports = ports
        self.log = log
        self.address = phone_address() if host == LAB else None
        self.peers = {}
        self.workers = set()
        self.stopped = threading.Event()
        self.started = threading.Event()
        self.thread = None
        self.failure = None

    def __enter__(self):
        if self.address:
            self.thread = threading.Thread(target=self.run,daemon=True)
            self.thread.start()
            if not self.started.wait(5) or self.failure:
                self.close()
                raise RuntimeError("Could not bind the iPhone relay") from self.failure
        return self

    def run(self):
        try:
            asyncio.run(self.serve())
        except Exception as exc:
            self.failure = exc
            self.log(f"Discussion relay stopped: {exc}")
        finally:
            self.started.set()

    def close(self):
        self.stopped.set()
        if self.thread:
            self.thread.join(timeout=3)

    def __exit__(self,*args):
        self.close()

    async def serve(self):
        from contextlib import AsyncExitStack
        async with AsyncExitStack() as stack:
            for port in self.ports:
                server = await listen(self.forward,self.address,port)
                await stack.enter_async_context(server)
                self.log(f"TLS pass-through {self.address}:{port} -> {self.host}:{port}")
            beacon = stack.enter_context(socket.socket(socket.AF_INET,socket.SOCK_DGRAM))
            beacon.setsockopt(socket.SOL_SOCKET,socket.SO_BROADCAST,1)
            beacon.bind((self.address,0))
            self.started.set()
            while not self.stopped.is_set():
                if not self.peers:
                    try:
                        beacon.sendto(b"MCT431 gateway 1",(str(PHONE.broadcast_address),43150))
                    except OSError:
                        pass # B can still use the last provisioned address.
                await asyncio.sleep(.8)

    async def forward(self,reader,writer):
        peer = writer.get_extra_info("peername")
        port = writer.get_extra_info("sockname")[1]
        if ipaddress.ip_address(peer[0]) not in PHONE or len(self.workers)>=6:
            writer.close()
            return
        self.workers.add(writer)
        upstream = None
        tasks = []
        key = None
        try:
            remote,upstream = await asyncio.wait_for(
                asyncio.open_connection(self.host,port,local_addr=(self.host,0)),5)
            key=upstream.get_extra_info("sockname")
            # Only a control connection gets a peer mapping. Install it before
            # forwarding the ClientHello. The gateway consumes it after mTLS.
            if port==5000:
                self.peers[key]=peer
            self.log(f"Relay {peer[0]}:{peer[1]} -> {self.address}:{port} -> {self.host}:{port}")
            tasks=[asyncio.create_task(copy_stream(reader,upstream)),
                   asyncio.create_task(copy_stream(remote,writer))]
            await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
        except (OSError,TimeoutError) as exc:
            self.log(f"Relay {port} connection ended: {exc}")
        finally:
            if key is not None:
                self.peers.pop(key,None)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
            self.workers.discard(writer)
            writer.close()
            if upstream:
                upstream.close()

