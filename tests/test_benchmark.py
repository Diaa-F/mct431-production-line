"""Deterministic test vectors and synthetic timing checks. No sockets or boards."""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmark.atr import InvalidRecord, SIZES, encode, decode
from benchmark.runner import Case, FAULTS, Measurements, matrix
from gateway.serial_link import crc16_ccitt
from protocols.offline import Registers, adu, frame


class RecordTests(unittest.TestCase):
    def test_golden_vector(self):
        data = bytes.fromhex("1234 010203fe 0010 feff000102030405060708090a0b0c0d e762")
        self.assertEqual(encode(0x1234, 0x010203fe, 16), data)
        self.assertEqual(decode(data), (0x1234, 0x010203fe, 16))

    def test_rollover_and_sizes(self):
        for n in SIZES:
            for seq in (0, 255, 256, 499, 0xffffffff):
                data = encode(65535, seq, n)
                self.assertEqual(len(data), n+10)
                self.assertEqual(data[8:-2], bytes((seq+i)%256 for i in range(n)))
                self.assertEqual(crc16_ccitt(data[:-2]), int.from_bytes(data[-2:], "big"))
                self.assertEqual(decode(data), (65535, seq, n))

    def test_invalid_parameters(self):
        for args in [(-1,0,16), (65536,0,16), (0,-1,16), (1,2**32,16), (0,0,32), (0,True,16)]:
            with self.assertRaises(ValueError):
                encode(*args)

    def test_damage_and_forged_payload(self):
        good = encode(7, 9, 64)
        bad = good[:8] + bytes([good[8]^1]) + good[9:]
        with self.assertRaisesRegex(InvalidRecord, "crc"):
            decode(bad)
        with self.assertRaisesRegex(InvalidRecord, "payload"):
            decode(bad[:-2] + crc16_ccitt(bad[:-2]).to_bytes(2, "big"))
        for item in (b"", good[:7], good[:-1], good+b"x", good[:6]+b"xx"+good[8:]):
            with self.assertRaises(InvalidRecord):
                decode(item)

    def test_transport_headers(self):
        data = encode(7, 2, 16)
        self.assertEqual(frame(data), b"\x00\x1a"+data)
        self.assertEqual(adu(5, b"\x03\x00\x64\x00\x0d"), bytes.fromhex("00050000000601030064000d"))

    def test_modbus_invalidates_previous_result(self):
        def checked(data):
            try:
                decode(data)
                return data
            except InvalidRecord:
                return None
        regs = Registers(checked)
        read = struct.pack(">BHH", 3, 100, 13)
        write = struct.pack(">BHHB", 16, 0, 13, 26)
        data = encode(1, 0, 16)
        self.assertEqual(regs.apply(read), bytes([131, 2]))
        self.assertEqual(regs.apply(write+data), write[:5])
        self.assertEqual(regs.apply(read), bytes([3, 26])+data)
        self.assertEqual(regs.apply(write+data[:-1]+bytes([data[-1]^1])), bytes([144,3]))
        self.assertEqual(regs.apply(read), bytes([131, 2]))


class TimingTests(unittest.TestCase):
    def setUp(self):
        self.m = Measurements(Case(9, "udp", 16, 50, 1, count=3, deadline_ms=50))
        self.data = [encode(9, i, 16) for i in range(3)]
        for i, data in enumerate(self.data):
            self.m.request(i*20_000_000, i, data)

    def test_hand_calculated_metrics(self):
        for i, delay in enumerate((10,20,30)):
            self.m.reply(self.data[i], (i*20+delay)*1_000_000)
        s = self.m.summary()
        self.assertEqual((s["mean_ms"],s["median_ms"],s["p95_ms"],s["jitter_ms"]), (20,20,30,10))
        self.assertAlmostEqual(s["stddev_ms"], (200/3)**.5)
        self.assertAlmostEqual(s["goodput_Bps"], 48/.07)
        self.assertEqual((s["achieved_hz"],s["success_pct"]), (50,100))

    def test_order_duplicates_late_deadline_boundary(self):
        self.m.reply(self.data[1], 30_000_000)
        self.m.reply(self.data[0], 50_000_000)
        self.m.reply(self.data[0], 55_000_000)
        self.m.reply(self.data[2], 90_000_001)
        s = self.m.summary()
        self.assertEqual((s["out_of_order"],s["duplicate"],s["late"],s["on_time"]), (1,1,1,2))
        self.assertEqual(s["unique_valid"], 3)
        self.assertAlmostEqual(s["goodput_Bps"], 48/.090000001)

    def test_stale_and_all_lost(self):
        for data in (encode(8,0,16), encode(9,1,64), encode(9,10,16), b"broken"):
            self.m.reply(data, 60_000_000)
        s = self.m.summary()
        self.assertEqual((s["unmatched"],s["corrupted"],s["missing"]), (3,1,3))
        self.assertIsNone(s["mean_ms"])
        self.assertEqual(s["goodput_Bps"], 0)

    def test_recovery_ignores_pre_disconnect_reply(self):
        self.m.interrupted = 21_000_000
        self.m.reconnected = 38_000_000
        self.m.reply(self.data[1], 39_000_000)
        self.assertIsNone(self.m.recovered)
        self.m.reply(self.data[2], 62_000_000)
        self.assertAlmostEqual(self.m.summary()["recovery_s"], .041)

    def test_matrix(self):
        cases = list(matrix())
        self.assertEqual(len(cases), 108)
        self.assertEqual(sum(c.count for c in cases), 54_000)
        self.assertTrue(all(c.paced and c.fault=="normal" for c in cases))
        self.assertEqual(len({(c.protocol,c.rate,c.size,c.repetition) for c in cases}), 108)
        self.assertEqual(len(list(matrix(faults=FAULTS))), 432)


if __name__ == "__main__":
    unittest.main()
