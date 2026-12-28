"""Socket-free timing check for the shared scheduler using only pySerial's virtual ports."""
from contextlib import ExitStack
from pathlib import Path
import csv
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from benchmark.atr import encode
from benchmark.runner import Measurements, matrix, wait_seconds
from protocols.offline import Link

if __name__ == "__main__":
    output = ROOT/"results/offline"/("serial-timing-" + uuid4().hex)
    output.mkdir(parents=True)
    print(output, flush=True)
    with (output/"summary.csv").open("x", newline="", encoding="utf8") as file:
        for case in matrix(["serial"], [128], repetitions=1):
            m = Measurements(case)
            with ExitStack() as stack:
                link = Link(m.station, m.reply)
                link.serial(stack)
                records = [encode(case.test_id, s, case.size) for s in range(case.count)]
                start = time.perf_counter_ns()
                for seq, data in enumerate(records):
                    delay = wait_seconds(start, seq, case.rate, time.perf_counter_ns())
                    if delay:
                        time.sleep(delay)
                    m.request(time.perf_counter_ns(), seq, data)
                    link.serial_exchange(data)
            folder = output/f"{case.test_id:04d}"
            folder.mkdir()
            m.save(folder)
            result = m.summary()
            if case.test_id == 1:
                writer = csv.DictWriter(file, fieldnames=result.keys())
                writer.writeheader()
            writer.writerow(result)
            file.flush()
            print(case.rate, result["achieved_hz"], result["on_time"], flush=True)
            assert result["on_time"] == case.count and abs(result["achieved_hz"]/case.rate - 1)<.05
    (output/"COMPLETE").touch()
