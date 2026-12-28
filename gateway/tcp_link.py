"""TCP Link handler for ESP32 B (Inspection Station).
Runs a TCP Server on the Gateway, handling length-prefixed framing.
"""
from __future__ import annotations

import ssl
if __package__:
    from .relay import DiscussionRelay
else:
    from relay import DiscussionRelay
from pathlib import Path
import select
import socket
import struct
import threading
import time
from typing import Callable, Optional

# Message Types
MSG_RULE_CONFIG = 0x01
MSG_RULE_ACK = 0x02
MSG_JOB_RECEIVED = 0x14
MSG_JOB_REQ = 0x10
MSG_JOB_ACCEPTED = 0x11
MSG_JOB_RESULT = 0x12
MSG_JOB_RESULT_ACK = 0x13
MSG_HEARTBEAT = 0x70

STATUS_OK = 0x00
STATUS_DUPLICATE = 0x01
STATUS_REJECTED = 0x02

VERDICT_FAIL = 0x00
VERDICT_PASS = 0x01


def station_context():
    folder = Path(__file__).resolve().parents[1] / "config"
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(folder/"cert.local.pem", folder/"key.local.pem")
    ctx.load_verify_locations(cafile=str(folder/"ca.local.pem"))
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


class TCPLink:
    def __init__(self, host: str = "0.0.0.0", port: int = 5000):
        self.relay = None
        self.via_phone = False
        self.on_mode = None
        self.secure = True
        self.radio = "Unknown"
        self.timer_wake = None
        self.power = "Offline"
        self.slot = ""
        self.on_sensor = None
        self.host = host
        self.session = 0
        self.port = port
        self.server_sock: Optional[socket.socket] = None
        self.client_sock: Optional[socket.socket] = None
        self.client_addr: Optional[tuple] = None
        self.running = False
        self.thread: Optional[threading.Thread] = None
        self.lock = threading.RLock()
        self.rule_ack_event = threading.Event()
        self.last_rule_ack: Optional[tuple[int, int]] = None

        # Callbacks for 3 Distinct Events
        self.on_delivery: Optional[Callable[[int, int], None]] = None        # (job_id, part_id)
        self.on_acceptance: Optional[Callable[[int, int, int], None]] = None # (job_id, part_id, status)
        self.on_completion: Optional[Callable[[int, int, str], None]] = None # (job_id, part_id, "PASS"|"FAIL")
        self.on_heartbeat: Optional[Callable[[int, int], None]] = None       # (uptime_s, inspected_count)
        self.on_log: Optional[Callable[[str], None]] = None
        self.on_connection_change: Optional[Callable[[bool], None]] = None

    def log(self, msg: str):
        if self.on_log:
            self.on_log(f"[ESP32-B TCP] {msg}")

    def start(self):
        self.context = station_context() if self.secure else None
        self.running = True
        self.server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server_sock.bind((self.host, self.port))
        self.server_sock.listen(1)
        if self.secure and self.port == 5000:
            self.relay = DiscussionRelay(self.host,log=self.log)
            self.relay.__enter__()
        self.thread = threading.Thread(target=self._server_loop, daemon=True)
        self.thread.start()
        self.log(f"Listening for ESP32 B on {self.host}:{self.port}")

    def stop(self):
        self.running = False
        with self.lock:
            if self.client_sock:
                try:
                    self.client_sock.close()
                except Exception:
                    pass
                self.client_sock = None
        if self.server_sock:
            try:
                self.server_sock.close()
            except Exception:
                pass
            self.server_sock = None
        if self.relay:
            self.relay.close()
        self.log("TCP server stopped")

    @property
    def is_connected(self) -> bool:
        return self.client_sock is not None

    def send_packet(self, msg_type: int, payload: bytes = b"") -> bool:
        with self.lock:
            if not self.client_sock:
                return False
            total_len = 1 + len(payload)
            wire = struct.pack(">HB", total_len, msg_type) + payload
            try:
                self.client_sock.sendall(wire)
                return True
            except Exception as e:
                self.log(f"Send error: {e}")
                self._disconnect_client()
                return False

    def send_rule_config(
        self,
        cmd_id: int,
        N: int,
        K: int,
        delay_ms: int,
        timeout: float = 1.0,
        retries: int = 3,
    ) -> bool:
        payload = struct.pack(">IHHHI", cmd_id, N, K, delay_ms, self.session)
        for attempt in range(retries + 1):
            self.rule_ack_event.clear()
            self.last_rule_ack = None
            if not self.send_packet(MSG_RULE_CONFIG, payload):
                return False
            self.log(f"Config sent: N={N}, K={K}, Delay={delay_ms}ms (cmd_id={cmd_id})")
            if self.rule_ack_event.wait(timeout):
                ack_id, status = self.last_rule_ack or (-1, STATUS_REJECTED)
                if ack_id == cmd_id and status in (STATUS_OK, STATUS_DUPLICATE):
                    return True
                if ack_id == cmd_id:
                    self.log(f"Config rejected by ESP32 B (cmd_id={cmd_id}, status={status})")
                    return False
            if attempt < retries:
                self.log(f"Config ACK timeout; retry {attempt + 1}/{retries} (cmd_id={cmd_id})")
        return False

    def send_job_req(self, job_id: int, part_id: int) -> bool:
        return self.send_packet(MSG_JOB_REQ, struct.pack(">III", job_id, part_id, self.session))

    def send_job_result_ack(self, job_id: int) -> bool:
        return self.send_packet(MSG_JOB_RESULT_ACK, struct.pack(">I", job_id))

    def _disconnect_client(self):
        if self.client_sock:
            try:
                self.client_sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.client_sock.close()
            self.client_sock = None
            self.radio = "Unknown"
            self.timer_wake = None
            self.power = "Offline"
            self.slot = ""
            self.log("ESP32 B disconnected")
            if self.on_connection_change:
                self.on_connection_change(False)

    def _server_loop(self):
        while self.running and self.server_sock:
            try:
                readable, _, _ = select.select([self.server_sock], [], [], 0.5)
                if not readable:
                    continue
                sock, addr = self.server_sock.accept()
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.settimeout(7.0)
                if self.context:
                    sock = self.context.wrap_socket(sock, server_side=True)
                    self.log(f"Mutual TLS established ({sock.version()})")
                peer = self.relay.peers.get(addr) if self.relay else None
                self.via_phone = peer is not None
                if peer:
                    addr = peer
                self.power = "Starting"
                self.log(f"ESP32 B connected from {addr[0]}:{addr[1]}")
                with self.lock:
                    self.client_sock = sock
                    self.client_addr = addr
                if self.on_connection_change:
                    self.on_connection_change(True)

                self._read_client(sock)
            except Exception as e:
                if self.running:
                    self.log(f"Server loop error: {e}")
                    time.sleep(0.5)

    def _read_client(self, sock: socket.socket):
        buf = bytearray()
        while self.running and self.client_sock == sock:
            try:
                if self.secure:
                    with self.lock:
                        pending = sock.pending()
                    if not pending and not select.select([sock], [], [], 7)[0]:
                        break
                    with self.lock:
                        data = sock.recv(512)
                else:
                    data = sock.recv(512)
                if not data:
                    break
                buf.extend(data)

                while len(buf) >= 2:
                    (body_len,) = struct.unpack(">H", buf[:2])
                    if body_len < 1 or body_len > 4096:
                        self.log(f"Invalid TCP frame length: {body_len}; disconnecting client")
                        self._disconnect_client()
                        return
                    total_packet_len = 2 + body_len
                    if len(buf) < total_packet_len:
                        break  # Wait for full packet

                    packet_data = buf[2:total_packet_len]
                    buf = buf[total_packet_len:]

                    msg_type = packet_data[0]
                    payload = packet_data[1:]
                    self._handle_message(msg_type, payload)

            except Exception as e:
                if self.client_sock == sock and self.running:
                    self.log(f"Client read error: {e}")
                break

        if self.client_sock == sock:
            self._disconnect_client()

    def _handle_message(self, msg_type: int, payload: bytes):
        if msg_type == 0x64 and payload in (b"ota_0", b"ota_1"):
            self.slot = payload.decode()
        elif msg_type == 0x66 and len(payload)==1:
            self.power = "Sensor fault" if payload[0] else "Active"
            if self.on_sensor:
                self.on_sensor(bool(payload[0]))
        elif msg_type == 0x31 and len(payload) == 2 and self.on_mode:
            self.on_mode(int.from_bytes(payload, "big"))
        elif msg_type == MSG_RULE_ACK:
            if self.power == "Idle":
                self.power = "Active"
            if len(payload) == 9 and int.from_bytes(payload[5:], "big") == self.session:
                (cmd_id, status) = struct.unpack(">IB", payload[:5])
                self.last_rule_ack = (cmd_id, status)
                self.rule_ack_event.set()
                self.log(f"Rule ACK received: cmd_id={cmd_id}, status={status}")

        elif msg_type == MSG_JOB_RECEIVED and len(payload) == 12:
            job_id, part_id, token = struct.unpack(">III", payload)
            if token == self.session and self.on_delivery:
                self.on_delivery(job_id, part_id)

        elif msg_type == MSG_JOB_ACCEPTED:
            # Event 2: Acceptance
            if len(payload) == 9:
                job_id, part_id, status = struct.unpack(">IIB", payload[:9])
                if self.on_acceptance:
                    self.on_acceptance(job_id, part_id, status)

        elif msg_type == MSG_JOB_RESULT:
            # Event 3: Completion
            if len(payload) == 9:
                job_id, part_id, verdict_byte = struct.unpack(">IIB", payload[:9])
                if verdict_byte not in (VERDICT_FAIL, VERDICT_PASS):
                    self.log(f"Invalid verdict {verdict_byte} for job_id={job_id}")
                    return
                verdict_str = "PASS" if verdict_byte == VERDICT_PASS else "FAIL"
                if self.on_completion:
                    self.on_completion(job_id, part_id, verdict_str)

        elif msg_type == MSG_HEARTBEAT:
            if len(payload) >= 8:
                if len(payload)==11:
                    self.radio = {0:"NONE", 1:"MIN_MODEM", 2:"MAX_MODEM"}.get(payload[9], "Unknown")
                    self.timer_wake = bool(payload[10])
                if len(payload) in (9, 11):
                    self.power = {0:"Active",1:"Idle",2:"Sensor fault"}.get(payload[8],"Unknown")
                    if payload[8]==2 and self.on_sensor:
                        self.on_sensor(True)
                        return
                uptime_s, inspected = struct.unpack(">II", payload[:8])
                if self.on_heartbeat:
                    self.on_heartbeat(uptime_s, inspected)
