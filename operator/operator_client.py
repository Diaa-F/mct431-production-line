"""Standalone Operator Client for the Second Laptop (Operator PC).
Connects to the Gateway PC over the network using HTTP REST and WebSockets.

Usage on Operator PC:
    python operator_client.py --gateway 192.168.1.169:8000
"""
from __future__ import annotations

import argparse
import ssl
import getpass
from pathlib import Path

def open_secure(req, timeout=5):
    req.add_header("Origin",base)
    req.add_header("Cookie",cookie)
    return urllib.request.urlopen(req,timeout=timeout,context=tls)

import json
import sys
import threading
import time
import urllib.request
import urllib.error

try:
    import websockets
    import asyncio
    HAS_WEBSOCKETS = True
except ImportError:
    HAS_WEBSOCKETS = False


def send_post(url: str, payload: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST"
    )
    try:
        with open_secure(req) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.URLError as e:
        return {"error": str(e)}


def fetch_status(base_url: str) -> dict:
    req = urllib.request.Request(f"{base_url}/api/status", method="GET")
    try:
        with open_secure(req) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.URLError as e:
        return {"error": str(e)}


def print_dashboard(data: dict):
    state = data.get("state", "UNKNOWN")
    ea = "ONLINE" if data.get("esp32_a_connected") else "OFFLINE"
    eb = "ONLINE" if data.get("esp32_b_connected") else "OFFLINE"
    target = data.get("target_count", 0)
    prod = data.get("produced_count", 0)
    q_len = data.get("queue_depth", 0)
    q_cap = data.get("queue_capacity", 10)
    insp = data.get("inspected_count", 0)
    acc = data.get("accepted_count", 0)
    rej = data.get("rejected_count", 0)

    print("\n" + "=" * 60)
    print(f"🏭 OPERATOR DASHBOARD | State: [{state}]")
    print(f"📡 Links: ESP32 A (Serial): [{ea}] | ESP32 B (TCP): [{eb}]")
    print("-" * 60)
    print(f"📦 Production: {prod} / {target} parts | Queue: {q_len} / {q_cap}")
    print(f"🔍 Inspection: {insp} inspected => Passed: {acc} | Rejected: {rej}")

    ev = data.get("last_event")
    if ev:
        print(f"⚡ Last Event: Job {ev.get('job_id')} Part {ev.get('part_id')}")
        print(f"   [1. Delivery: {ev.get('delivery', False)}] "
              f"[2. Acceptance: {ev.get('acceptance', False)}] "
              f"[3. Completion: {ev.get('completion', 'PENDING')}]")
    print("=" * 60)


async def ws_listener(ws_url: str, http_base: str):
    last_batch_saved = False
    while True:
        try:
            async with websockets.connect(ws_url, ssl=tls, origin=base, additional_headers={"Cookie":cookie}) as ws:
                print(f"[WS] Connected to Gateway live telemetry: {ws_url}")
                async for message in ws:
                    data = json.loads(message)
                    print_dashboard(data)

                    # Auto-save CSV on Operator PC when batch completes
                    target = data.get("target_count", 0)
                    prod = data.get("produced_count", 0)
                    insp = data.get("inspected_count", 0)
                    state = data.get("state", "")

                    if state == "RUNNING":
                        last_batch_saved = False
                    elif state == "IDLE" and target > 0 and prod >= target and insp >= target and not last_batch_saved:
                        last_batch_saved = True
                        try:
                            csv_req = urllib.request.Request(f"{http_base}/api/export/csv")
                            with open_secure(csv_req) as resp:
                                csv_data = resp.read().decode("utf-8")
                                local_fname = f"operator_batch_{int(time.time())}.csv"
                                with open(local_fname, "w", encoding="utf-8") as f:
                                    f.write(csv_data)
                                print(f"\n🎉 [AUTO-SAVE] Batch complete! Saved measurement data to Operator PC: {local_fname}\n")
                        except Exception as e:
                            print(f"[AUTO-SAVE Error]: {e}")

                    print("\nCommands: start | pause | resume | stop | status | csv | q")
                    print("cmd> ", end="", flush=True)
        except Exception as e:
            print(f"[WS] Connection error ({e}), retrying in 3s...")
            await asyncio.sleep(3)


def start_ws_thread(ws_url: str, http_base: str):
    if not HAS_WEBSOCKETS:
        print("[Notice] 'websockets' library not installed on this PC.")
        print("To see live updates here: pip install websockets")
        print("Or simply open the browser dashboard at the Gateway URL.")
        return

    def runner():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(ws_listener(ws_url, http_base))

    t = threading.Thread(target=runner, daemon=True)
    t.start()


def main():
    parser = argparse.ArgumentParser(description="Operator PC Client (Second Laptop)")
    parser.add_argument("--gateway", default="127.0.0.1:8000", help="Gateway IP:Port (e.g. 192.168.1.169:8000)")
    global tls, base, cookie
    parser.add_argument("--ca",default=str(Path(__file__).resolve().parents[1]/"config/console-ca.local.pem"))
    args = parser.parse_args()

    host_port = args.gateway.replace("http://", "").replace("https://", "")
    base = http_base = f"https://{host_port}"
    tls = ssl.create_default_context(cafile=args.ca)
    login = urllib.request.Request(base+"/session", data=json.dumps({"username":"operator",
        "password":getpass.getpass("Dashboard password: ")}).encode(),
        headers={"Origin":base,"Content-Type":"application/json"})
    with urllib.request.urlopen(login,context=tls,timeout=5) as reply:
        cookie=reply.headers["Set-Cookie"].split(";")[0]
    ws_base = f"wss://{host_port}/ws"

    print("=" * 60)
    print(f"🖥️ MCT431 Operator PC Client connecting to Gateway at {http_base}")
    print("=" * 60)

    # Check connection
    initial = fetch_status(http_base)
    if "error" in initial:
        print(f"⚠️ Could not reach Gateway at {http_base}: {initial['error']}")
        print("Check that:")
        print(" 1. Gateway PC is running server.py")
        print(" 2. Both laptops are on the same Wi-Fi / Ethernet")
        print(" 3. Windows Firewall on Gateway PC permits port 8000")
        print()
    else:
        print("✅ Gateway connected successfully!")
        print_dashboard(initial)

    start_ws_thread(ws_base, http_base)

    cmd_id = 100
    while True:
        try:
            line = input("\nCommands: start | pause | resume | stop | status | q\ncmd> ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            break

        if not line:
            continue
        if line == "q":
            break

        cmd_id += 1
        if line.startswith("start"):
            # Optional syntax: start [target] [cycle_ms] [insp_ms] [N] [K]
            parts = line.split()
            target = int(parts[1]) if len(parts) > 1 else 20
            cycle = int(parts[2]) if len(parts) > 2 else 600
            insp = int(parts[3]) if len(parts) > 3 else 400
            n = int(parts[4]) if len(parts) > 4 else 3
            k = int(parts[5]) if len(parts) > 5 else 0

            res = send_post(f"{http_base}/api/start", {
                "command_id": cmd_id,
                "target_count": target,
                "cycle_time_ms": cycle,
                "inspection_time_ms": insp,
                "rule_N": n,
                "rule_K": k
            })
            print(f"▶ Start result: {res}")

        elif line == "pause":
            res = send_post(f"{http_base}/api/pause", {"command_id": cmd_id})
            print(f"⏸ Pause result: {res}")

        elif line == "resume":
            res = send_post(f"{http_base}/api/resume", {"command_id": cmd_id})
            print(f"⏯ Resume result: {res}")

        elif line == "stop":
            res = send_post(f"{http_base}/api/stop", {"command_id": cmd_id})
            print(f"⏹ Stop result: {res}")

        elif line == "status":
            st = fetch_status(http_base)
            if "error" in st:
                print(f"Error: {st['error']}")
            else:
                print_dashboard(st)
        elif line == "csv":
            try:
                req = urllib.request.Request(f"{http_base}/api/export/csv")
                with open_secure(req) as resp:
                    content = resp.read().decode("utf-8")
                    filename = f"batch_results_{int(time.time())}.csv"
                    with open(filename, "w", encoding="utf-8") as f:
                        f.write(content)
                    print(f"💾 CSV successfully downloaded and saved to: {filename}")
            except Exception as e:
                print(f"Error downloading CSV: {e}")
        else:
            print("Unknown command. Available: start [target], pause, resume, stop, status, csv, q")


if __name__ == "__main__":
    main()
