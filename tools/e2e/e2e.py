#!/usr/bin/env python3
"""End-to-end test: the REAL server (TLS) + the REAL engine in --dry-run, driven two ways.

  1. protocol level: a Python WSS client (pairing, keys, media, hold-to-confirm system actions
     with FAKE loginctl/systemctl, Origin refusal, held input released on disconnect)
  2. browser level: headless Chrome with REAL touch events through the DevTools protocol:
     pair with the PIN form, drag the trackpad, tap Media > play/pause.

Nothing here touches the real /dev/uinput or your real config: everything lives in a temp dir.

    python tools/e2e/e2e.py            # needs: built engine/engined, server venv, openssl
    python tools/e2e/e2e.py --no-browser

Environment: CHROME (path to chrome; default: google-chrome), PYTHON (default: this interpreter).
Exit code 0 only if every check passed.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESULTS: list[tuple[bool, str]] = []


def check(ok: bool, what: str) -> None:
    RESULTS.append((bool(ok), what))
    print(f"  [{'PASS' if ok else 'FAIL'}] {what}", flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def read(path: Path) -> str:
    return path.read_text() if path.exists() else ""


async def wait_for(cond, timeout=5.0, step=0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(step)
    return cond()


class Stack:
    """Engine (dry-run) + server in a temp dir, with fake lock/suspend commands first on PATH."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.port = free_port()
        self.procs: list[subprocess.Popen] = []
        (tmp / "cfg").mkdir()
        (tmp / "run").mkdir()
        (tmp / "bin").mkdir()
        for cmd in ("loginctl", "systemctl"):
            f = tmp / "bin" / cmd
            f.write_text(f'#!/bin/sh\necho "{cmd} $@" >> "{tmp}/fake_cmds.log"\n')
            f.chmod(0o755)
        self.env = {**os.environ, "XDG_CONFIG_HOME": str(tmp / "cfg"), "XDG_RUNTIME_DIR": str(tmp / "run"),
                    "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}"}
        self.engine_log, self.server_log = tmp / "engine.log", tmp / "server.log"
        self.ca = tmp / "cfg" / "linkone" / "tls" / "ca.crt"
        (tmp / "cfg" / "linkone").mkdir(parents=True)
        deck = tmp / "cfg" / "linkone" / "macros.json"
        deck.write_text(json.dumps({"macros": [
            {"id": "copy", "label": "Copy", "keys": ["ctrl+c"]},
            {"id": "close", "label": "Close", "keys": ["alt+f4"], "confirm": True}]}))
        deck.chmod(0o600)

    def start(self) -> None:
        eng = ROOT / "engine" / "engined"
        if not eng.exists():
            sys.exit("engine/engined is not built: run  make -C engine")
        sock = self.tmp / "run" / "e.sock"
        self.procs.append(subprocess.Popen([str(eng), "--dry-run", "--socket", str(sock)],
                                           stdout=open(self.engine_log, "w"), stderr=subprocess.STDOUT))
        time.sleep(0.4)
        py = os.environ.get("PYTHON", sys.executable)
        self.procs.append(subprocess.Popen(
            [py, "-m", "linkONE", "--port", str(self.port), "--no-mdns", "--engine-socket", str(sock),
             "--control-socket", str(self.tmp / "run" / "c.sock"), "--web-root", str(ROOT / "web"),
             "--mirror-source", "test"],
            env=self.env, cwd=ROOT / "server", stdout=open(self.server_log, "w"), stderr=subprocess.STDOUT))

    async def ready(self) -> str:
        ok = await wait_for(lambda: "server listening" in read(self.server_log) and "PAIRING PIN" in read(self.server_log), 10)
        assert ok, "server did not start:\n" + read(self.server_log)
        return re.search(r"PIN: (\d{6})", read(self.server_log)).group(1)

    def new_pin(self) -> str:
        """The server prints a fresh PIN on SIGUSR1 (documented in __main__.py)."""
        before = len(re.findall(r"PIN: \d{6}", read(self.server_log)))
        self.procs[-1].send_signal(signal.SIGUSR1)
        end = time.monotonic() + 5
        while time.monotonic() < end:
            pins = re.findall(r"PIN: (\d{6})", read(self.server_log))
            if len(pins) > before:
                return pins[-1]
            time.sleep(0.05)
        raise RuntimeError("no new PIN appeared")

    def ev_lines(self) -> list[str]:
        return [ln for ln in read(self.engine_log).splitlines() if ln.startswith("EV ")]

    def stop(self) -> None:
        for p in reversed(self.procs):
            p.terminate()
        for p in self.procs:
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()


# --------------------------------------------------------------------------- protocol level
async def protocol_checks(st: Stack, pin: str) -> None:
    from websockets.asyncio.client import connect
    from websockets.exceptions import InvalidStatus

    print("protocol level", flush=True)
    ctx = ssl.create_default_context(cafile=str(st.ca))
    url = f"wss://127.0.0.1:{st.port}"

    async with connect(url, ssl=ctx) as ws:
        await ws.send(json.dumps({"t": "pair", "pin": pin, "name": "e2e"}))
        check(json.loads(await ws.recv())["t"] == "paired", "pairing with the PIN over WSS")
        check(json.loads(await ws.recv())["t"] == "ready", "server says ready")

        before = len(st.ev_lines())
        await ws.send(json.dumps({"t": "key", "name": "playpause", "mods": []}))
        check(await wait_for(lambda: any("code=164 value=1" in x for x in st.ev_lines()[before:])),
              "media key play/pause reaches the engine as keycode 164")

        await ws.send(json.dumps({"t": "system", "action": "suspend"}))
        r = json.loads(await ws.recv())
        check(r.get("error") == "not_armed", "suspend without a hold is refused")
        await ws.send(json.dumps({"t": "system_arm", "action": "suspend"}))
        await asyncio.sleep(1.0)
        await ws.send(json.dumps({"t": "system", "action": "suspend"}))
        check(json.loads(await ws.recv()).get("error") == "too_soon", "a 1 s hold is refused")
        await ws.send(json.dumps({"t": "system_arm", "action": "suspend"}))
        await asyncio.sleep(3.05)
        await ws.send(json.dumps({"t": "system", "action": "suspend"}))
        check(json.loads(await ws.recv()).get("ok") is True, "a 3 s hold is accepted")
        await ws.send(json.dumps({"t": "system", "action": "lock"}))
        json.loads(await ws.recv())
        cmds = read(st.tmp / "fake_cmds.log").split("\n")
        check("systemctl suspend" in cmds and "loginctl lock-session" in cmds
              and not any("poweroff" in c for c in cmds), "the fixed commands ran (fake binaries), nothing else")

        # hold a mouse button, then vanish: the engine must release it (principle 4)
        mark = len(st.ev_lines())
        await ws.send(bytes([2, 0, 1]))   # MSG_BUTTON, left, down
        await wait_for(lambda: any("code=272 value=1" in x for x in st.ev_lines()[mark:]))
        down = any("code=272 value=1" in x for x in st.ev_lines()[mark:])
    check(down and await wait_for(lambda: any("code=272 value=0" in x for x in st.ev_lines()[mark:])),
          "a held mouse button is released when the phone disconnects")

    try:
        async with connect(url, ssl=ctx, origin="https://evil.example"):
            check(False, "a foreign Origin is refused")
    except InvalidStatus as exc:
        check(exc.response.status_code == 403, "a foreign Origin is refused with 403 (Origin allowlist is wired in)")

    try:
        urllib.request.urlopen(f"http://127.0.0.1:{st.port}/", timeout=3)
        check(False, "plain HTTP is not served")
    except Exception:
        check(True, "plain HTTP is not served")
    try:
        urllib.request.urlopen(f"https://127.0.0.1:{st.port}/", context=ssl.create_default_context(), timeout=3)
        check(False, "a client that does not trust the CA is refused")
    except Exception:
        check(True, "a client that does not trust the CA is refused")


# --------------------------------------------------------------------------- browser level
class Cdp:
    def __init__(self, ws):
        self.ws, self.n, self.pending = ws, 0, {}
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        async for raw in self.ws:
            msg = json.loads(raw)
            if "id" in msg and msg["id"] in self.pending:
                self.pending.pop(msg["id"]).set_result(msg)

    async def call(self, method, **params):
        self.n += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[self.n] = fut
        await self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        msg = await asyncio.wait_for(fut, 15)
        if "error" in msg:
            raise RuntimeError(f"{method}: {msg['error']}")
        return msg["result"]

    async def js(self, expr):
        r = await self.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        return r["result"].get("value")

    async def touch(self, kind, points):
        await self.call("Input.dispatchTouchEvent", type=kind,
                        touchPoints=[{"x": x, "y": y, "id": 1} for x, y in points])

    async def center(self, selector):
        r = await self.js(f"(()=>{{const r=document.querySelector('{selector}').getBoundingClientRect();"
                          f"return [r.x+r.width/2, r.y+r.height/2, r.width, r.height]}})()")
        return r


def spki_hash(cert: Path) -> str:
    pub = subprocess.run(["openssl", "x509", "-in", str(cert), "-pubkey", "-noout"], capture_output=True, check=True).stdout
    der = subprocess.run(["openssl", "pkey", "-pubin", "-outform", "der"], input=pub, capture_output=True, check=True).stdout
    return base64.b64encode(hashlib.sha256(der).digest()).decode()


async def browser_checks(st: Stack, pin: str) -> None:
    from websockets.asyncio.client import connect

    chrome = os.environ.get("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        print("browser level: SKIPPED (no chrome found; set CHROME=...)")
        return
    print("browser level (headless Chrome, real touch events)", flush=True)
    dbg = free_port()
    prof = st.tmp / "chrome-profile"
    proc = subprocess.Popen(
        [chrome, "--headless=new", f"--remote-debugging-port={dbg}", f"--user-data-dir={prof}", "--no-sandbox",
         "--disable-gpu", "--no-first-run", "--window-size=412,860",
         f"--ignore-certificate-errors-spki-list={spki_hash(st.tmp / 'cfg' / 'linkone' / 'tls' / 'server.crt')}",
         "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        info = None
        for _ in range(100):
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{dbg}/json/new?about:blank", method="PUT")
                info = json.load(urllib.request.urlopen(req, timeout=2))
                break
            except Exception:
                await asyncio.sleep(0.1)
        assert info, "chrome DevTools did not come up"
        async with connect(info["webSocketDebuggerUrl"], max_size=None) as raw:
            c = Cdp(raw)
            await c.call("Page.enable")
            await c.call("Emulation.setDeviceMetricsOverride", width=412, height=860, deviceScaleFactor=2, mobile=True)
            await c.call("Emulation.setTouchEmulationEnabled", enabled=True)
            await c.call("Page.navigate", url=f"https://127.0.0.1:{st.port}/")
            check(await wait_for_js(c, "!!document.getElementById('pair-form') && !document.getElementById('pair-screen').hidden", 10),
                  "the page loads over HTTPS and shows the pairing form")
            await c.js(f"document.getElementById('pin').value='{pin}';"
                       "document.getElementById('pair-form').requestSubmit();true")
            check(await wait_for_js(c, "document.getElementById('status').dataset.state==='ready' && !document.getElementById('pad-screen').hidden", 10),
                  "pairing from the page works and the status turns ready (wss through Chrome)")

            x, y, w, h = await c.center("#pad")
            mark = len(st.ev_lines())
            await c.touch("touchStart", [(x, y)])
            for i in range(1, 16):
                await c.touch("touchMove", [(x + i * 6, y + i * 3)])
                await asyncio.sleep(0.016)
            await c.touch("touchEnd", [])
            check(await wait_for(lambda: any("type=2" in e for e in st.ev_lines()[mark:])),
                  "a real touch drag on the trackpad becomes REL_X/REL_Y at the engine")

            await c.touch("touchStart", [(x, y)]); await c.touch("touchEnd", [])
            await asyncio.sleep(0.5)

            tx, ty, *_ = await c.center("#media-toggle")
            await c.touch("touchStart", [(tx, ty)]); await c.touch("touchEnd", [])
            check(await wait_for_js(c, "!document.getElementById('media').hidden", 3), "tapping Media opens the media row")
            px, py, *_ = await c.center("#media button[data-name=playpause]")
            mark = len(st.ev_lines())
            await c.touch("touchStart", [(px, py)]); await asyncio.sleep(0.05); await c.touch("touchEnd", [])
            check(await wait_for(lambda: any("code=164 value=1" in e for e in st.ev_lines()[mark:])),
                  "tapping play/pause in the page sends keycode 164 to the engine")

            async def tap(sel):
                x_, y_, *_ = await c.center(sel)
                await c.touch("touchStart", [(x_, y_)]); await asyncio.sleep(0.05); await c.touch("touchEnd", [])

            async def hold(sel, seconds):
                x_, y_, *_ = await c.center(sel)
                await c.touch("touchStart", [(x_, y_)]); await asyncio.sleep(seconds); await c.touch("touchEnd", [])

            await tap("#macros-toggle")
            check(await wait_for_js(c, "document.querySelectorAll('#macros .macrokeys button').length === 2", 3),
                  "Macros lists the PC's deck (2 buttons)")
            mark = len(st.ev_lines())
            await tap("#macros button[data-id=copy]")
            check(await wait_for(lambda: any("code=29 value=1" in e for e in st.ev_lines()[mark:])
                                 and any("code=46 value=1" in e for e in st.ev_lines()[mark:])),
                  "tapping the Copy macro sends ctrl+c")
            mark = len(st.ev_lines())
            await hold("#macros button[data-id=close]", 0.3)
            await asyncio.sleep(0.3)
            check(not any("code=62 value=1" in e for e in st.ev_lines()[mark:]),
                  "a 0.3 s hold on a confirm-macro does nothing")
            await hold("#macros button[data-id=close]", 1.3)
            check(await wait_for(lambda: any("code=62 value=1" in e for e in st.ev_lines()[mark:])),
                  "a 1 s touch hold (macro default hold_ms) sends alt+f4")
            await tap("#macros-toggle")

            if has_gstreamer():
                await mirror_checks(c, st, tap, hold)
            else:
                print("  (mirror checks skipped: no system python3-gi + GStreamer)")

            await tap("#monitor-toggle")
            check(await wait_for_js(c, "(() => { const t = document.getElementById('monitor-list').textContent;"
                                       " return /CPU\\s*\\d+%/.test(t) && /Memory/.test(t) && /Uptime/.test(t); })()", 5),
                  "Monitor shows live CPU %, memory and uptime from the PC")
            await tap("#monitor-toggle")

            await tap("#power-toggle")
            await hold("#power .syskeys button.hold:nth-child(3)", 1.5)
            await asyncio.sleep(0.5)
            check("poweroff" not in read(st.tmp / "fake_cmds.log"),
                  "a 1.5 s hold on Power off does nothing (power keeps its 3 s hold)")
            await hold("#power .syskeys button.hold:nth-child(3)", 3.3)
            check(await wait_for(lambda: "systemctl poweroff" in read(st.tmp / "fake_cmds.log"), 3),
                  "a 3 s touch hold on Power off runs the (fake) poweroff command")
            await tap("#power-toggle")

            # Unpair from the page: confirm() is answered "yes" for the test
            await c.js("window.confirm = () => true; true")
            ux, uy, *_ = await c.center("#unpair")
            await c.touch("touchStart", [(ux, uy)]); await c.touch("touchEnd", [])
            check(await wait_for_js(c, "!document.getElementById('pair-screen').hidden && "
                                       "/unpaired/.test(document.getElementById('pair-error').textContent) && "
                                       "localStorage.getItem('linkone.token') === null", 5),
                  "the Unpair button returns to the pairing screen and forgets the token")
            check(await wait_for(lambda: "unpaired itself" in read(st.server_log), 3),
                  "the server deleted that phone's pairing")
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()


def has_gstreamer() -> bool:
    return subprocess.run(["/usr/bin/python3", "-c", "import gi; gi.require_version('Gst','1.0');"
                           "from gi.repository import Gst; Gst.init(None); assert Gst.ElementFactory.find('jpegenc')"],
                          capture_output=True).returncode == 0


def abs_events(lines):
    """ABS_X / ABS_Y values (EV_ABS = type 3; type 0 lines are SYN markers, not positions)."""
    xs = [int(ln.split("value=")[1].split()[0]) for ln in lines if "type=3 code=0 value=" in ln and "dev=abs" in ln]
    ys = [int(ln.split("value=")[1].split()[0]) for ln in lines if "type=3 code=1 value=" in ln and "dev=abs" in ln]
    return xs, ys


async def mirror_checks(c, st, tap, hold) -> None:
    def left_clicks(mark):
        return [e for e in st.ev_lines()[mark:] if "code=272 value=1" in e]

    async def touch(kind, pts):
        await c.call("Input.dispatchTouchEvent", type=kind,
                     touchPoints=[{"x": x_, "y": y_, "id": i + 1} for i, (x_, y_) in enumerate(pts)])

    await tap("#mirror-toggle")
    check(await wait_for_js(c, "document.getElementById('pad').hidden && !document.getElementById('screenwrap').hidden", 3),
          "Mirror swaps the trackpad for the live screen")
    check(await wait_for_js(c, "document.getElementById('screen').width === 1024 && /fps/.test(document.getElementById('mirror-note').textContent)", 10),
          "JPEG frames arrive and are drawn (1024 wide, fps shown)")
    x, y, w, h = await c.center("#screen")
    tx, ty = x - w / 4, y + h / 4                               # 25 % across, 75 % down

    # --- screen style (default): like a phone ---------------------------------------------------
    check(await c.js("document.getElementById('touch-mode').textContent") == "Touch: screen",
          "the default touch style is the phone-like one")
    mark = len(st.ev_lines())
    await touch("touchStart", [(tx, ty)]); await asyncio.sleep(0.05); await touch("touchEnd", [])
    await wait_for(lambda: left_clicks(mark))
    xs, ys = abs_events(st.ev_lines()[mark:])
    check(len(left_clicks(mark)) == 1 and xs and abs(xs[0] - 16384) < 400 and abs(ys[0] - 49151) < 400,
          f"screen style: one tap left-clicks right there (got {xs[:1]}, {ys[:1]})")

    mark = len(st.ev_lines())
    await touch("touchStart", [(tx, ty + 30)])                  # (30 px below the 75% mark: still inside the picture)
    for i in range(1, 9):
        await touch("touchMove", [(tx, ty + 30 - i * 15)]); await asyncio.sleep(0.02)
    await touch("touchEnd", [])
    await asyncio.sleep(0.4)
    wheel = [int(e.split("value=")[1]) for e in st.ev_lines()[mark:] if "type=2 code=8 " in e]
    check(wheel and sum(wheel) < 0 and not left_clicks(mark),
          f"screen style: swiping up scrolls (wheel {sum(wheel)}) without clicking")

    mark = len(st.ev_lines())
    await touch("touchStart", [(tx, ty)]); await asyncio.sleep(0.8); await touch("touchEnd", [])
    check(await wait_for(lambda: any("code=273 value=1" in e for e in st.ev_lines()[mark:])) and not left_clicks(mark),
          "screen style: a long press right-clicks")

    mark = len(st.ev_lines())
    await touch("touchStart", [(tx, ty)]); await asyncio.sleep(0.7)
    for i in range(1, 8):
        await touch("touchMove", [(tx + i * 12, ty - i * 6)]); await asyncio.sleep(0.02)
    await touch("touchEnd", [])
    await wait_for(lambda: "EV type=1 code=272 value=0" in st.ev_lines()[mark:])
    seq = [e for e in st.ev_lines()[mark:] if "code=272" in e]
    xs, _ = abs_events(st.ev_lines()[mark:])
    check(seq == ["EV type=1 code=272 value=1", "EV type=1 code=272 value=0"] and len(xs) >= 3 and xs[-1] > xs[1],
          "screen style: long press then drag selects/drags with the button held")

    # --- switch to touchpad style and check that one too -----------------------------------------
    await tap("#touch-mode")
    check(await c.js("document.getElementById('touch-mode').textContent") == "Touch: pad", "the Touch button switches to touchpad style")
    await asyncio.sleep(0.5)

    # 1. one tap only POINTS: the pointer goes there, nothing is clicked
    mark = len(st.ev_lines())
    await touch("touchStart", [(tx, ty)]); await asyncio.sleep(0.05); await touch("touchEnd", [])
    await asyncio.sleep(0.5)
    xs, ys = abs_events(st.ev_lines()[mark:])
    check(xs and abs(xs[0] - 16384) < 400 and abs(ys[0] - 49151) < 400 and not left_clicks(mark),
          f"pad style: a single tap moves the pointer to 25%/75% but does NOT click (got {xs[:1]}, {ys[:1]})")

    # 2. resting a finger, then sliding it, never clicks
    mark = len(st.ev_lines())
    await touch("touchStart", [(tx, ty)]); await asyncio.sleep(0.8)
    for i in range(1, 6):
        await touch("touchMove", [(tx + i * 10, ty)]); await asyncio.sleep(0.02)
    await touch("touchEnd", [])
    await asyncio.sleep(0.4)
    xs, _ = abs_events(st.ev_lines()[mark:])
    check(len(xs) >= 3 and xs[-1] > xs[0] and not left_clicks(mark),
          "pad style: resting and sliding one finger moves the pointer, no click")

    # 3. double tap clicks
    await asyncio.sleep(0.6)                                    # forget the previous taps
    mark = len(st.ev_lines())
    for _ in range(2):
        await touch("touchStart", [(tx, ty)]); await asyncio.sleep(0.04); await touch("touchEnd", [])
        await asyncio.sleep(0.1)
    check(await wait_for(lambda: len(left_clicks(mark)) == 1), "pad style: a double tap left-clicks (once)")

    # 4. double tap, hold, drag = button held while moving
    await asyncio.sleep(0.6)
    mark = len(st.ev_lines())
    await touch("touchStart", [(tx, ty)]); await asyncio.sleep(0.04); await touch("touchEnd", [])
    await asyncio.sleep(0.1)
    await touch("touchStart", [(tx, ty)]); await asyncio.sleep(0.05)
    for i in range(1, 8):
        await touch("touchMove", [(tx + i * 12, ty - i * 6)]); await asyncio.sleep(0.02)
    await touch("touchEnd", [])
    await wait_for(lambda: "EV type=1 code=272 value=0" in st.ev_lines()[mark:])
    seq = [e for e in st.ev_lines()[mark:] if "code=272" in e]
    xs, _ = abs_events(st.ev_lines()[mark:])
    check(seq == ["EV type=1 code=272 value=1", "EV type=1 code=272 value=0"] and len(xs) >= 3 and xs[-1] > xs[1],
          "pad style: double tap + hold + drag presses, follows the finger, and releases")

    # 5. two-finger tap = right click
    await asyncio.sleep(0.6)
    mark = len(st.ev_lines())
    await touch("touchStart", [(tx, ty), (tx + 60, ty)]); await asyncio.sleep(0.05); await touch("touchEnd", [])
    check(await wait_for(lambda: any("code=273 value=1" in e for e in st.ev_lines()[mark:])),
          "pad style: a two-finger tap right-clicks")

    # 6. touch lock: fingers are ignored, then unlock works again
    await tap("#touch-lock")
    check(await wait_for_js(c, "document.getElementById('screenwrap').classList.contains('locked')", 2), "Lock touch turns on")
    mark = len(st.ev_lines())
    for _ in range(2):
        await touch("touchStart", [(tx, ty)]); await asyncio.sleep(0.04); await touch("touchEnd", [])
        await asyncio.sleep(0.1)
    await asyncio.sleep(0.5)
    check(not any("dev=abs" in e or "code=272" in e for e in st.ev_lines()[mark:]),
          "while locked, touches on the screen do nothing (no pointer move, no click)")
    await tap("#touch-lock")
    mark = len(st.ev_lines())
    await touch("touchStart", [(tx, ty)]); await asyncio.sleep(0.05); await touch("touchEnd", [])
    check(await wait_for(lambda: any("dev=abs" in e for e in st.ev_lines()[mark:])), "unlocking brings touch back")

    # 7. Large and full screen
    # Large helps where height is the limit: a landscape phone. (Portrait is width-limited.)
    await c.call("Emulation.setDeviceMetricsOverride", width=860, height=412, deviceScaleFactor=2, mobile=True)
    await asyncio.sleep(0.4)
    before = await c.js("document.getElementById('screen').getBoundingClientRect().height")
    await tap("#screen-large")
    await asyncio.sleep(0.3)
    after = await c.js("document.getElementById('screen').getBoundingClientRect().height")
    check(after > before * 1.3, f"Large makes the picture bigger on a landscape phone ({before:.0f}px -> {after:.0f}px tall)")
    await tap("#screen-large")
    await c.call("Emulation.setDeviceMetricsOverride", width=412, height=860, deviceScaleFactor=2, mobile=True)
    await asyncio.sleep(0.3)
    await tap("#screen-full")
    fs = await wait_for_js(c, "document.fullscreenElement === document.getElementById('screenwrap')", 3)
    check(fs, "Full screen puts the picture into browser fullscreen")
    if fs:
        await tap("#screen-full")
        await wait_for_js(c, "!document.fullscreenElement", 3)

    server_pid = str(st.procs[-1].pid)
    check(subprocess.run(["pgrep", "-P", server_pid], capture_output=True).returncode == 0,
          "while mirroring, the server has a capture child process")
    await tap("#screen-close")
    # children of the server process, not a text search (that would match this test's own command line)
    gone = await wait_for(lambda: subprocess.run(["pgrep", "-P", server_pid], capture_output=True).returncode != 0, 5)
    check(gone and await wait_for_js(c, "!document.getElementById('pad').hidden", 2),
          "Close stops the capture process and brings the trackpad back")


async def wait_for_js(c: Cdp, expr: str, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if await c.js(expr):
                return True
        except RuntimeError:
            pass
        await asyncio.sleep(0.1)
    return False


async def main(no_browser: bool) -> int:
    tmp = Path(tempfile.mkdtemp(prefix="linkone-e2e-"))
    st = Stack(tmp)
    try:
        subprocess.run([os.environ.get("PYTHON", sys.executable), "-m", "linkONE", "cert"], env=st.env,
                       cwd=ROOT / "server", capture_output=True, check=True)
        st.start()
        pin = await st.ready()
        await protocol_checks(st, pin)
        if not no_browser:
            await browser_checks(st, st.new_pin())
    finally:
        st.stop()
        shutil.rmtree(tmp, ignore_errors=True)
    failed = [w for ok, w in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-browser", action="store_true")
    sys.exit(asyncio.run(main(ap.parse_args().no_browser)))
