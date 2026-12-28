"""Standalone power demonstration. Stop the dashboard only after exporting an idle batch."""
import argparse
import sys
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
from tcp_link import TCPLink


def check(host, require_wake):
    link = TCPLink(host)
    link.on_log = print
    began = time.monotonic()
    observations = []
    def heartbeat(uptime, count):
        row = (round(time.monotonic()-began, 3), uptime, link.power, link.radio, link.timer_wake)
        print("elapsed, uptime, state, radio, timer wake", row, flush=True)
        observations.append(row)
    link.on_heartbeat = heartbeat
    link.start()
    try:
        while time.monotonic()-began < 95:
            if len(observations)>=2 and all(x[2:4]==("Idle","MIN_MODEM") for x in observations[-2:]):
                assert any(x[2:4]==("Active","NONE") for x in observations)
                if require_wake:
                    assert all(x[4] for x in observations), "No timer wake reported"
                print("PASS", link.slot, "relay" if link.via_phone else "direct", link.client_addr,
                      "idle spacing", round(observations[-1][0]-observations[-2][0],3))
                return
            time.sleep(.1)
        raise TimeoutError("Expected active and idle radio telemetry")
    finally:
        link.stop()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="192.168.137.1")
    p.add_argument("--require-wake", action="store_true")
    args = p.parse_args()
    check(args.host, args.require_wake)
