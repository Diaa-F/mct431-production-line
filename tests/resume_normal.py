"""Resume the numbered physical campaign logs. Never replace a completed measurement."""
import argparse
import asyncio
import itertools
import re
import sys
from verify_matrix import OUT, PROTOCOLS, verify
from physical_atr import main

FAULTS = ("omit","duplicate","corrupt","disconnect")

def pending(faults=False):
    if not __debug__:
        raise RuntimeError("Verification requires assertions")
    done = set()
    plan = list(itertools.product(FAULTS if faults else ("normal",),PROTOCOLS,(16,64,128),(10,50),(1,2,3)))
    prefix = "faults" if faults else "matrix"
    for log in sorted(OUT.glob(prefix+"-[0-9][0-9].log")):
        for key in re.findall(r"^\w+ ([0-9a-f]{32}) ",log.read_text(encoding="utf-8-sig"),re.M):
            row = verify(key)
            condition = (row["fault"],row["protocol"],int(row["payload_bytes"]),
                         int(row["requested_hz"]),int(row["repetition"]))
            if condition not in plan or condition in done:
                raise ValueError(f"Unexpected or repeated condition {condition}")
            done.add(condition)
    todo = [x for x in plan if x not in done]
    print("Verified",len(done),"remaining",len(todo),"next",todo[:1],flush=True)
    return done,todo

if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--run",action="store_true")
    parser.add_argument("--faults",action="store_true")
    args = parser.parse_args()
    done,todo = pending(args.faults)
    if args.run and todo:
        if sys.platform=="win32":
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        settings = argparse.Namespace(port="COM3",host="192.168.137.1",production_check=False,
                     matrix=True,fault=FAULTS if args.faults else ["normal"],protocol=PROTOCOLS,count=500,
                     check_acl=args.faults and not done)
        asyncio.run(main(settings,done))

