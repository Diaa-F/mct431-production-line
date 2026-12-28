"""Exercise local TLS credentials without binding a network interface."""
import socket
import ssl
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gateway.tcp_link import station_context


class MutualTLS(unittest.TestCase):
    def exchange(self, name="gateway.mct431", certificate=True):
        folder = ROOT / "firmware/esp32_b_inspection/main"
        context = ssl.create_default_context(cafile=str(folder/"ca.local.pem"))
        context.maximum_version = ssl.TLSVersion.TLSv1_2
        if certificate:
            context.load_cert_chain(folder/"cert.local.pem",folder/"key.local.pem")
        def accept(s):
            with station_context().wrap_socket(s, server_side=True) as peer:
                self.assertTrue(peer.getpeercert())
                peer.sendall(b"verified")
        a,b = socket.socketpair()
        with ThreadPoolExecutor(1) as worker, a, b:
            a.settimeout(3)
            b.settimeout(3)
            future=worker.submit(accept,a)
            with context.wrap_socket(b,server_hostname=name) as peer:
                self.assertEqual(peer.recv(8),b"verified")
            future.result()

    def test_pair(self):
        self.exchange()

    def test_missing_certificate(self):
        with self.assertRaises(ssl.SSLError):
            self.exchange(certificate=False)

    def test_wrong_gateway(self):
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.exchange(name="other.mct431")


if __name__=="__main__":
    unittest.main()

