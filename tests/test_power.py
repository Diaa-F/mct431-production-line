"""Backward-compatible decoding of inspection station telemetry."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'gateway'))
from tcp_link import TCPLink, MSG_HEARTBEAT


class PowerTests(unittest.TestCase):
    def test_port_reuse(self):
        from relay import only_time_wait
        ip = "172.20.10.4"
        old = "TCP 172.20.10.4:5000 172.20.10.3:3000 TIME_WAIT 0"
        self.assertTrue(only_time_wait(old,ip,5000))
        self.assertFalse(only_time_wait(old,ip,8883))
        for addr in [ip, "0.0.0.0", "[::]"]:
            self.assertFalse(only_time_wait(old+f"\nTCP {addr}:5000 0.0.0.0:0 LISTENING 20",ip,5000))

    def test_states(self):
        link=TCPLink()
        seen=[]
        link.on_heartbeat=lambda up,count:seen.append((up,count))
        link.on_sensor=lambda bad:seen.append(bad)
        for extra,state,radio in [(b'\x01','Idle','Unknown'),(b'\x00\x00\x01','Active','NONE'),
                                  (b'\x01\x01\x01','Idle','MIN_MODEM'),(b'\x02\x01\x01','Sensor fault','MIN_MODEM')]:
            link._handle_message(MSG_HEARTBEAT,bytes(8)+extra)
            self.assertEqual((link.power,link.radio),(state,radio))
        self.assertEqual(seen,[(0,0)]*3+[True])
        self.assertTrue(link.timer_wake)

if __name__=='__main__':
    unittest.main()
