#!/usr/bin/env python3
"""End-to-end test client for the WebSocket server (acts like the phone will).

Usage (run inside the server's virtualenv, which has `websockets`):
  ws_test_client.py pair 123456        pair with the PIN; saves the token to .test_token
  ws_test_client.py circle             authenticate and draw 2 circles
  ws_test_client.py click              left click
  ws_test_client.py hold-and-die       press left button, then drop the TCP connection
  ws_test_client.py ping               round-trip latency over 100 pings
  ws_test_client.py badtoken           expect rejection
  ws_test_client.py garbage            authenticate, then send a malformed frame

Environment: WS_URL (default ws://127.0.0.1:8765; start the server with --insecure-http for it), TOKEN_FILE (default .test_token)
"""
import asyncio
import json
import math
import os
import statistics
import struct
import sys
import time

import websockets

URL = os.environ.get("WS_URL", "ws://127.0.0.1:8765")
TOKEN_FILE = os.environ.get("TOKEN_FILE", ".test_token")


def move(dx, dy):
    return struct.pack("<Bhh", 1, dx, dy)


def button(which, down):
    return struct.pack("<BBB", 2, which, 1 if down else 0)


async def handshake(ws, first):
    await ws.send(json.dumps(first))
    reply = json.loads(await ws.recv())
    return reply


async def authed():
    token = open(TOKEN_FILE).read().strip()
    ws = await websockets.connect(URL, compression=None)
    reply = await handshake(ws, {"t": "auth", "token": token})
    if reply.get("t") != "ready":
        sys.exit(f"auth failed: {reply}")
    return ws


async def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else sys.exit(__doc__)

    if mode == "pair":
        async with websockets.connect(URL, compression=None) as ws:
            reply = await handshake(ws, {"t": "pair", "pin": sys.argv[2], "name": "test client"})
            if reply.get("t") != "paired":
                sys.exit(f"pairing failed: {reply}")
            open(TOKEN_FILE, "w").write(reply["token"])
            print("paired; token saved to", TOKEN_FILE, "| next:", json.loads(await ws.recv()))
        return

    if mode == "badtoken":
        async with websockets.connect(URL, compression=None) as ws:
            print("reply:", await handshake(ws, {"t": "auth", "token": "not-a-real-token"}))
            try:
                await ws.recv()
            except websockets.ConnectionClosed as exc:
                print("closed with code", exc.rcvd.code if exc.rcvd else None)
        return

    ws = await authed()
    if mode == "circle":
        radius, steps = 150, 240
        px, py = radius, 0
        for i in range(1, 2 * steps + 1):
            a = 2 * math.pi * i / steps
            x, y = round(radius * math.cos(a)), round(radius * math.sin(a))
            await ws.send(move(x - px, y - py))
            px, py = x, y
            await asyncio.sleep(1 / 120)
        await ws.close()
    elif mode == "click":
        await ws.send(button(0, True))
        await ws.send(button(0, False))
        await ws.close()
    elif mode == "hold-and-die":
        await ws.send(button(0, True))
        await asyncio.sleep(0.2)
        ws.transport.abort()  # drop the TCP connection with no close handshake
        print("connection dropped while the button was held")
    elif mode == "ping":
        times = []
        for n in range(100):
            t0 = time.perf_counter()
            await ws.send(json.dumps({"t": "ping", "n": n}))
            json.loads(await ws.recv())
            times.append((time.perf_counter() - t0) * 1000)
        times.sort()
        print(f"ping RTT ms: median {statistics.median(times):.2f}, p99 {times[98]:.2f}, max {times[-1]:.2f}")
        await ws.close()
    elif mode == "garbage":
        await ws.send(b"\x01\x02\x03")
        try:
            print("reply:", await ws.recv())
            await ws.recv()
        except websockets.ConnectionClosed as exc:
            print("closed with code", exc.rcvd.code if exc.rcvd else None)
    else:
        sys.exit(__doc__)


asyncio.run(main())
