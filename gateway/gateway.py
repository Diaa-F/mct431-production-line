"""Gateway Orchestrator (Phase 2).
Coordinates ESP32 A (Production), ESP32 B (Inspection), Inspection Queue,
and state machine (IDLE, RUNNING, PAUSED, FAULT).
"""
from __future__ import annotations

import collections
import json
import queue
import secrets
from pathlib import Path
from uuid import uuid4
from functools import wraps
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set

if __package__:
    from .serial_link import SerialLink
    from .tcp_link import STATUS_DUPLICATE, STATUS_OK, TCPLink
else:
    from serial_link import SerialLink
    from tcp_link import STATUS_DUPLICATE, STATUS_OK, TCPLink

# Operating States
STATE_IDLE = "IDLE"
STATE_RUNNING = "RUNNING"
STATE_PAUSED = "PAUSED"
STATE_FAULT = "FAULT"


def once(method):
    """Reserve operator IDs for this gateway process, including across batches."""
    @wraps(method)
    def invoke(self, command_id, *args, **kwargs):
        with self.lock:
            if self.mode != "production":
                return False
            if not 1 <= command_id <= 65535 or command_id in self.commands:
                self.add_log(f"Rejected invalid or repeated command #{command_id}")
                return False
            self.commands.add(command_id)
            return method(self, command_id, *args, **kwargs)
    return invoke


class Gateway:
    def __init__(self, serial_port: Optional[str] = None, tcp_port: int = 5000, queue_capacity: int = 10,
                 results_root=None, host="0.0.0.0"):
        if queue_capacity < 1:
            raise ValueError("Queue capacity must be positive")
        self.recover_state = None
        self.recovery_count = 0
        self.next_open = 0
        self.awaiting_start = False
        self.mode = "production"
        self.benchmark = {}
        self.commands = set()
        self.pending = queue.SimpleQueue()
        self.session_started = 0
        self.session = 0
        self.fault_reason = None
        self.run_dir = None
        self.results_root = Path(results_root or Path(__file__).resolve().parents[1] / "results")
        self.source = "production" if serial_port else "simulation"
        self.state = STATE_IDLE
        self.queue_capacity = queue_capacity
        self.inspection_queue = collections.deque(maxlen=queue_capacity)
        self.lock = threading.RLock()

        # Batch metrics & configuration
        self.batch_id = 0
        self.target_count = 0
        self.produced_count = 0
        self.inspected_count = 0
        self.accepted_count = 0
        self.rejected_count = 0

        self.cycle_time_ms = 1000
        self.inspection_time_ms = 300
        self.rule_N = 3
        self.rule_K = 0

        # Dispatch tracking
        self.job_counter = secrets.randbelow(1 << 30)
        self.active_job: Optional[Dict[str, Any]] = None
        self.job_history: List[Dict[str, Any]] = []
        self.event_log = collections.deque(maxlen=100)
        self.produced_part_ids: Set[int] = set()
        self.last_serial_heartbeat: Optional[float] = None
        self.b_ready = False
        self.a_configured = False
        self.last_tcp_heartbeat: Optional[float] = None
        self.heartbeat_timeout_s = 6.0

        # Links
        self.serial_link = SerialLink(port=serial_port)
        self.tcp_link = TCPLink(host=host, port=tcp_port)
        self.tcp_link.secure = bool(serial_port) or tcp_port != 0

        # Keep readers free to receive ACKs while control methods hold the state lock.
        def enqueue(callback):
            return lambda *args: self.pending.put((callback, args))

        # Setup callbacks
        self.serial_link.on_part_produced = enqueue(self._on_part_produced)
        self.serial_link.on_heartbeat = lambda state, count: self.pending.put(
            (self._on_serial_heartbeat, (state, count, time.monotonic())))
        self.serial_link.on_log = enqueue(self._on_log)

        self.tcp_link.on_delivery = enqueue(self._on_tcp_delivery)
        self.tcp_link.on_acceptance = enqueue(self._on_tcp_acceptance)
        self.tcp_link.on_completion = enqueue(self._on_tcp_completion)
        self.tcp_link.on_sensor = enqueue(self._on_sensor)
        self.tcp_link.on_heartbeat = enqueue(self._on_tcp_heartbeat)
        self.tcp_link.on_log = enqueue(self._on_log)
        self.tcp_link.on_connection_change = enqueue(self._on_tcp_connection)

        # External broadcast callback (e.g. WebSocket)
        self.on_state_update: Optional[Callable[[Dict[str, Any]], None]] = None

        # Background dispatcher thread
        self.running = False
        self.dispatcher_thread: Optional[threading.Thread] = None

    def start(self):
        self.running = True
        self.tcp_link.start()
        if self.serial_link.port_name:
            self._open_serial()

        self.dispatcher_thread = threading.Thread(target=self._dispatcher_loop, daemon=True)
        self.dispatcher_thread.start()
        self.add_log("Gateway initialized and running.")

    def stop(self):
        self.running = False
        self.serial_link.close()
        self.tcp_link.stop()
        if self.dispatcher_thread:
            self.dispatcher_thread.join(timeout=1.0)
        self.add_log("Gateway stopped.")

    def add_log(self, text: str):
        timestamp = time.strftime("%H:%M:%S")
        entry = f"[{timestamp}] {text}"
        with self.lock:
            self.event_log.append(entry)
            if self.run_dir:
                with (self.run_dir / "events.log").open("a", encoding="utf8") as out:
                    print(time.monotonic_ns(), entry, file=out)
        print(entry, flush=True)
        self._notify_update()

    def _trace(self, direction, data):
        with (self.run_dir / "serial.log").open("a", encoding="ascii") as out:
            print(time.monotonic_ns(), direction, data.hex(), file=out)

    def _on_log(self, text: str):
        self.add_log(text)

    def _notify_update(self):
        if self.on_state_update:
            data = self.get_status()
            self.on_state_update(data)

    # ---------------- State Machine & Commands ----------------

    @once
    def start_batch(self, command_id: int, target: int, cycle_ms: int, insp_ms: int, N: int, K: int) -> bool:
        with self.lock:
            if self.state != STATE_IDLE:
                self.add_log(f"Cannot start batch while in state {self.state}")
                return False

            if not (1 <= command_id <= 0xFFFF):
                self.add_log("Start command rejected: command_id must be 1..65535")
                return False
            if not (1 <= target <= 10000 and 50 <= cycle_ms <= 60000 and
                    50 <= insp_ms <= 60000 and 1 <= N <= 0xFFFF and 0 <= K <= 0xFFFF):
                self.add_log(f"Command #{command_id} [ACCEPTANCE] REJECTED: invalid batch parameters")
                return False
            if self.serial_link.port_name and not self._ready():
                self.add_log("Start rejected. Wait for fresh heartbeats from both stations.")
                return False
            if not self.tcp_link.is_connected:
                self.add_log(f"Command #{command_id} [ACCEPTANCE] REJECTED: ESP32 B is disconnected")
                return False
            if self.serial_link.port_name and not (self.serial_link.ser and self.serial_link.ser.is_open):
                self.add_log(f"Command #{command_id} [ACCEPTANCE] REJECTED: ESP32 A is disconnected")
                return False


            self.session_started = time.monotonic()
            self.a_configured = False
            self.recovery_count = 0
            self.awaiting_start = False
            self.config_id = command_id
            self.session = secrets.randbelow(0xffffffff) + 1
            self.serial_link.session = self.tcp_link.session = self.session
            self.run_dir = self.results_root / self.source / uuid4().hex
            self.run_dir.mkdir(parents=True)
            self.serial_link.trace = self._trace
            self.batch_id += 1
            self.job_history.clear()
            self.add_log(f"Command #{command_id} [DELIVERY] Start request received by gateway")
            self.add_log(f"Command #{command_id} [ACCEPTANCE] Parameters validated")
            (self.run_dir / "config.json").write_text(json.dumps(dict(
                session=self.session, batch=self.batch_id, source=self.source,
                command_id=command_id, target=target, cycle_ms=cycle_ms,
                inspection_ms=insp_ms, N=N, K=K, capacity=self.queue_capacity
            ), indent=2), encoding="utf8")
            self.target_count = target
            self.produced_count = 0
            self.inspected_count = 0
            self.accepted_count = 0
            self.rejected_count = 0
            self.cycle_time_ms = cycle_ms
            self.inspection_time_ms = insp_ms
            self.rule_N = N
            self.rule_K = K
            self.inspection_queue.clear()
            self.active_job = None
            self.produced_part_ids.clear()

            self.add_log(f"Configuring Batch #{self.batch_id}: Target={target}, T_prod={cycle_ms}ms, T_insp={insp_ms}ms, Rule: (part+{K})%{N}==0")

            # 1. Configure ESP32 B over TCP
            if not self.tcp_link.send_rule_config(command_id, N, K, insp_ms):
                self.trigger_fault("Rule configuration failed", False)
                self.add_log(f"Command #{command_id} [COMPLETION] FAILED: ESP32 B configuration not acknowledged")
                return False

            # 2. Configure ESP32 A over Serial
            if self.serial_link.ser and self.serial_link.ser.is_open:
                if not self.serial_link.send_config(command_id, target, cycle_ms):
                    self.trigger_fault("Station A configuration or start failed", False)
                    self.add_log(f"Command #{command_id} [COMPLETION] FAILED: ESP32 A configuration not acknowledged")
                    return False
                self.a_configured = True
                if not self.serial_link.send_start(command_id):
                    self.trigger_fault("Station A configuration or start failed", False)
                    self.add_log(f"Command #{command_id} [COMPLETION] FAILED: ESP32 A start not acknowledged")
                    return False

            self.state = STATE_RUNNING
            now = time.monotonic()
            self.session_started = now
            self.last_tcp_heartbeat = now
            if self.serial_link.port_name:
                self.last_serial_heartbeat = now
            self.add_log("Batch started -> System State: RUNNING")
            self.add_log(f"Command #{command_id} [COMPLETION] Batch started successfully")
            self._notify_update()
            return True

    @once
    def pause_batch(self, command_id: int) -> bool:
        with self.lock:
            self.add_log(f"Command #{command_id} [DELIVERY] Pause request received by gateway")
            if self.state != STATE_RUNNING:
                self.add_log(f"Command #{command_id} [ACCEPTANCE] REJECTED in state {self.state}")
                return False
            if self.serial_link.ser and self.serial_link.ser.is_open:
                if not self.serial_link.send_pause(command_id):
                    self.trigger_fault("ESP32 A did not acknowledge PAUSE")
                    return False
            self.add_log(f"Command #{command_id} [ACCEPTANCE] Pause accepted")
            self.state = STATE_PAUSED
            self.add_log("Batch paused -> System State: PAUSED")
            self.add_log(f"Command #{command_id} [COMPLETION] System paused")
            self._notify_update()
            return True

    @once
    def resume_batch(self, command_id: int) -> bool:
        with self.lock:
            self.add_log(f"Command #{command_id} [DELIVERY] Resume request received by gateway")
            if self.state != STATE_PAUSED:
                self.add_log(f"Command #{command_id} [ACCEPTANCE] REJECTED in state {self.state}")
                return False
            if self.serial_link.ser and self.serial_link.ser.is_open:
                resume = self.serial_link.send_start if self.awaiting_start else self.serial_link.send_resume
                if not resume(command_id):
                    self.trigger_fault("ESP32 A did not acknowledge RESUME")
                    return False
            self.awaiting_start = False
            self.add_log(f"Command #{command_id} [ACCEPTANCE] Resume accepted")
            self.state = STATE_RUNNING
            self.add_log("Batch resumed -> System State: RUNNING")
            self.add_log(f"Command #{command_id} [COMPLETION] System resumed")
            self._notify_update()
            return True

    @once
    def stop_batch(self, command_id: int) -> bool:
        with self.lock:
            self.add_log(f"Command #{command_id} [DELIVERY] Stop request received by gateway")
            if self.a_configured and self.serial_link.ser and self.serial_link.ser.is_open:
                if not self.serial_link.send_stop(command_id):
                    self.trigger_fault("ESP32 A did not acknowledge STOP")
                    return False
            self.add_log(f"Command #{command_id} [ACCEPTANCE] Stop accepted")
            self.recover_state = None
            self.a_configured = False
            self.fault_reason = None
            self.state = STATE_IDLE
            self.active_job = None
            self.inspection_queue.clear()
            self.add_log("Batch stopped -> System State: IDLE")
            self.add_log(f"Command #{command_id} [COMPLETION] System stopped")
            self._notify_update()
            return True

    def trigger_fault(self, reason: str, pause_station: bool = True):
        with self.lock:
            self.recover_state = None
            self.state = STATE_FAULT
            self.fault_reason = reason
            self.active_job = None
            if pause_station and self.serial_link.ser and self.serial_link.ser.is_open:
                emergency_id = next((i for i in range(65535, 0, -1) if i not in self.commands), 65535)
                self.commands.add(emergency_id)
                self.serial_link.send_pause(emergency_id)
            self.add_log(f"FAULT TRIGGERED: {reason} -> System State: FAULT")
            self._notify_update()

    def _open_serial(self):
        self.next_open = time.monotonic() + 2
        self.last_serial_heartbeat = None
        try:
            if self.serial_link.ser:
                self.serial_link.close()
            self.serial_link.open()
        except OSError as error:
            self.add_log(f"Waiting for station A on {self.serial_link.port_name}: {error}")

    def _hold(self, reason, pause=True):
        """Freeze the existing FIFO and job until both links have fresh heartbeats."""
        if self.state not in (STATE_RUNNING, STATE_PAUSED):
            return
        self.recover_state = self.state
        self.state = STATE_FAULT
        self.fault_reason = reason
        self.last_serial_heartbeat = self.last_tcp_heartbeat = None
        self.b_ready = False
        self.add_log(f"Recovery hold: {reason}. Retained {self.inspected_count}/{self.target_count} verdicts")
        if pause and self.serial_link.running and self.recover_state == STATE_RUNNING:
            emergency = next((i for i in range(65535,0,-1) if i not in self.commands), None)
            if emergency:
                self.commands.add(emergency)
                self.serial_link.send_pause(emergency)

    def _restore(self):
        if not self.recover_state or not self._ready():
            return
        job = self.active_job
        remaining = ([job["part_id"]] if job else []) + list(self.inspection_queue)
        if remaining != list(range(self.inspected_count+1, self.produced_count+1)):
            self.trigger_fault("Inconsistent queue checkpoint", False)
            return
        if not self.tcp_link.send_rule_config(self.config_id, self.rule_N, self.rule_K, self.inspection_time_ms):
            self.trigger_fault("Recovery rule not acknowledged", False)
            return
        # A fresh serial token fences late frames from the previous transport.
        self.serial_link.session = secrets.randbelow(0xffffffff)+1
        if not self.serial_link.restore(self.config_id, self.target_count, self.cycle_time_ms,
                                        self.produced_count, len(self.inspection_queue)>=self.queue_capacity):
            self.trigger_fault("Recovery offset not acknowledged", False)
            return
        self.awaiting_start = self.produced_count < self.target_count
        if job:
            job.update(delivery=False, acceptance=False, delivery_time=None, acceptance_time=None,
                       retries=0, recoveries=job.get("recoveries",0)+1)
            if not self.tcp_link.send_job_req(job["job_id"],job["part_id"]):
                self.trigger_fault("Recovery job send failed", False)
                return
            job["deadline"] = time.monotonic()+1
        if self.awaiting_start and self.recover_state == STATE_RUNNING:
            if not self.serial_link.send_start(self.config_id):
                self.trigger_fault("Recovery start not acknowledged", False)
                return
            self.awaiting_start = False
        self.session_started = time.monotonic()
        self.state, self.recover_state = self.recover_state, None
        self.recovery_count += 1
        self.fault_reason = None
        self.add_log(f"Recovered batch {self.batch_id} at part {self.produced_count}, state {self.state}")

    # ---------------- Production & Queue (ESP32 A) ----------------

    def _on_part_produced(self, part_id: int, timestamp_ms: int, token=None):
        with self.lock:
            if token is not None and token != self.serial_link.session:
                return
            if self.recover_state:
                return
            if self.state not in (STATE_RUNNING, STATE_PAUSED):
                if self.state == STATE_IDLE and part_id in self.produced_part_ids:
                    self.serial_link.send_part_ack(part_id, False)
                    return
                self.add_log(f"Ignored part {part_id}: System not in RUNNING state")
                self.serial_link.send_part_ack(part_id, queue_full=True)
                return

            if part_id in self.produced_part_ids:
                self.add_log(f"Duplicate Part #{part_id} suppressed")
                self.serial_link.send_part_ack(
                    part_id, queue_full=len(self.inspection_queue) >= self.queue_capacity
                )
                return
            if self.target_count and self.produced_count >= self.target_count:
                self.trigger_fault(
                    f"Unexpected extra part #{part_id} after production target",
                    pause_station=False,
                )
                return

            if len(self.inspection_queue) >= self.queue_capacity:
                self.serial_link.send_part_ack(part_id, queue_full=True)
                self.trigger_fault(
                    f"Inspection queue overflow while receiving Part #{part_id}",
                    pause_station=False,
                )
                return

            if part_id != self.produced_count + 1:
                self.trigger_fault("Missing or out-of-order part")
                return
            self.produced_part_ids.add(part_id)
            self.produced_count += 1
            self.inspection_queue.append(part_id)
            self.add_log(f"Part #{part_id} arrived -> Queued. (Queue Depth: {len(self.inspection_queue)}/{self.queue_capacity})")
            is_now_full = len(self.inspection_queue) >= self.queue_capacity
            self.serial_link.send_part_ack(part_id, queue_full=is_now_full)
            if is_now_full:
                self.add_log(f"[Queue FULL ({self.queue_capacity}/{self.queue_capacity})] Production throttled")

            self._notify_update()

    def _on_serial_heartbeat(self, station_state: int, produced: int, received=None):
        with self.lock:
            if received is not None and received <= self.session_started:
                return
            self.last_serial_heartbeat = received or time.monotonic()
            self._notify_update()
            if self.state in (STATE_RUNNING, STATE_PAUSED):
                if station_state == 3 or (station_state == 0 and self.produced_count < self.target_count and not self.awaiting_start):
                    self._hold("Station A lost production state or exhausted retries", pause=False)
                elif len(self.inspection_queue) < self.queue_capacity:
                    self.serial_link.send_part_ack(0, False)

    # ---------------- Inspection Dispatcher & 3 Distinct Events (ESP32 B) ----------------

    def _dispatcher_loop(self):
        while self.running:
            with self.lock:
                for _ in range(128):
                    try:
                        callback, args = self.pending.get_nowait()
                    except queue.Empty:
                        break
                    callback(*args)
                if self.mode == "production" and self.serial_link.port_name and not self.serial_link.running:
                    self._hold("ESP32 A serial connection lost")
                    if time.monotonic() >= self.next_open:
                        self._open_serial()
                if self.recover_state:
                    self._restore()
                if self.state in (STATE_RUNNING, STATE_PAUSED):
                    now = time.monotonic()
                    if not self.tcp_link.is_connected:
                        self._hold("ESP32 B disconnected during production")
                    elif self.last_tcp_heartbeat and now - self.last_tcp_heartbeat > self.heartbeat_timeout_s:
                        self._hold("ESP32 B heartbeat is stale")
                    elif (self.serial_link.port_name and self.last_serial_heartbeat and
                          now - self.last_serial_heartbeat > self.heartbeat_timeout_s):
                        self._hold("ESP32 A heartbeat is stale")

                    if self.state == STATE_FAULT:
                        continue

                    # Check if ESP32 B is available and there's a part waiting in queue
                    if self.state == STATE_RUNNING and self.active_job is None and len(self.inspection_queue) > 0 and self.tcp_link.is_connected:
                        queue_was_full = len(self.inspection_queue) >= self.queue_capacity
                        part_id = self.inspection_queue.popleft()
                        if queue_was_full:
                            self.serial_link.send_part_ack(0, queue_full=False)
                            self.add_log("Inspection queue has space -> Production unthrottled")
                        self.job_counter += 1
                        job_id = self.job_counter
                        now_ts = time.time()

                        self.active_job = {
                            "job_id": job_id,
                            "part_id": part_id,
                            "dispatched_at": now_ts,
                            "dispatched_monotonic": time.monotonic(),
                            "deadline": time.monotonic() + 1.0,
                            "delivery": False,
                            "delivery_time": None,
                            "acceptance": False,
                            "acceptance_time": None,
                            "completion": False,
                            "completion_time": None,
                            "verdict": None,
                            "retries": 0,
                            "batch_id": self.batch_id,
                            "rule_N": self.rule_N,
                            "rule_K": self.rule_K,
                            "cycle_time_ms": self.cycle_time_ms,
                            "inspection_time_ms": self.inspection_time_ms,
                        }

                        # Dispatch over TCP
                        if not self.tcp_link.send_job_req(job_id, part_id):
                            self._hold("Failed to deliver inspection job over TCP")

                    # Monitor active job timeout
                    elif self.active_job is not None:
                        self._check_timeout(time.monotonic())

            time.sleep(0.01)

    def _check_timeout(self, now):
        job = self.active_job
        if not job or now < job["deadline"]:
            return
        if job["acceptance"] or job["retries"] >= 3:
            if self.serial_link.port_name and self.last_tcp_heartbeat and now-self.last_tcp_heartbeat > 2.0:
                self._hold("Inspection timeout with missing heartbeat")
                self.tcp_link._disconnect_client()
                return
            self.trigger_fault(f"Job #{job['job_id']} expired")
            return
        job["retries"] += 1
        job["deadline"] = now + 1.0
        self.add_log(f"Job #{job['job_id']} retry {job['retries']}/3")
        if not self.tcp_link.send_job_req(job["job_id"], job["part_id"]):
            self._hold("Retry failed")

    def _valid_event(self, job_id, part_id):
        job = self.active_job
        if self.state not in (STATE_RUNNING, STATE_PAUSED) or not job or job["job_id"] != job_id:
            self.add_log(f"Ignored inactive job #{job_id}")
            return False
        if job["part_id"] != part_id:
            self.trigger_fault("Mismatched part ID")
            return False
        if time.monotonic() >= job["deadline"]:
            self._check_timeout(time.monotonic())
            return False
        return True

    def _on_tcp_delivery(self, job_id: int, part_id: int):
        # Event 1: Transport Delivery
        with self.lock:
            if self._valid_event(job_id, part_id):
                if self.active_job["delivery"]:
                    return
                self.active_job["deadline"] = time.monotonic() + 1
                self.active_job["delivery"] = True
                self.active_job["delivery_time"] = time.time()
                self.add_log(f"Event 1 [DELIVERY] Job #{job_id} (Part #{part_id}) receipt confirmed by ESP32 B.")
                self._notify_update()

    def _on_tcp_acceptance(self, job_id: int, part_id: int, status: int):
        # Event 2: Application Acceptance
        with self.lock:
            if self._valid_event(job_id, part_id):
                if self.active_job["part_id"] != part_id:
                    self.trigger_fault(f"Part identifier mismatch in acceptance for Job #{job_id}")
                    return
                if status not in (STATUS_OK, STATUS_DUPLICATE):
                    self.trigger_fault(f"ESP32 B rejected Job #{job_id} with status {status}")
                    return
                if not self.active_job["delivery"]:
                    self.trigger_fault("Acceptance without receipt")
                    return
                if self.active_job["acceptance"]:
                    return
                self.active_job["deadline"] = time.monotonic() + self.inspection_time_ms / 1000 + 2
                self.active_job["acceptance"] = True
                self.active_job["acceptance_time"] = time.time()
                status_str = "ACCEPTED" if status == 0 else f"STATUS_{status}"
                self.add_log(f"Event 2 [ACCEPTANCE] ESP32 B validated and agreed to inspect Job #{job_id} ({status_str}).")
                self._notify_update()

    def _on_tcp_completion(self, job_id: int, part_id: int, verdict: str):
        # Event 3: Explicit Work Completion
        with self.lock:
            if self._valid_event(job_id, part_id):
                if self.active_job["part_id"] != part_id:
                    self.trigger_fault(f"Stale or mismatched result for Job #{job_id}")
                    return
                if not self.active_job["acceptance"] or verdict not in ("PASS", "FAIL"):
                    self.trigger_fault("Result without acceptance or invalid verdict")
                    return
                self.tcp_link.send_job_result_ack(job_id)
                self.active_job["completion"] = True
                self.active_job["completion_time"] = time.time()
                self.active_job["verdict"] = verdict
                self.inspected_count += 1

                if verdict == "PASS":
                    self.accepted_count += 1
                else:
                    self.rejected_count += 1

                self.job_history.append(dict(self.active_job))
                if self.run_dir:
                    with (self.run_dir / "jobs.jsonl").open("a", encoding="utf8") as out:
                        print(json.dumps(self.active_job), file=out)
                self.add_log(f"Event 3 [COMPLETION] Job #{job_id} (Part #{part_id}) -> Verdict: {verdict}! (Total: {self.inspected_count}/{self.target_count})")

                # Clear active job so next can be dispatched
                self.active_job = None

                # Check for batch completion
                if (self.target_count > 0 and
                    self.produced_count == self.target_count and
                    self.inspected_count == self.target_count and
                    not self.inspection_queue):
                    self.state = STATE_IDLE
                    self.add_log("=========================================")
                    self.add_log(f"BATCH COMPLETE: Produced={self.produced_count}, Accepted={self.accepted_count}, Rejected={self.rejected_count}")
                    self.add_log("=========================================")
                    
                    if self.run_dir:
                        with (self.run_dir / "batch.csv").open("x", encoding="utf8", newline="") as out:
                            out.write(self.generate_csv())

                self._notify_update()

    def _on_sensor(self, bad):
        with self.lock:
            if bad:
                self._hold("Inspection sensor fault")
                self.b_ready = False
            self._notify_update()

    def _on_tcp_heartbeat(self, uptime_s: int, inspected: int):
        with self.lock:
            self.b_ready = True
            self.last_tcp_heartbeat = time.monotonic()
            self._notify_update()

    def _on_tcp_connection(self, connected: bool):
        with self.lock:
            self.b_ready = False
            status = "CONNECTED" if connected else "DISCONNECTED"
            if connected:
                self.last_tcp_heartbeat = time.monotonic()
            self.add_log(f"ESP32 B TCP Link: {status}")
            if not connected and self.state in (STATE_RUNNING, STATE_PAUSED):
                self._hold("ESP32 B TCP connection lost")
            self._notify_update()

    # ---------------- Telemetry Export ----------------

    def _ready(self):
        now = time.monotonic()
        return bool(self.b_ready and self.tcp_link.is_connected
                    and self.serial_link.ser and self.serial_link.ser.is_open
                    and self.last_serial_heartbeat and self.last_tcp_heartbeat
                    and now - min(self.last_serial_heartbeat, self.last_tcp_heartbeat) < self.heartbeat_timeout_s)

    def get_status(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "state": self.state,
                "mode": self.mode,
                "benchmark": self.benchmark.copy(),
                "ready": self._ready(),
                "inspection_power": self.tcp_link.power,
                "inspection_radio": getattr(self.tcp_link,"radio","Unknown"),
                "inspection_timer_wake": getattr(self.tcp_link,"timer_wake",None),
                "firmware_slot": self.tcp_link.slot,
                "inspection_route": ("iPhone relay" if self.tcp_link.via_phone else "Direct") if self.tcp_link.is_connected else "Offline",
                "inspection_peer": self.tcp_link.client_addr[0] if self.tcp_link.is_connected and self.tcp_link.client_addr else None,
                "inspection_tls": self.tcp_link.secure and self.tcp_link.is_connected,
                "fault_reason": self.fault_reason,
                "recovering": bool(self.recover_state),
                "recovery_count": self.recovery_count,
                "session": self.session,
                "source": self.source,
                "next_command_id": next((i for i in range(1, 65536) if i not in self.commands), None),
                "last_job": self.job_history[-1] if self.job_history else None,
                "batch_id": self.batch_id,
                "target_count": self.target_count,
                "produced_count": self.produced_count,
                "queue_depth": len(self.inspection_queue),
                "queue_ids": list(self.inspection_queue),
                "recent_verdicts": [{"part_id": j["part_id"], "verdict": j["verdict"]} for j in self.job_history[-10:]],
                "queue_capacity": self.queue_capacity,
                "inspected_count": self.inspected_count,
                "accepted_count": self.accepted_count,
                "rejected_count": self.rejected_count,
                "cycle_time_ms": self.cycle_time_ms,
                "inspection_time_ms": self.inspection_time_ms,
                "rule_N": self.rule_N,
                "rule_K": self.rule_K,
                "esp32_a_connected": bool(self.serial_link.ser and self.serial_link.ser.is_open and self.last_serial_heartbeat and time.monotonic()-self.last_serial_heartbeat < 6),
                "esp32_b_connected": self.tcp_link.is_connected and self.b_ready and time.monotonic()-self.last_tcp_heartbeat < 6,
                "active_job": self.active_job,
                "serial_heartbeat_age_s": (
                    None if self.last_serial_heartbeat is None
                    else round(time.monotonic() - self.last_serial_heartbeat, 2)
                ),
                "tcp_heartbeat_age_s": (
                    None if self.last_tcp_heartbeat is None
                    else round(time.monotonic() - self.last_tcp_heartbeat, 2)
                ),
                "recent_logs": list(self.event_log)[-15:]
            }

    def generate_csv(self) -> str:
        import csv
        import io
        from datetime import datetime

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "batch_id",
            "job_id",
            "part_id",
            "rule_N",
            "rule_K",
            "cycle_time_ms",
            "inspection_time_ms",
            "delivery_timestamp",
            "acceptance_timestamp",
            "completion_timestamp",
            "receipt_to_acceptance_ms",
            "inspection_duration_ms",
            "total_turnaround_ms",
            "verdict",
            "status", "session", "retries"
        ])

        with self.lock:
            for job in self.job_history:
                deliv_t = job.get("delivery_time")
                acc_t = job.get("acceptance_time")
                comp_t = job.get("completion_time")
                disp_t = job.get("dispatched_at")

                deliv_str = datetime.fromtimestamp(deliv_t).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] if deliv_t else ""
                acc_str = datetime.fromtimestamp(acc_t).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] if acc_t else ""
                comp_str = datetime.fromtimestamp(comp_t).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] if comp_t else ""

                transport_ms = round((acc_t - deliv_t) * 1000, 2) if (acc_t and deliv_t) else ""
                insp_dur_ms = round((comp_t - acc_t) * 1000, 2) if (comp_t and acc_t) else ""
                turnaround_ms = round((comp_t - disp_t) * 1000, 2) if (comp_t and disp_t) else ""

                writer.writerow([
                    job.get("batch_id", self.batch_id),
                    job.get("job_id", ""),
                    job.get("part_id", ""),
                    job.get("rule_N", self.rule_N),
                    job.get("rule_K", self.rule_K),
                    job.get("cycle_time_ms", self.cycle_time_ms),
                    job.get("inspection_time_ms", self.inspection_time_ms),
                    deliv_str,
                    acc_str,
                    comp_str,
                    transport_ms,
                    insp_dur_ms,
                    turnaround_ms,
                    job.get("verdict", ""),
                    "COMPLETED" if job.get("completion") else "INCOMPLETE", self.session, job["retries"]
                ])

        return output.getvalue()
