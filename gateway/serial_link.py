"""Serial Link handler for ESP32 A (Production Station).
Implements SLIP RFC 1055 framing and CRC-16/CCITT-FALSE.
"""
from __future__ import annotations

import struct
import threading
import time
from typing import Callable, Optional

try:
    import serial
except ImportError:
    serial = None

# Frame Types
FT_ACK = 0x02
FT_CMD_CONFIG = 0x10
FT_CMD_START = 0x11
FT_CMD_PAUSE = 0x12
FT_CMD_RESUME = 0x13
FT_CMD_STOP = 0x14
FT_PART_PRODUCED = 0x20
FT_PART_ACK = 0x21
FT_HEARTBEAT = 0x70

ACK_EXECUTED = 0x00
ACK_DUPLICATE = 0x01
ACK_REJECTED = 0x02

# SLIP bytes
END, ESC, ESC_END, ESC_ESC = 0xC0, 0xDB, 0xDC, 0xDD


def crc16_ccitt(data: bytes, crc: int = 0xFFFF) -> int:
    """CRC-16/CCITT-FALSE. Matches firmware crc16.c."""
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def slip_encode(packet: bytes) -> bytes:
    out = bytearray([END])
    for b in packet:
        if b == END:
            out.extend([ESC, ESC_END])
        elif b == ESC:
            out.extend([ESC, ESC_ESC])
        else:
            out.append(b)
    out.append(END)
    return bytes(out)


class SlipDecoder:
    def __init__(self, max_len: int = 1024):
        self.max_len = max_len
        self.buf = bytearray()
        self.in_escape = False
        self.bad = False

    def feed(self, data: bytes) -> list[bytes]:
        packets = []
        for b in data:
            if b == END:
                if not self.bad and not self.in_escape and self.buf:
                    packets.append(bytes(self.buf))
                self.buf.clear()
                self.in_escape = False
                self.bad = False
                continue
            if self.bad:
                continue
            if self.in_escape:
                self.in_escape = False
                if b == ESC_END:
                    b = END
                elif b == ESC_ESC:
                    b = ESC
                else:
                    self.bad = True
                    continue
            elif b == ESC:
                self.in_escape = True
                continue
            if len(self.buf) >= self.max_len:
                self.bad = True
                continue
            self.buf.append(b)
        return packets


class SerialLink:
    def __init__(self, port: Optional[str] = None, baud: int = 115200):
        self.on_atr = None
        self.port_name = port
        self.baud = baud
        self.ser: Optional[serial.Serial] = None
        self.decoder = SlipDecoder()
        self.synchronized = False
        self.seq = 0
        self.session = 0
        self.trace = None
        self.waiting = None
        self.running = False
        self.thread: Optional[threading.Thread] = None
        self.tx_lock = threading.Lock()

        # Callbacks
        self.on_part_produced: Optional[Callable[..., None]] = None
        self.on_heartbeat: Optional[Callable[..., None]] = None
        self.on_log: Optional[Callable[[str], None]] = None

        self.last_ack: Optional[tuple[int, int]] = None  # (seq, status)
        self.ack_event = threading.Event()

    def log(self, msg: str):
        if self.on_log:
            self.on_log(f"[ESP32-A Serial] {msg}")

    def open(self, port: Optional[str] = None):
        if port:
            self.port_name = port
        if not self.port_name:
            self.log("No port specified. Running in disconnected mode.")
            return

        if serial is None:
            self.log("pyserial is not installed! Run: python -m pip install pyserial")
            return

        self.synchronized = False
        self.decoder = SlipDecoder()
        self.ser = serial.Serial(self.port_name, self.baud, timeout=0.05)
        self.ser.dtr = False
        self.ser.rts = False
        self.running = True
        self.thread = threading.Thread(target=self._rx_loop, daemon=True)
        self.thread.start()
        self.log(f"Connected to ESP32 A on {self.port_name} @ {self.baud} baud")

    def close(self):
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=1.0)
        if self.ser and self.ser.is_open:
            self.ser.close()
        self.log("Serial port closed")

    def _next_seq(self) -> int:
        self.seq = (self.seq + 1) & 0xFFFF
        return self.seq

    def send_frame(
        self,
        ftype: int,
        payload: bytes = b"",
        wait_ack: bool = False,
        timeout: float = 0.5,
        retries: int = 3,
        command_id: Optional[int] = None,
    ) -> bool:
        if not self.ser or not self.ser.is_open:
            return False

        seq = self._next_seq() if command_id is None else (command_id & 0xFFFF)
        if wait_ack:
            payload = struct.pack(">I", self.session) + payload
        body = struct.pack(">BHH", ftype, seq, len(payload)) + payload
        crc = crc16_ccitt(body)
        raw_frame = body + struct.pack(">H", crc)
        wire_bytes = slip_encode(raw_frame)

        with self.tx_lock:
            attempts = retries + 1 if wait_ack else 1
            for attempt in range(attempts):
                if wait_ack:
                    self.waiting = (seq, ftype, self.session)
                    self.ack_event.clear()
                    self.last_ack = None

                try:
                    if self.trace:
                        self.trace("TX", wire_bytes)
                    self.ser.write(wire_bytes)
                    self.ser.flush()
                except Exception as exc:
                    self.log(f"Write error: {exc}")
                    return False

                if not wait_ack:
                    return True

                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    remaining = deadline - time.monotonic()
                    if not self.ack_event.wait(max(0.0, remaining)):
                        break
                    ack_seq, ack_status = self.last_ack or (-1, -1)
                    if ack_seq == seq:
                        return ack_status in (ACK_EXECUTED, ACK_DUPLICATE)
                    # A stale ACK must not complete the current command.
                    self.ack_event.clear()

                if attempt < attempts - 1:
                    self.log(
                        f"Command 0x{ftype:02X} id={seq} timed out; "
                        f"retry {attempt + 1}/{retries}"
                    )
            return False

    def send_config(self, command_id: int, target_count: int, cycle_ms: int) -> bool:
        payload = struct.pack(">IH", target_count, cycle_ms)
        return self.send_frame(FT_CMD_CONFIG, payload, wait_ack=True, command_id=command_id)

    def restore(self, command_id, target, cycle, offset, full):
        body = struct.pack(">IHIB", target, cycle, offset, int(full))
        return self.send_frame(FT_CMD_CONFIG, body, wait_ack=True, command_id=command_id)

    def send_start(self, command_id: int) -> bool:
        return self.send_frame(FT_CMD_START, wait_ack=True, command_id=command_id)

    def send_pause(self, command_id: int) -> bool:
        return self.send_frame(FT_CMD_PAUSE, wait_ack=True, command_id=command_id)

    def send_resume(self, command_id: int) -> bool:
        return self.send_frame(FT_CMD_RESUME, wait_ack=True, command_id=command_id)

    def send_stop(self, command_id: int) -> bool:
        return self.send_frame(FT_CMD_STOP, wait_ack=True, command_id=command_id)

    def send_part_ack(self, part_id: int, queue_full: bool):
        status = 0x01 if queue_full else 0x00
        payload = struct.pack(">IBI", part_id, status, self.session)
        self.send_frame(FT_PART_ACK, payload, wait_ack=False)

    def _rx_loop(self):
        while self.running and self.ser and self.ser.is_open:
            try:
                data = self.ser.read(self.ser.in_waiting or 1)
                if not data:
                    continue
                if self.trace:
                    self.trace("RX", data)
                # UART0 can emit unframed ROM boot text before the first SLIP boundary.
                if not self.synchronized:
                    start = data.find(bytes([END]))
                    if start < 0:
                        continue
                    data = data[start:]
                    self.synchronized = True
                for packet in self.decoder.feed(data):
                    self._handle_packet(packet)
            except Exception as e:
                self.running = False
                self.log(f"Read error: {e}")
                break

    def _handle_packet(self, raw: bytes):
        if raw and raw[0] & 128 and self.on_atr:
            self.on_atr(raw)
            return
        if len(raw) < 7:  # type(1) + seq(2) + len(2) + crc(2)
            return
        body = raw[:-2]
        (rx_crc,) = struct.unpack(">H", raw[-2:])
        if crc16_ccitt(body) != rx_crc:
            self.log("CRC error on received serial frame")
            return

        ftype, seq, length = struct.unpack(">BHH", body[:5])
        payload = body[5:]
        if len(payload) != length:
            self.log("Length mismatch on received serial frame")
            return

        if ftype == FT_ACK:
            if length != 6:
                return
            status, command, token = struct.unpack(">BBI", payload)
            if self.waiting != (seq, command, token):
                return
            self.last_ack = (seq, status)
            self.ack_event.set()

        elif ftype == FT_PART_PRODUCED:
            if length == 12 and int.from_bytes(payload[8:], "big") == self.session:
                part_id, timestamp_ms = struct.unpack(">II", payload[:8])
                if self.on_part_produced:
                    self.on_part_produced(part_id, timestamp_ms, self.session)

        elif ftype == FT_HEARTBEAT:
            if len(payload) >= 5:
                state = payload[0]
                (produced,) = struct.unpack(">I", payload[1:5])
                if self.on_heartbeat:
                    self.on_heartbeat(state, produced)
