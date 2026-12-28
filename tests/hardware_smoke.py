"""Explicit physical regression. Run only with the two Phase 2 boards."""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
from gateway import Gateway


def wait_for(predicate, seconds, message):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(.025)
    raise TimeoutError(message)


def exercise(port, host):
    g = Gateway(serial_port=port, queue_capacity=3, host=host)
    g.start()
    try:
        wait_for(lambda: g.last_serial_heartbeat and g.tcp_link.is_connected and g.b_ready, 40, "Waiting for A heartbeat and B TCP connection")
        for cmd, count, cycle, delay, n, k in [(1, 12, 100, 350, 3, 1), (4, 6, 450, 100, 2, 0), (5, 1, 100, 6100, 4, 1)]:
            assert g.start_batch(cmd, count, cycle, delay, n, k)
            print("Evidence", g.run_dir, flush=True)
            if cmd == 1:
                wait_for(lambda: len(g.inspection_queue) == 3, 5, "Queue never filled")
                assert g.pause_batch(2)
                time.sleep(.6)
                assert g.state == "PAUSED"
                assert g.resume_batch(3)
            wait_for(lambda: g.state != "RUNNING", 18, "Batch timeout")
            assert g.state == "IDLE", g.fault_reason
            assert g.produced_count == g.inspected_count == len(g.job_history) == count
            assert len(set(j["job_id"] for j in g.job_history)) == count
            assert [j["part_id"] for j in g.job_history] == list(range(1, count+1))
            for j in g.job_history:
                assert j["delivery_time"] <= j["acceptance_time"] <= j["completion_time"]
                assert j["verdict"] == ("FAIL" if (j["part_id"]+k)%n == 0 else "PASS")
                assert j["retries"] == 0
            print("VERIFIED", cmd, count, g.accepted_count, g.rejected_count, flush=True)
        # Lose the first part ACK deliberately. A must retransmit the same part.
        original = g.serial_link.send_part_ack
        attempts = []
        def drop_first(part_id, queue_full):
            if part_id:
                attempts.append(part_id)
                if len(attempts) == 1:
                    g.add_log("TEST: suppress first part ACK")
                    return
            original(part_id, queue_full)
        g.serial_link.send_part_ack = drop_first
        assert g.start_batch(6, 2, 100, 900, 3, 0)
        print("Evidence", g.run_dir, flush=True)
        wait_for(lambda: g.active_job and g.active_job["acceptance"], 5, "Missing acceptance")
        with g.lock:
            job = g.active_job
            g.add_log("TEST: repeat accepted inspection request")
            assert g.tcp_link.send_job_req(job["job_id"], job["part_id"])
        wait_for(lambda: g.state != "RUNNING", 8, "Replay recovery timeout")
        assert g.state == "IDLE" and attempts == [1, 1, 2] and g.inspected_count == 2
        g.serial_link.send_part_ack = original
        print("VERIFIED lost ACK and repeat request", attempts, flush=True)

        # Inject a gateway fault while the genuine last verdict is still in flight.
        assert g.start_batch(7, 1, 100, 900, 3, 0)
        print("Evidence", g.run_dir, flush=True)
        wait_for(lambda: g.active_job and g.active_job["acceptance"], 5, "Missing acceptance")
        job_id = g.active_job["job_id"]
        g.trigger_fault("TEST: invalidate active inspection")
        wait_for(lambda: any(f"Ignored inactive job #{job_id}" in entry for entry in list(g.event_log)),
                 6, "Late result was not observed")
        assert g.state == "FAULT" and g.inspected_count == 0
        assert g.stop_batch(8) and g.state == "IDLE"
        print("VERIFIED late result rejected and explicit reset", flush=True)
    finally:
        if g.state != "IDLE":
            g.stop_batch(100)
        g.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", required=True)
    parser.add_argument("--host", required=True)
    args = parser.parse_args()
    exercise(args.port, args.host)
