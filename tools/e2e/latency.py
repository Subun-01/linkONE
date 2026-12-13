#!/usr/bin/env python3
"""Loopback latency baseline: how much does the SERVER + TLS cost, with no Wi-Fi in the way?

Starts the same temp stack as e2e.py and measures, over WSS on 127.0.0.1:
  * ping RTT: WebSocket text frame in, JSON reply out
  * move->engine: a 5-byte MOVE frame until the engine (dry-run) has printed its REL event

This is the floor. Real numbers from the phone (Wi-Fi) are always higher; put those in LATENCY.md.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import ssl
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import e2e  # noqa: E402


def pct(values, p):
    s = sorted(values)
    return s[min(len(s) - 1, int(len(s) * p))]


async def main(n: int = 1000) -> None:
    from websockets.asyncio.client import connect

    tmp = Path(tempfile.mkdtemp(prefix="linkone-e2e-"))
    st = e2e.Stack(tmp)
    try:
        e2e.subprocess.run([e2e.os.environ.get("PYTHON", sys.executable), "-m", "linkONE", "cert"], env=st.env,
                           cwd=e2e.ROOT / "server", capture_output=True, check=True)
        st.start()
        pin = await st.ready()
        ctx = ssl.create_default_context(cafile=str(st.ca))
        async with connect(f"wss://127.0.0.1:{st.port}", ssl=ctx, compression=None) as ws:
            await ws.send(json.dumps({"t": "pair", "pin": pin, "name": "latency"}))
            await ws.recv(); await ws.recv()
            for i in range(100):                                   # warm-up
                await ws.send(json.dumps({"t": "ping", "n": i})); await ws.recv()
                await asyncio.sleep(0.005)
            rtts = []
            for i in range(n):
                t0 = time.perf_counter()
                await ws.send(json.dumps({"t": "ping", "n": i}))
                await ws.recv()
                rtts.append((time.perf_counter() - t0) * 1000)
                await asyncio.sleep(0.005)        # stay under the server's 300 msg/s rate limit
            print(f"ping RTT over WSS loopback, n={n}: median {statistics.median(rtts):.2f} ms, "
                  f"p95 {pct(rtts, .95):.2f} ms, p99 {pct(rtts, .99):.2f} ms, max {max(rtts):.2f} ms")

            seen = len(st.ev_lines())
            lat = []
            for i in range(300):
                t0 = time.perf_counter()
                await ws.send(bytes([1]) + (1).to_bytes(2, "little", signed=True) + (0).to_bytes(2, "little", signed=True))
                while len(st.ev_lines()) <= seen + 1:            # REL_X event + SYN
                    await asyncio.sleep(0)
                lat.append((time.perf_counter() - t0) * 1000)
                seen = len(st.ev_lines())
                await asyncio.sleep(0.005)
            print(f"MOVE -> engine event (includes polling the log file), n=300: median {statistics.median(lat):.2f} ms, "
                  f"p95 {pct(lat, .95):.2f} ms")
    finally:
        st.stop()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
