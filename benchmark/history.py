"""Read completed measurements without changing the frozen campaign."""
import csv
import math
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "results/raw"


def artifact(ident, kind):
    if not re.fullmatch("[a-f0-9]{32}", ident) or kind not in ("records", "summary", "events"):
        return None
    path = RAW / ident / (kind + ".csv")
    if path.resolve() != path or not path.is_file():
        return None
    return path


def campaign_ids():
    ids = set()
    for name in ("normal", "faults"):
        path = ROOT / f"captures/hardware/matrix-{name}.csv"
        if path.exists():
            with path.open(encoding="utf-8-sig", newline="") as f:
                ids.update(row["run"] for row in csv.DictReader(f))
    return ids


@lru_cache(maxsize=2048)
def read_summary(path, stamp, size):
    with path.open(encoding="utf-8-sig", newline="") as f:
        row = next(csv.DictReader(f))
    if row["source"] != "hardware" or row["protocol"] not in {
        "serial", "tcp", "udp", "mqtt0", "mqtt1", "modbus"
    }:
        return None
    result = dict(protocol=row["protocol"], fault=row["fault"], paced=row["paced"] == "True",
                  id=path.parent.name, saved=stamp // 1000000)
    for key in ("planned payload_bytes requested_hz repetition deadline_ms unique_valid on_time "
                "late missing corrupted duplicate achieved_hz mean_ms median_ms p95_ms goodput_Bps "
                "modbus_reads modbus_writes").split():
        value = float(row[key]) if row[key] else None
        if value is not None and not math.isfinite(value):
            raise ValueError(key)
        result[key] = value
    if not result["planned"]:
        return None
    return result


def history():
    ids = campaign_ids()
    runs = []
    for path in RAW.glob("*/summary.csv"):
        try:
            if not artifact(path.parent.name, "summary"):
                continue
            stat = path.stat()
            row = read_summary(path, stat.st_mtime_ns, stat.st_size)
            if row:
                runs.append(dict(row, campaign=row["id"] in ids))
        except (OSError, KeyError, ValueError, StopIteration, csv.Error):
            continue  # Ignore partial writes. The next request retries them.
    return sorted(runs, key=lambda r: r["saved"], reverse=True)

