"""End-to-End Simulation Test for Milestone 1.
Validates the entire queue, 3-event protocol, inspection rule, and batch completion
without requiring physical hardware boards plugged in.
"""
import sys
import time
import threading
from pathlib import Path

# Add gateway to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gateway"))

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gateway.gateway import Gateway
import mock_esp32_b


def run_test():
    print("==================================================")
    print("🧪 STARTING MILESTONE 1 END-TO-END SIMULATION TEST")
    print("==================================================")

    # 1. Start Gateway
    gateway = Gateway(serial_port=None, tcp_port=0, queue_capacity=5, host="127.0.0.1")
    gateway.start()

    # 2. Start Mock ESP32 B in background thread
    tcp_thread = threading.Thread(target=mock_esp32_b.run_mock_esp32_b, args=("127.0.0.1", gateway.tcp_link.server_sock.getsockname()[1]), daemon=True)
    tcp_thread.start()

    # Wait for ESP32 B to connect
    time.sleep(1.0)
    assert gateway.tcp_link.is_connected, "ESP32 B failed to connect over TCP!"
    print("✅ ESP32 B successfully connected to Gateway over TCP.")

    # 3. Start a Batch: 6 parts, T_prod=100ms, T_insp=100ms, N=3, K=1
    # Reject rule: (part_id + 1) % 3 == 0
    # part 1: (1+1)%3 = 2 -> PASS
    # part 2: (2+1)%3 = 0 -> FAIL (Reject)
    # part 3: (3+1)%3 = 1 -> PASS
    # part 4: (4+1)%3 = 2 -> PASS
    # part 5: (5+1)%3 = 0 -> FAIL (Reject)
    # part 6: (6+1)%3 = 1 -> PASS
    # Expected: Total=6, Accepted=4, Rejected=2.

    batch_target = 6
    rule_n = 3
    rule_k = 1
    started = gateway.start_batch(
        command_id=1,
        target=batch_target,
        cycle_ms=100,
        insp_ms=100,
        N=rule_n,
        K=rule_k,
    )
    assert started, "Failed to start batch!"
    print(f"✅ Batch started. Target={batch_target}, Rule: (part + {rule_k}) % {rule_n} == 0")

    # 4. Simulate production from ESP32 A
    for part_id in range(1, batch_target + 1):
        time.sleep(0.12)
        gateway._on_part_produced(part_id, int(time.time() * 1000))

    # Wait for all inspections to complete
    max_wait = 10.0
    start_t = time.time()
    while time.time() - start_t < max_wait:
        status = gateway.get_status()
        if status["inspected_count"] >= batch_target and status["state"] == "IDLE":
            break
        time.sleep(0.1)

    status = gateway.get_status()
    print("\n---------------- FINAL METRICS ----------------")
    print(f"Produced:  {status['produced_count']} / {batch_target}")
    print(f"Inspected: {status['inspected_count']} / {batch_target}")
    print(f"Accepted:  {status['accepted_count']} (Expected: 4)")
    print(f"Rejected:  {status['rejected_count']} (Expected: 2)")
    print(f"Final State: {status['state']} (Expected: IDLE)")
    print("-----------------------------------------------\n")

    assert status["produced_count"] == batch_target, "Produced count mismatch!"
    assert status["inspected_count"] == batch_target, "Inspected count mismatch!"
    assert status["accepted_count"] == 4, f"Expected 4 accepted parts, got {status['accepted_count']}"
    assert status["rejected_count"] == 2, f"Expected 2 rejected parts, got {status['rejected_count']}"
    assert status["state"] == "IDLE", "System should return to IDLE after batch completion!"

    # 5. Check 3 Distinct Events logged
    logs = list(gateway.event_log)
    has_delivery = any("DELIVERY" in l for l in logs)
    has_acceptance = any("ACCEPTANCE" in l for l in logs)
    has_completion = any("COMPLETION" in l for l in logs)

    assert has_delivery, "Missing Event 1: DELIVERY in logs!"
    assert has_acceptance, "Missing Event 2: ACCEPTANCE in logs!"
    assert has_completion, "Missing Event 3: COMPLETION in logs!"
    print("✅ Verified: All 3 distinct events (Delivery, Acceptance, Completion) correctly recorded.")

    assert len(gateway.job_history) == batch_target
    for job in gateway.job_history:
        events = [line for line in logs if f"Job #{job['job_id']} (" in line and "Event " in line]
        assert len(events) == 3 and all(
            label in event for label, event in zip(("DELIVERY", "ACCEPTANCE", "COMPLETION"), events)
        ), events
        assert job["delivery_time"] <= job["acceptance_time"] <= job["completion_time"]
    gateway.stop()
    print("\n🎉 ALL TESTS PASSED SUCCESSFULLY! Milestone 1 architecture verified.")


if __name__ == "__main__":
    run_test()

