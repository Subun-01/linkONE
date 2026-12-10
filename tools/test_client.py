#!/usr/bin/env python3
"""Throwaway test client for engined. Speaks the wire protocol from engine/protocol.h.

Usage:
  test_client.py circle        move the cursor in 2 circles (120 Hz)
  test_client.py click         left click
  test_client.py type          type "hello" using Linux keycodes
  test_client.py hold-and-die  press left button, then exit WITHOUT releasing it
  test_client.py bad           send a malformed message (engine should drop us)

Set ENGINE_SOCKET to override the socket path.
"""
import math
import os
import socket
import struct
import sys
import time

# Message builders: the struct formats mirror the packed C++ structs exactly.
MOVE, BUTTON, SCROLL, KEY, RELEASE_ALL = 1, 2, 3, 4, 5
LEFT, RIGHT, MIDDLE = 0, 1, 2


def move(dx, dy):
    return struct.pack("<Bhh", MOVE, dx, dy)


def button(which, down):
    return struct.pack("<BBB", BUTTON, which, 1 if down else 0)


def scroll(v, h=0):
    return struct.pack("<Bhh", SCROLL, v, h)


def key(code, down):
    return struct.pack("<BHB", KEY, code, 1 if down else 0)


def release_all():
    return struct.pack("<B", RELEASE_ALL)


# Linux keycodes from linux/input-event-codes.h (US QWERTY layout positions)
KEYS = {"h": 35, "e": 18, "l": 38, "o": 24}


def connect():
    path = os.environ.get(
        "ENGINE_SOCKET",
        os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "phone-remote", "engine.sock"),
    )
    s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    s.connect(path)
    return s


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "circle"
    s = connect()

    if mode == "circle":
        radius, steps = 150, 240
        px, py = radius, 0
        for i in range(1, 2 * steps + 1):
            a = 2 * math.pi * i / steps
            x, y = round(radius * math.cos(a)), round(radius * math.sin(a))
            s.send(move(x - px, y - py))
            px, py = x, y
            time.sleep(1 / 120)
    elif mode == "click":
        s.send(button(LEFT, True))
        s.send(button(LEFT, False))
    elif mode == "type":
        for ch in "hello":
            s.send(key(KEYS[ch], True))
            s.send(key(KEYS[ch], False))
            time.sleep(0.05)
    elif mode == "hold-and-die":
        s.send(button(LEFT, True))
        time.sleep(0.2)
        os._exit(0)  # no release, no close(): the engine must clean up
    elif mode == "bad":
        s.send(b"\x01\x02\x03")  # MOVE must be exactly 5 bytes
        time.sleep(0.2)
        try:
            s.send(move(1, 1))
            print("still connected (unexpected)")
        except OSError as e:
            print("engine dropped us as expected:", e)
    else:
        sys.exit(__doc__)
    s.close()


if __name__ == "__main__":
    main()
