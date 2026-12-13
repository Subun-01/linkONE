"""Screen mirror relay: on-demand capture process, latest-frame-wins, one owner, always stopped."""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import textwrap

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from linkONE.auth import AuthManager
from linkONE.mirror import FRAME, Mirror, MirrorConfig
from linkONE.ws_server import Server
from test_keyboard_server import FakeEngine

HAS_GST = subprocess.run(["/usr/bin/python3", "-c", "import gi; gi.require_version('Gst','1.0');"
                          "from gi.repository import Gst; Gst.init(None);"
                          "assert Gst.ElementFactory.find('jpegenc')"], capture_output=True).returncode == 0

FAKE = textwrap.dedent('''
    import argparse, json, struct, sys, time
    ap = argparse.ArgumentParser(); ap.add_argument("--mode", default="frames")
    a, _ = ap.parse_known_args()
    def rec(kind, data):
        sys.stdout.buffer.write(kind + struct.pack("<I", len(data)) + data); sys.stdout.buffer.flush()
    if a.mode == "denied":
        rec(b"S", json.dumps({"state": "waiting"}).encode())
        rec(b"S", json.dumps({"state": "error", "error": "denied"}).encode()); sys.exit(1)
    if a.mode == "crash":
        rec(b"S", b'{"state": "streaming", "width": 4, "height": 3}'); sys.exit(3)
    rec(b"S", b'{"state": "streaming", "width": 4, "height": 3}')
    n = 300 if a.mode == "flood" else 10**9
    for i in range(n):
        rec(b"J", b"\\xff\\xd8" + i.to_bytes(4, "big") + b"x" * 50000 + b"\\xff\\xd9")
        if a.mode != "flood": time.sleep(0.02)
    sys.stdin.read()          # stay alive until the server closes stdin
''')


def fake_config(tmp_path, mode="frames"):
    script = tmp_path / "fake_capture.py"
    script.write_text(FAKE)
    return MirrorConfig(python=sys.executable, script=script, extra_args=["--mode", mode])


def run(tmp_path, config, scenario, phones=1):
    async def main():
        auth = AuthManager(tmp_path / "state")
        mirror = Mirror(config)
        server = Server(auth, FakeEngine(), mirror=mirror)
        async with serve(server.handler, "127.0.0.1", 0, compression=None, max_size=None) as s:
            url = f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}"
            wss = []
            for i in range(phones):
                ws = await connect(url, max_size=None)
                await ws.send(json.dumps({"t": "pair", "pin": auth.open_pairing_window(), "name": f"p{i}"}))
                await ws.recv(); await ws.recv()
                wss.append(ws)
            try:
                return await scenario(wss, mirror)
            finally:
                for ws in wss:
                    await ws.close()
    return asyncio.run(main())


async def next_json(ws, timeout=5):
    while True:
        m = await asyncio.wait_for(ws.recv(), timeout)
        if isinstance(m, str):
            return json.loads(m)


async def frames(ws, n, timeout=5):
    got = []
    while len(got) < n:
        m = await asyncio.wait_for(ws.recv(), timeout)
        if isinstance(m, bytes):
            got.append(m)
    return got


@pytest.mark.skipif(not HAS_GST, reason="needs system python3-gi + GStreamer jpegenc")
def test_real_capture_test_pattern_streams_jpeg_frames(tmp_path):
    async def scenario(wss, mirror):
        ws = wss[0]
        await ws.send(json.dumps({"t": "mirror", "on": True}))
        assert await next_json(ws) == {"t": "mirror_state", "state": "starting"}
        assert await next_json(ws) == {"t": "mirror_state", "state": "streaming", "width": 1024, "height": 576}
        got = await frames(ws, 10)
        assert all(f[0] == FRAME and f[1:3] == b"\xff\xd8" and f[-2:] == b"\xff\xd9" for f in got)
        proc = mirror._proc
        await ws.send(json.dumps({"t": "mirror", "on": False}))
        while (await next_json(ws)) != {"t": "mirror_state", "state": "off"}:
            pass
        assert proc.returncode is not None and not mirror.active
    run(tmp_path, MirrorConfig(source="test"), scenario)


def test_latest_frame_wins_under_a_slow_reader(tmp_path):
    async def scenario(wss, mirror):
        ws = wss[0]
        await ws.send(json.dumps({"t": "mirror", "on": True}))
        await next_json(ws); await next_json(ws)
        await asyncio.sleep(1.5)                     # a stalled phone: the capture floods meanwhile
        got = []
        try:
            while True:
                m = await asyncio.wait_for(ws.recv(), 1.0)
                if isinstance(m, bytes):
                    got.append(int.from_bytes(m[3:7], "big"))
        except asyncio.TimeoutError:
            pass
        assert mirror.frames_skipped > 0                # old frames were dropped, not queued
        assert len(got) < 300 and got[-1] == 299        # and the phone ends on the NEWEST frame
        assert got == sorted(got)
    run(tmp_path, fake_config(tmp_path, "flood"), scenario)


def test_second_phone_gets_busy(tmp_path):
    async def scenario(wss, mirror):
        a, b = wss
        await a.send(json.dumps({"t": "mirror", "on": True}))
        await next_json(a)
        await b.send(json.dumps({"t": "mirror", "on": True}))
        assert await next_json(b) == {"t": "mirror_state", "state": "off", "error": "busy"}
        await b.send(json.dumps({"t": "mirror", "on": False}))   # cannot stop someone else's mirror
        await asyncio.sleep(0.2)
        assert mirror.owner is not None
    run(tmp_path, fake_config(tmp_path), scenario, phones=2)


def test_disconnect_stops_the_capture_process(tmp_path):
    async def scenario(wss, mirror):
        ws = wss[0]
        await ws.send(json.dumps({"t": "mirror", "on": True}))
        await frames(ws, 3)
        proc = mirror._proc
        await ws.close()
        for _ in range(100):
            if proc.returncode is not None and not mirror.active:
                break
            await asyncio.sleep(0.05)
        assert proc.returncode is not None and not mirror.active
    run(tmp_path, fake_config(tmp_path), scenario)


def test_permission_denied_is_reported_and_cleaned_up(tmp_path):
    async def scenario(wss, mirror):
        ws = wss[0]
        await ws.send(json.dumps({"t": "mirror", "on": True}))
        assert (await next_json(ws))["state"] == "starting"
        assert await next_json(ws) == {"t": "mirror_state", "state": "waiting"}
        assert await next_json(ws) == {"t": "mirror_state", "state": "off", "error": "denied"}
        assert not mirror.active
    run(tmp_path, fake_config(tmp_path, "denied"), scenario)


def test_capture_crash_is_reported(tmp_path):
    async def scenario(wss, mirror):
        ws = wss[0]
        await ws.send(json.dumps({"t": "mirror", "on": True}))
        states = [await next_json(ws) for _ in range(3)]
        assert states[-1] == {"t": "mirror_state", "state": "off", "error": "capture_ended"}
        assert not mirror.active
    run(tmp_path, fake_config(tmp_path, "crash"), scenario)


def test_missing_interpreter_is_unavailable(tmp_path):
    async def scenario(wss, mirror):
        ws = wss[0]
        await ws.send(json.dumps({"t": "mirror", "on": True}))
        assert await next_json(ws) == {"t": "mirror_state", "state": "off", "error": "unavailable"}
    run(tmp_path, MirrorConfig(python="/nonexistent/python3"), scenario)


@pytest.mark.parametrize("msg", [{"t": "mirror"}, {"t": "mirror", "on": "yes"}, {"t": "mirror", "on": 1}])
def test_malformed_mirror_message_closes(tmp_path, msg):
    async def scenario(wss, mirror):
        ws = wss[0]
        await ws.send(json.dumps(msg))
        with pytest.raises(ConnectionClosed) as exc:
            while True:
                await ws.recv()
        assert exc.value.rcvd.code == 4002 and not mirror.active
    run(tmp_path, fake_config(tmp_path), scenario)


def test_unpair_while_mirroring_stops_it(tmp_path):
    async def scenario(wss, mirror):
        ws = wss[0]
        await ws.send(json.dumps({"t": "mirror", "on": True}))
        await frames(ws, 2)
        proc = mirror._proc
        await ws.send(json.dumps({"t": "unpair"}))
        with pytest.raises(ConnectionClosed):
            while True:
                await ws.recv()
        for _ in range(100):
            if proc.returncode is not None:
                break
            await asyncio.sleep(0.05)
        assert proc.returncode is not None and not mirror.active
    run(tmp_path, fake_config(tmp_path), scenario)


def test_capture_script_uses_only_stdlib_and_gi():
    """The capture process must never import the server package (separation of concerns)."""
    from linkONE import mirror
    src = mirror.CAPTURE_SCRIPT.read_text()
    assert "linkONE" not in src.replace("linkONE screen capture", "").replace("linkONE package", "")


def test_mirror_forget_deletes_the_remembered_permission(tmp_path, monkeypatch):
    from linkONE import cli
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    token = tmp_path / "linkone" / "mirror.token"
    token.parent.mkdir(parents=True)
    token.write_text("secret-restore-token")
    out = []
    assert cli.cmd_mirror(type("A", (), {"action": "forget"})(), out.append) == 0
    assert not token.exists() and "ask again" in out[0]
    assert cli.cmd_mirror(type("A", (), {"action": "forget"})(), out.append) == 0


def test_capture_support_reports_a_missing_interpreter():
    from linkONE import cli
    ok, why = cli.capture_support("/nonexistent/python3")
    assert not ok and "cannot run" in why


@pytest.fixture
def capture():
    """capture.py needs system gi, which the server venv deliberately lacks: load it with a stub gi
    (only its pure helper functions are exercised here; the real thing runs in the tests above)."""
    import importlib.util
    import types
    stub = types.ModuleType("gi")
    stub.require_version = lambda *a: None
    repo = types.ModuleType("gi.repository")
    for name in ("Gio", "GLib", "Gst"):
        setattr(repo, name, types.SimpleNamespace(BusType=None, Error=Exception, __getattr__=None))
    stub.repository = repo
    saved = {k: sys.modules.get(k) for k in ("gi", "gi.repository")}
    sys.modules.update({"gi": stub, "gi.repository": repo})
    try:
        spec = importlib.util.spec_from_file_location("capture_under_test", mirror_script())
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        yield mod
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


def mirror_script():
    from linkONE.mirror import CAPTURE_SCRIPT
    return CAPTURE_SCRIPT


def test_pipeline_states_width_and_height_and_never_forces_pixel_aspect_ratio(capture):
    """First real-PC bug: pixel-aspect-ratio=1/1 made videoscale fail ('integer overflow') on the
    screen stream, and width-only caps left a stretched 1280x1080 picture."""
    desc = capture.pipeline_description("portal", 1024, 15, 45, fd=7, node=42, src_size=(1920, 1080))
    assert "pixel-aspect-ratio" not in desc
    assert "video/x-raw,width=1024,height=576" in desc
    assert "pipewiresrc fd=7 path=42" in desc


@pytest.mark.parametrize("width,src,expected", [(1024, (1920, 1080), 576), (1024, (2560, 1440), 576),
                                                (1024, (1920, 1200), 640), (1024, (1080, 1920), 1820), (1024, None, None)])
def test_scaled_height_keeps_the_screen_shape(capture, width, src, expected):
    assert capture.scaled_height(width, src) == expected
