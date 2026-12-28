"""Offline checks for the operator's live measurements and archive."""
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmark.hardware import Hardware
from benchmark.history import artifact
from benchmark.runner import Case, Measurements
from benchmark.atr import encode


class ResultTests(unittest.TestCase):
    def test_live_samples_and_counters(self):
        gateway = Mock()
        hardware = Hardware(gateway, None)
        m = Measurements(Case(7, "modbus", 16, 10, 1))
        for i in range(100):
            data = encode(7, i, 16)
            m.request(i * 100000000, i, data)
            m.reply(data, i * 100000000 + 12345678)
        link = SimpleNamespace(writes=100, reads=99)
        hardware.progress(m, 100, link)
        state = gateway.benchmark
        self.assertEqual(state["sample_ids"], list(range(40, 100)))
        self.assertEqual(state["samples"], [12.345678] * 60)
        self.assertEqual(state["stats"]["modbus_reads"], 99)
        self.assertEqual(m.reads, 0)
        gateway.add_log.assert_called_once()
        m.reads = 100
        hardware.progress(m, 500, link)
        self.assertEqual(gateway.benchmark["stats"]["modbus_reads"], 100)

    def test_reject_unsafe_exports(self):
        for ident, kind in [("../config", "events"), ("a"*32, "../test"), ("a"*32, "plan")]:
            self.assertIsNone(artifact(ident, kind))


if __name__ == "__main__":
    unittest.main()

