"""Mock ESP32 B (Inspection Station) simulator for testing over TCP.
Connects to Gateway TCP server, receives jobs, and computes PASS/FAIL.
"""
import socket
import struct
import time
import threading

MSG_RULE_CONFIG = 0x01
MSG_RULE_ACK = 0x02
MSG_JOB_REQ = 0x10
MSG_JOB_ACCEPTED = 0x11
MSG_JOB_RESULT = 0x12
MSG_JOB_RESULT_ACK = 0x13

VERDICT_FAIL = 0x00
VERDICT_PASS = 0x01


def run_mock_esp32_b(host="127.0.0.1", port=5000):
    print(f"[Mock ESP32 B] Connecting to Gateway at {host}:{port}...")
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    while True:
        try:
            sock.connect((host, port))
            print("[Mock ESP32 B] Connected successfully!")
            break
        except ConnectionRefusedError:
            time.sleep(1)

    rule_N = 3
    rule_K = 0
    insp_delay_ms = 200

    buf = bytearray()
    try:
        while True:
            try:
                data = sock.recv(256)
            except (ConnectionAbortedError, ConnectionResetError, OSError):
                break
            if not data:
                break
            buf.extend(data)

            while len(buf) >= 2:
                (body_len,) = struct.unpack(">H", buf[:2])
                if len(buf) < 2 + body_len:
                    break
                packet = buf[2:2 + body_len]
                buf = buf[2 + body_len:]

                msg_type = packet[0]
                payload = packet[1:]

                if msg_type == MSG_RULE_CONFIG:
                    cmd_id, rule_N, rule_K, insp_delay_ms = struct.unpack(">IHHH", payload[:10])
                    print(f"[Mock ESP32 B] Configured: N={rule_N}, K={rule_K}, Delay={insp_delay_ms}ms")
                    token = payload[10:]
                    ack = struct.pack(">HBIB", 10, MSG_RULE_ACK, cmd_id, 0) + token
                    sock.sendall(ack)

                elif msg_type == MSG_JOB_REQ:
                    job_id, part_id = struct.unpack(">II", payload[:8])
                    print(f"[Mock ESP32 B] Received Job #{job_id} for Part #{part_id}")

                    assert payload[8:] == token
                    sock.sendall(struct.pack(">HB", 13, 0x14) + payload)
                    # Event 2: Immediate Acceptance
                    accepted_pkt = struct.pack(">HBIIB", 10, MSG_JOB_ACCEPTED, job_id, part_id, 0)
                    sock.sendall(accepted_pkt)

                    # Simulate inspection duration
                    time.sleep(insp_delay_ms / 1000.0)

                    # Event 3: Completion Result
                    verdict = VERDICT_FAIL if ((part_id + rule_K) % rule_N == 0) else VERDICT_PASS
                    verdict_str = "PASS" if verdict == VERDICT_PASS else "FAIL"
                    print(f"[Mock ESP32 B] Completed Job #{job_id} -> {verdict_str}")

                    result_pkt = struct.pack(">HBIIB", 10, MSG_JOB_RESULT, job_id, part_id, verdict)
                    sock.sendall(result_pkt)

                elif msg_type == MSG_JOB_RESULT_ACK:
                    (job_id,) = struct.unpack(">I", payload[:4])
                    print(f"[Mock ESP32 B] Gateway acknowledged result for Job #{job_id}")

    except KeyboardInterrupt:
        pass
    finally:
        sock.close()
        print("[Mock ESP32 B] Disconnected.")


if __name__ == "__main__":
    run_mock_esp32_b()
