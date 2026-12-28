"""Reconstruct and check offline CSV observations against the planned injections."""
import csv
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path
from benchmark.atr import encode

ROOT = Path(__file__).resolve().parents[1]/"results/offline"


def read(path):
    with path.open(encoding="utf8", newline="") as file:
        return list(csv.DictReader(file))


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def audit(root):
    require((root/"COMPLETE").exists(), "unfinished experiment")
    summaries = read(root/"summary.csv")
    plan_file = root/"plan.json"
    if plan_file.exists():
        plan = json.loads(plan_file.read_text(encoding="utf8"))
        require(plan["source"] == "offline" and len(plan["cases"]) == len(summaries), "plan mismatch")
        if plan["command_check"]:
            log = (root/"commands.log").read_text(encoding="utf8").splitlines()
            require(log == ["observer command 1 rejected: no delivery", "invalid command rejected",
                            "operator command accepted (dry run)"], "command checks")
    else:
        require(root.name.startswith("serial-timing-") and len(summaries) == 2, "missing plan")
    total = valid = 0
    for index, s in enumerate(summaries, 1):
        require(int(s["test_id"]) == index and s["source"] == "offline", "identity mismatch")
        if plan_file.exists():
            for field, value in plan["cases"][index-1].items():
                column = {"count":"planned","rate":"requested_hz","size":"payload_bytes"}.get(field,field)
                require(s[column] == str(value), f"case {index} {column}")
        folder = root/f"{index:04d}"
        rows, events = read(folder/"records.csv"), read(folder/"events.csv")
        count, size, fault = int(s["planned"]), int(s["payload_bytes"]), s["fault"]
        target = count//3
        total += count
        require(len(rows) == count, "record count")
        first, last = {}, {}
        counts = Counter()
        interrupted = reconnected = None
        for event in events:
            require(event["test_id"] == str(index), "wrong run")
            kind = event["event"]
            counts[kind] += 1
            ns = int(event["monotonic_ns"])
            seq = int(event["seq"]) if event["seq"] else target
            if kind in ("disconnect", "reconnect"):
                require(seq == target, "wrong interruption slot")
                if kind == "disconnect":
                    interrupted = ns
                else:
                    reconnected = ns
                continue
            wanted = encode(index, seq, size)
            if fault == "corrupt" and seq == target and kind != "inject_corruption":
                wanted = wanted[:8] + bytes([wanted[8]^1]) + wanted[9:]
            require(bytes.fromhex(event["atr_hex"]) == wanted, f"wrong ATR in {folder}")
            if kind == "send":
                first.setdefault(seq, ns)
            elif kind in ("valid", "late"):
                require(seq in first and seq not in last, "unsolicited or double counted reply")
                last[seq] = ns
        loss = int(fault in ("omit", "corrupt"))
        copies = int(fault == "duplicate")
        expected = count-loss
        require(len(last) == expected and counts["station"] == expected+copies, f"case {index} station")
        require(counts["send"] == count-int(fault=="omit")+copies, "send count")
        require(counts["omit"] == (fault=="omit") and counts["corrupt"] == (fault=="corrupt")
                and counts["duplicate"] == copies, "fault injection counts")
        delays = []
        for seq, row in enumerate(rows):
            require(int(row["seq"]) == seq and int(row["test_id"]) == index, "sequence")
            require(row["send_ns"] == str(first.get(seq,"")) and row["reply_ns"] == str(last.get(seq,"")), "timestamps")
            if loss and seq == target:
                require(row["status"] == ("omitted" if fault == "omit" else "missing"), "loss classification")
            else:
                delay = (last[seq]-first[seq])/1e6
                require(0 <= delay <= float(s["deadline_ms"]) and row["status"] == "valid"
                        and delay == float(row["rtt_ms"]), "unexpected RTT or late record")
                delays.append(delay)
        valid += len(delays)
        # An unanswered transmission occupies its entire deadline, even if later replies arrived.
        end = max(last.values())
        for missing in first.keys() - last.keys():
            end = max(end, first[missing] + int(s["deadline_ms"])*1_000_000)
        duration = (end-min(first.values()))/1e9
        metrics = dict(unique_valid=expected, on_time=expected, missing=loss, duplicate=copies,
                       corrupted=int(fault=="corrupt"), unmatched=0, late=0, out_of_order=0,
                       mean_ms=statistics.mean(delays), median_ms=statistics.median(delays),
                       stddev_ms=statistics.pstdev(delays), p95_ms=sorted(delays)[math.ceil(.95*expected)-1],
                       success_pct=100*expected/count, goodput_Bps=size*expected/duration,
                       achieved_hz=(len(first)-1)*1e9/(max(first.values())-min(first.values())))
        if expected > 1:
            metrics["jitter_ms"] = statistics.mean(abs(a-b) for a,b in zip(delays,delays[1:]))
        if s["protocol"] == "modbus":
            metrics.update(modbus_writes=counts["send"], modbus_reads=expected+copies)
        if fault == "disconnect":
            require(interrupted < reconnected <= first[target], "recovery order")
            metrics["recovery_s"] = (last[target]-interrupted)/1e9
        for field, value in metrics.items():
            require(math.isclose(float(s[field]), value, abs_tol=1e-9), f"case {index} {field}")
    return f"{root.name}: {len(summaries)} runs, {total} slots, {valid} unique replies"


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Supply one or more experiment folder names under results/offline")
    for name in sys.argv[1:]:
        print(audit(ROOT/name))
