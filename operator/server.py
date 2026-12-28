"""Operator Interface Server.
Provides HTTP REST endpoints and WebSocket live streaming to the web dashboard.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Optional

# Add gateway folder to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import uvicorn
import socket

from console_auth import COOKIE, CONFIG, install, same_origin, valid
from gateway.gateway import Gateway
from protocols.live_mqtt import broker, operator_loop, audit
from benchmark.hardware import Hardware
from benchmark.history import history, artifact
from contextlib import asynccontextmanager
from typing import Literal
from fastapi import HTTPException
from pydantic import ConfigDict

hardware = None
benchmark_task = None


async def mqtt_command(operation, payload):
    model = BatchStartRequest if operation == "start" else CommandRequest
    req = model.model_validate(payload, strict=True)
    if set(payload) != set(model.model_fields):
        raise ValueError
    g = gateway_instance
    if operation == "start":
        ok = await asyncio.to_thread(g.start_batch,req.command_id,req.target_count,req.cycle_time_ms,
                                     req.inspection_time_ms,req.rule_N,req.rule_K)
    else:
        ok = await asyncio.to_thread(getattr(g,operation+"_batch"),req.command_id)
    return dict(command_id=req.command_id,operation=operation,success=ok,state=g.state)


@asynccontextmanager
async def lifespan(app):
    global hardware
    g = gateway_instance
    async with broker(g.tcp_link.host) as client:
        hardware = Hardware(g,client)
        task = asyncio.create_task(operator_loop(client,g,mqtt_command))
        try:
            yield
        finally:
            active = [t for t in (task,benchmark_task) if t]
            for t in active:
                t.cancel()
            await asyncio.gather(*active,return_exceptions=True)
            g.stop()


app = FastAPI(lifespan=lifespan, title="Industrial Manufacturing Network - Operator Interface")

install(app)

# Static files path
STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

gateway_instance: Optional[Gateway] = None
connected_websockets = set()
loop: Optional[asyncio.AbstractEventLoop] = None


class BatchStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: int = Field(ge=1, le=65535)
    target_count: int = Field(default=20, ge=1, le=10000)
    cycle_time_ms: int = Field(default=600, ge=50, le=60000)
    inspection_time_ms: int = Field(default=400, ge=50, le=60000)
    rule_N: int = Field(default=3, ge=1, le=65535)
    rule_K: int = Field(default=0, ge=0, le=65535)


class CommandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: int = Field(ge=1, le=65535)


@app.get("/")
async def get_index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/status")
async def get_status():
    if gateway_instance:
        return gateway_instance.get_status()
    return {"error": "Gateway not initialized"}


@app.get("/api/export-csv")
@app.get("/api/export/csv")
async def export_csv():
    if not gateway_instance:
        return Response(content="Gateway not initialized", status_code=500)
    csv_content = gateway_instance.generate_csv()
    filename = f"batch_{gateway_instance.batch_id}_{gateway_instance.session}_results.csv"
    print(f"📥 [REST API] Exporting batch measurement data as CSV ({len(gateway_instance.job_history)} records)", flush=True)
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-cache"
        }
    )


@app.post("/api/start")
async def start_batch(req: BatchStartRequest):
    if not gateway_instance:
        return {"error": "Gateway not initialized"}
    print(f"\n📥 [REST API] Received START BATCH command #{req.command_id}:", flush=True)
    print(f"   • Target Batch: {req.target_count} parts", flush=True)
    print(f"   • Production Cycle (T_prod): {req.cycle_time_ms} ms", flush=True)
    print(f"   • Inspection Time (T_insp):  {req.inspection_time_ms} ms", flush=True)
    print(f"   • Inspection Rule: Reject if (part_id + {req.rule_K}) mod {req.rule_N} == 0", flush=True)

    ok = gateway_instance.start_batch(
        command_id=req.command_id,
        target=req.target_count,
        cycle_ms=req.cycle_time_ms,
        insp_ms=req.inspection_time_ms,
        N=req.rule_N,
        K=req.rule_K
    )
    print(f"   ▶ Gateway Response: {'ACCEPTED (RUNNING)' if ok else 'REJECTED'} (State: {gateway_instance.state})\n", flush=True)
    return {"success": ok, "status": gateway_instance.get_status()}


@app.post("/api/pause")
async def pause_batch(req: CommandRequest):
    if not gateway_instance:
        return {"error": "Gateway not initialized"}
    print(f"\n📥 [REST API] Received PAUSE command #{req.command_id}", flush=True)
    ok = gateway_instance.pause_batch(req.command_id)
    print(f"   ▶ Gateway Response: {'PAUSED' if ok else 'REJECTED'} (State: {gateway_instance.state})\n", flush=True)
    return {"success": ok, "status": gateway_instance.get_status()}


@app.post("/api/resume")
async def resume_batch(req: CommandRequest):
    if not gateway_instance:
        return {"error": "Gateway not initialized"}
    print(f"\n📥 [REST API] Received RESUME command #{req.command_id}", flush=True)
    ok = gateway_instance.resume_batch(req.command_id)
    print(f"   ▶ Gateway Response: {'RESUMED' if ok else 'REJECTED'} (State: {gateway_instance.state})\n", flush=True)
    return {"success": ok, "status": gateway_instance.get_status()}


@app.post("/api/stop")
async def stop_batch(req: CommandRequest):
    if not gateway_instance:
        return {"error": "Gateway not initialized"}
    print(f"\n📥 [REST API] Received STOP command #{req.command_id}", flush=True)
    ok = gateway_instance.stop_batch(req.command_id)
    print(f"   ▶ Gateway Response: {'STOPPED' if ok else 'REJECTED'} (State: {gateway_instance.state})\n", flush=True)
    return {"success": ok, "status": gateway_instance.get_status()}


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    global loop
    token = websocket.cookies.get(COOKIE)
    if websocket.url.scheme!="wss" or not same_origin(websocket) or not valid(token):
        await websocket.close(code=1008)
        return
    loop = asyncio.get_running_loop()
    await websocket.accept()
    connected_websockets.add(websocket)
    client_host = websocket.client.host if websocket.client else "unknown"
    print(f"🔗 [WebSocket] Operator dashboard connected from {client_host}", flush=True)
    try:
        # Send initial status
        if gateway_instance:
            await websocket.send_text(json.dumps(gateway_instance.get_status()))
        while valid(token):
            # Keep connection open
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=2)
            except asyncio.TimeoutError:
                if valid(token) and gateway_instance:
                    await websocket.send_text(json.dumps(gateway_instance.get_status()))
        connected_websockets.discard(websocket)
        await websocket.close(code=1008)
    except WebSocketDisconnect:
        connected_websockets.discard(websocket)
        print(f"🔌 [WebSocket] Operator dashboard disconnected from {client_host}", flush=True)
    except Exception:
        connected_websockets.discard(websocket)


class Mode(BaseModel):
    mode: Literal["production","benchmark"]


class Experiment(BaseModel):
    protocol: Literal["serial","tcp","udp","mqtt0","mqtt1","modbus"]
    size: Literal[16,64,128]
    rate: Literal[10,50]
    repetition: Literal[1,2,3] = 1


def testing():
    return benchmark_task is not None and not benchmark_task.done()


@app.post("/api/mode")
async def mode(req: Mode):
    g = gateway_instance
    with g.lock:
        if testing() or g.state != "IDLE":
            raise HTTPException(409,"Finish or stop the active batch or experiment first.")
        if req.mode == "benchmark":
            g.run_dir = None
            g.serial_link.trace = None
        g.mode = req.mode
        g._notify_update()
        return g.get_status()


@app.post("/api/benchmark")
async def benchmark(req: Experiment):
    global benchmark_task
    g = gateway_instance
    with g.lock:
        if g.mode != "benchmark" or g.state != "IDLE" or not g._ready() or testing():
            raise HTTPException(409,"Select benchmark mode and wait for both stations.")
        g.benchmark = dict(status="starting",total=500,seq=0)
        g._notify_update()
        async def perform():
            try:
                await hardware.execute(**req.model_dump())
            except Exception as exc:
                if g.benchmark.get("status") != "aborted":
                    g.benchmark = dict(status="aborted", error=str(exc))
                    g.add_log(f"Benchmark aborted: {exc}")
        benchmark_task = asyncio.create_task(perform())
        return g.get_status()


@app.post("/api/benchmark/cancel")
async def cancel():
    if testing():
        benchmark_task.cancel()
        await asyncio.gather(benchmark_task,return_exceptions=True)
        if gateway_instance.benchmark.get("status") == "starting":
            gateway_instance.benchmark = dict(status="aborted", error="Cancelled")
            gateway_instance.add_log("Benchmark cancelled before start")
    return gateway_instance.get_status()


@app.get("/api/benchmark/history")
def benchmark_history(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return history()


@app.get("/api/benchmark/history/{ident}/{kind}")
def saved_artifact(ident: str, kind: Literal["summary","records","events"]):
    path = artifact(ident, kind)
    if not path or not artifact(ident, "summary"):
        raise HTTPException(404, "No saved benchmark")
    return FileResponse(path, filename=f"{ident}-{kind}.csv")


@app.get("/api/benchmark/export/{kind}")
async def export_benchmark(kind: Literal["summary","records","events"]):
    ident = gateway_instance.benchmark.get("run_id")
    if not ident:
        raise HTTPException(404,"No completed run")
    path = STATIC_DIR.parents[1]/"results"/"raw"/ident/(kind+".csv")
    return FileResponse(path,filename=f"{ident}-{kind}.csv")


def broadcast_state(data: dict):
    if not connected_websockets or loop is None or not loop.is_running():
        return
    msg = json.dumps(data)
    for ws in list(connected_websockets):
        if not valid(ws.cookies.get(COOKIE)):
            continue
        try:
            future = asyncio.run_coroutine_threadsafe(ws.send_text(msg), loop)
            future.add_done_callback(lambda f, socket=ws: connected_websockets.discard(socket) if f.exception() else None)
        except Exception:
            connected_websockets.discard(ws)


def main():
    global gateway_instance
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="MCT431 Industrial Networks Gateway & Operator Server")
    parser.add_argument("--station-host", default="127.0.0.1", help="TCP bind address for B")
    parser.add_argument("--host", default="127.0.0.1", help="Operator HTTPS address")
    parser.add_argument("--port-a", default=None, help="Serial COM port for ESP32 A (e.g. COM3)")
    parser.add_argument("--tcp-port", type=int, default=5000, help="TCP port for ESP32 B (default: 5000)")
    parser.add_argument("--web-port", type=int, default=8000, help="HTTPS web dashboard port (default: 8000)")
    parser.add_argument("--queue-cap", type=int, default=10, help="Max inspection queue capacity (default: 10)")
    args = parser.parse_args()

    # Initialize Gateway
    gateway_instance = Gateway(serial_port=args.port_a, tcp_port=args.tcp_port, queue_capacity=args.queue_cap, host=args.station_host)
    gateway_instance.tcp_link.secure = True
    gateway_instance.on_state_update = broadcast_state
    gateway_instance.start()

    print(f"Operator URL https://{args.host}:{args.web_port}")
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.web_port,
        proxy_headers=False,ssl_certfile=str(CONFIG/"web.local.pem"),
        ssl_keyfile=str(CONFIG/"web-key.local.pem")))
    asyncio.run(server.serve())


if __name__ == "__main__":
    main()
