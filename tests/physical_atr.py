"""Use with the operator stopped. Real boards, one run per variant."""
import asyncio, sys, argparse, itertools
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from gateway.gateway import Gateway
from benchmark.hardware import Hardware
from protocols.live_mqtt import broker
from protocols.offline import VARIANTS

async def main(args, completed=()):
    g=Gateway(serial_port=args.port,host=args.host)
    g.start()
    failures=[]
    try:
        async with broker(args.host) as client:
            async with asyncio.timeout(35):
                while not g._ready():
                    await asyncio.sleep(.2)
            if getattr(args,"check_acl",False):
                from verify_operator_fault import check_acl
                await check_acl(g, client, args.host)
            if args.production_check:
                if not g.start_batch(1,6,150,250,3,1):
                    raise RuntimeError("Production check failed to start")
                async with asyncio.timeout(15):
                    while g.state=="RUNNING":
                        await asyncio.sleep(.1)
                assert g.state=="IDLE" and g.inspected_count==6
                print("Production",g.run_dir.name,g.accepted_count,g.rejected_count,flush=True)
            g.mode="benchmark"
            hw=Hardware(g,client)
            rates = (10,50) if args.matrix else (args.rate,)
            sizes = (16,64,128) if args.matrix else (args.size,)
            repeats = (1,2,3) if args.matrix else (args.repeat,)
            for fault,variant,size,rate,rep in itertools.product(args.fault,args.protocol,sizes,rates,repeats):
                if (fault,variant,size,rate,rep) in completed:
                    continue
                try:
                    s=await hw.execute(variant,size,rate,args.count,rep,fault)
                    print(variant,g.benchmark["run_id"],s,flush=True)
                    if (s["on_time"] != args.count-int(fault in ("omit","corrupt"))
                            or s["duplicate"] != int(fault=="duplicate")
                            or (fault=="disconnect" and s["recovery_s"] is None)):
                        failures.append((variant,size,rate,rep,fault))
                except Exception as exc:
                    print(variant,size,rate,rep,fault,repr(exc),flush=True)
                    raise
    finally:
        g.stop()
    if failures:
        raise SystemExit("Investigate "+str(failures))

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--production-check",action="store_true")
    p.add_argument("--matrix",action="store_true")
    p.add_argument("--fault",nargs="+",choices=("normal","omit","corrupt","duplicate","disconnect"),default=["normal"])
    p.add_argument("--port",required=True)
    p.add_argument("--host",required=True)
    p.add_argument("--count",type=int,default=500)
    p.add_argument("--rate",type=int,default=50)
    p.add_argument("--repeat",type=int,choices=(1,2,3),default=1)
    p.add_argument("--size",type=int,default=128)
    p.add_argument("--protocol",choices=VARIANTS,nargs="+",default=VARIANTS)
    if sys.platform=="win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    args=p.parse_args()
    if args.matrix and args.count!=500:
        p.error("--matrix requires 500 records")
    asyncio.run(main(args))
