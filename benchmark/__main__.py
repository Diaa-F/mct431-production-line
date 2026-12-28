"""Run only against local simulated stations. No production endpoints."""
import argparse
import asyncio
import csv
import json
import sys
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from benchmark.runner import FAULTS, SIZES, VARIANTS, matrix, run
from protocols.mqtt_local import command_check

ROOT = Path(__file__).resolve().parents[1]


def plan():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", choices=VARIANTS, nargs="+", default=VARIANTS)
    parser.add_argument("--size", type=int, choices=SIZES, nargs="+", default=SIZES)
    parser.add_argument("--rate", type=int, choices=(10,50), nargs="+", default=(10,50))
    parser.add_argument("--repeat", type=int, choices=(1,2,3), default=3)
    parser.add_argument("--fault", choices=("normal", *FAULTS, "all"), default="normal")
    parser.add_argument("--count", type=int, default=500)
    parser.add_argument("--deadline-ms", type=int, default=500)
    parser.add_argument("--fast", action="store_true", help="Unpaced functional validation only")
    parser.add_argument("--run", action="store_true", help="Execute. Default only prints plan totals.")
    parser.add_argument("--check-commands", action="store_true", help="Extra isolated MQTT authorization probe")
    args = parser.parse_args()
    faults = FAULTS if args.fault == "all" else (args.fault,)
    cases = list(matrix(args.protocol, args.size, args.rate, args.repeat, faults,
                        args.count, args.deadline_ms, not args.fast))
    print(f"Offline only | {len(cases)} runs | {len(cases)*args.count} planned records | "
          f"{'unpaced' if args.fast else 'paced'}", flush=True)
    return args, cases


async def execute(args, cases):
    root = ROOT/"results"/"offline"/uuid4().hex
    root.mkdir(parents=True)
    print(root, flush=True)
    (root/"plan.json").write_text(json.dumps(dict(source="offline", command_check=args.check_commands,
        cases=[asdict(case) for case in cases]), indent=2), encoding="utf8")
    if args.check_commands:
        events = await command_check()
        (root/"commands.log").write_text("\n".join(events)+"\n", encoding="utf8")
    with (root/"summary.csv").open("x", newline="", encoding="utf8") as file:
        writer = None
        for case in cases:
            folder = root/f"{case.test_id:04d}"
            folder.mkdir()
            summary = await run(case, folder)
            if not writer:
                writer = csv.DictWriter(file, fieldnames=summary.keys())
                writer.writeheader()
            writer.writerow(summary)
            file.flush()
            print(case.test_id, case.protocol, case.fault, summary["on_time"], "/", case.count,
                  "on time", flush=True)
    (root/"COMPLETE").touch(exist_ok=False)


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    args, cases = plan()
    if args.run:
        asyncio.run(execute(args, cases))
