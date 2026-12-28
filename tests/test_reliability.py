"""Production regression checks. No device, broker or network required."""
import csv
import io
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gateway"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gateway.gateway import Gateway
from serial_link import SerialLink, SlipDecoder, crc16_ccitt
from tcp_link import TCPLink


class Reliability(unittest.TestCase):
    def setUp(self):
        (ROOT / ".local").mkdir(exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=ROOT / ".local")
        self.addCleanup(folder.cleanup)
        self.g = Gateway(results_root=folder.name)
        self.g.tcp_link = Mock(is_connected=True)
        self.assertTrue(self.g.start_batch(1, 1, 100, 60000, 3, 1))
        self.job()

    def job(self):
        g = self.g
        g._on_part_produced(1, 0, g.session)
        g.inspection_queue.popleft()
        g.active_job = dict(job_id=42, part_id=1, deadline=time.monotonic()+1,
                            retries=0, delivery=False, acceptance=False, batch_id=g.batch_id)

    def accepted(self):
        self.g._on_tcp_delivery(42, 1)
        self.g._on_tcp_acceptance(42, 1, 0)

    def test_late_final_result_cannot_clear_fault(self):
        self.accepted()
        self.g.trigger_fault("timeout")
        self.g._on_tcp_completion(42, 1, "PASS")
        self.assertEqual((self.g.state, self.g.inspected_count), ("FAULT", 0))
        self.assertFalse(self.g.start_batch(2, 1, 100, 100, 2, 0))
        self.assertTrue(self.g.stop_batch(3))
        self.assertEqual(self.g.state, "IDLE")

    def test_long_inspection_and_expiry(self):
        self.accepted()
        deadline = self.g.active_job["deadline"]
        self.assertGreater(deadline - time.monotonic(), 61)
        self.g._check_timeout(time.monotonic()+30)
        self.g.tcp_link.send_job_req.assert_not_called()
        self.g.active_job["deadline"] = time.monotonic()-1
        self.g._on_tcp_completion(42, 1, "FAIL")
        self.assertEqual((self.g.state, self.g.inspected_count), ("FAULT", 0))

    def test_retries_bounded_and_preserve_ids(self):
        for _ in range(4):
            self.g._check_timeout(self.g.active_job["deadline"])
        calls = self.g.tcp_link.send_job_req.call_args_list
        self.assertEqual([c.args for c in calls], [(42, 1)]*3)
        self.assertEqual(self.g.state, "FAULT")

    def test_local_write_is_not_delivery(self):
        link = TCPLink()
        link.client_sock = Mock()
        link.on_delivery = Mock()
        link.session = 8
        link.send_job_req(42, 1)
        link._handle_message(0x14, struct.pack(">III", 42, 1, 7))
        link.on_delivery.assert_not_called()
        link._handle_message(0x14, struct.pack(">III", 42, 1, 8))
        link.on_delivery.assert_called_once_with(42, 1)

    def test_no_completion_before_acceptance(self):
        self.g._on_tcp_completion(42, 1, "PASS")
        self.assertEqual(self.g.state, "FAULT")

    def test_wrong_part(self):
        self.g._on_tcp_delivery(42, 2)
        self.assertEqual(self.g.state, "FAULT")

    def test_stale_serial_and_bad_crc(self):
        link = SerialLink()
        link.session = 77
        link.on_part_produced = Mock()
        for token, corrupt in [(76,0), (77,1), (77,0)]:
            body = struct.pack(">BHHIII", 32, 4, 12, 1, 100, token)
            link._handle_packet(body + struct.pack(">H", crc16_ccitt(body)^corrupt))
        link.on_part_produced.assert_called_once_with(1, 100, 77)
        self.assertEqual(SlipDecoder().feed(bytes([192, 1, 219, 192])), [])

    def test_paused_link_loss(self):
        self.assertTrue(self.g.pause_batch(2))
        self.g._on_tcp_connection(False)
        self.assertEqual(self.g.state, "FAULT")

    def reconnect(self):
        g=self.g
        g.serial_link=Mock(running=True)
        g.serial_link.ser.is_open=True
        g.b_ready=True
        g.last_serial_heartbeat=g.last_tcp_heartbeat=time.monotonic()
        g._restore()

    def test_idle_heartbeat_queued_in_start_ack_tick(self):
        self.g._on_serial_heartbeat(0,0,self.g.session_started)
        self.assertEqual(self.g.state,"RUNNING")

    def test_hold_reuses_job_and_discards_old_verdict(self):
        g=self.g
        self.accepted()
        token=g.session
        g._hold("B lost")
        g._on_tcp_completion(42,1,"PASS")
        self.assertEqual((g.state,g.inspected_count),("FAULT",0))
        g._restore()
        self.assertEqual(g.state,"FAULT")
        self.reconnect()
        self.assertEqual((g.session,g.state),(token,"RUNNING"))
        g.serial_link.restore.assert_called_once_with(1,1,100,1,False)
        g.serial_link.send_start.assert_not_called()
        g.tcp_link.send_job_req.assert_called_once_with(42,1)
        self.accepted()
        g._on_tcp_completion(42,1,"PASS")
        g._on_tcp_completion(42,1,"PASS")
        self.assertEqual((g.inspected_count,g.state),(1,"IDLE"))

    def test_bad_checkpoint_stays_faulted(self):
        g=self.g
        g._hold("A lost")
        g.inspection_queue.append(1)
        self.reconnect()
        self.assertEqual(g.state,"FAULT")
        self.assertIsNone(g.recover_state)
        g.tcp_link.send_job_req.assert_not_called()

    def test_operator_stop_cancels_recovery(self):
        g=self.g
        g._hold("A lost")
        self.assertTrue(g.stop_batch(8))
        self.reconnect()
        self.assertEqual(g.state,"IDLE")
        g.serial_link.restore.assert_not_called()

    def test_paused_recovery_defers_start(self):
        g=self.g
        g.target_count=3
        self.assertTrue(g.pause_batch(2))
        g._hold("B lost")
        self.reconnect()
        self.assertEqual(g.state,"PAUSED")
        g.serial_link.send_start.assert_not_called()
        self.assertTrue(g.resume_batch(3))
        g.serial_link.send_start.assert_called_once_with(3)

    def test_command_replay_and_partitioned_exports(self):
        g = self.g
        self.accepted()
        g._on_tcp_completion(42, 1, "PASS")
        g._on_tcp_completion(42, 1, "PASS")
        first = g.run_dir / "batch.csv"
        data = first.read_bytes()
        self.assertEqual(g.inspected_count, 1)
        self.assertFalse(g.start_batch(1, 1, 100, 100, 2, 0))
        self.assertTrue(g.start_batch(2, 1, 100, 100, 2, 0))
        self.assertFalse(g.job_history)
        self.job()
        self.accepted()
        g._on_tcp_completion(42, 1, "FAIL")
        self.assertNotEqual(first.parent, g.run_dir)
        self.assertEqual(first.read_bytes(), data)
        rows = list(csv.DictReader(io.StringIO(g.generate_csv())))
        self.assertEqual([r["batch_id"] for r in rows], ["2"])


if __name__ == "__main__":
    unittest.main()

