"""Read-only unit checks for framing, validation, queue safety, and deduplication."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gateway"))

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gateway.gateway import Gateway, STATE_FAULT, STATE_RUNNING
from serial_link import SlipDecoder, crc16_ccitt, slip_encode


def test_crc_known_vector():
    assert crc16_ccitt(b"123456789") == 0x29B1


def test_slip_round_trip_special_bytes():
    payload = bytes([0x01, 0xC0, 0x02, 0xDB, 0x03])
    decoder = SlipDecoder()
    decoded = decoder.feed(slip_encode(payload))
    assert decoded == [payload]


def test_invalid_command_id_is_rejected():
    gateway = Gateway(serial_port=None, tcp_port=0, queue_capacity=2)
    assert not gateway.start_batch(
        command_id=0, target=1, cycle_ms=100, insp_ms=100, N=3, K=0
    )


def test_duplicate_part_is_counted_once():
    gateway = Gateway(serial_port=None, tcp_port=0, queue_capacity=2)
    gateway.state = STATE_RUNNING
    gateway.target_count = 2
    gateway._on_part_produced(1, 100)
    gateway._on_part_produced(1, 100)
    assert gateway.produced_count == 1
    assert list(gateway.inspection_queue) == [1]


def test_queue_overflow_enters_fault_without_dropping_accepted_parts():
    gateway = Gateway(serial_port=None, tcp_port=0, queue_capacity=2)
    gateway.state = STATE_RUNNING
    gateway.target_count = 3
    gateway._on_part_produced(1, 100)
    gateway._on_part_produced(2, 200)
    gateway._on_part_produced(3, 300)
    assert gateway.state == STATE_FAULT
    assert gateway.produced_count == 2
    assert list(gateway.inspection_queue) == [1, 2]


def run_all():
    tests = [
        test_crc_known_vector,
        test_slip_round_trip_special_bytes,
        test_invalid_command_id_is_rejected,
        test_duplicate_part_is_counted_once,
        test_queue_overflow_enters_fault_without_dropping_accepted_parts,
    ]
    for test in tests:
        test()
        print(f"PASS: {test.__name__}")
    print(f"All {len(tests)} protocol unit tests passed.")


if __name__ == "__main__":
    run_all()

