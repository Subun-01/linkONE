import asyncio
import json
import struct

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from linkONE.auth import AuthManager
from linkONE.protocol import KEY
from linkONE.ws_server import Server


class FakeEngine:
    connected = True

    def __init__(self):
        self.sent = []

    def send(self, message, droppable=False):
        self.sent.append(message)
        return True

    def keys(self):
        """[(keycode, 'down' | 'up')] for every KEY message the engine received."""
        out = []
        for m in self.sent:
            if m[0] == KEY:
                _, code, down = struct.unpack("<BHB", m)
                out.append((code, "down" if down else "up"))
        return out


def run_with_server(tmp_path, scenario):
    async def main():
        auth = AuthManager(tmp_path / "state")
        pin = auth.open_pairing_window()
        engine = FakeEngine()
        server = Server(auth, engine)
        async with serve(server.handler, "127.0.0.1", 0, compression=None) as s:
            port = s.sockets[0].getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}") as ws:
                await ws.send(json.dumps({"t": "pair", "pin": pin, "name": "test"}))
                assert json.loads(await ws.recv())["t"] == "paired"
                assert json.loads(await ws.recv())["t"] == "ready"
                return await scenario(ws, engine)

    return asyncio.run(main())


async def roundtrip(ws):
    """Wait until the server has processed everything sent so far."""
    await ws.send(json.dumps({"t": "ping", "n": 1}))
    assert json.loads(await ws.recv()) == {"t": "pong", "n": 1, "engine": True}


def test_ctrl_c_is_a_balanced_chord(tmp_path):
    async def scenario(ws, engine):
        await ws.send(json.dumps({"t": "key", "name": "c", "mods": ["ctrl"]}))
        await roundtrip(ws)
        assert engine.keys() == [(29, "down"), (46, "down"), (46, "up"), (29, "up")]

    run_with_server(tmp_path, scenario)


def test_named_key_without_modifiers(tmp_path):
    async def scenario(ws, engine):
        await ws.send(json.dumps({"t": "key", "name": "left"}))
        await roundtrip(ws)
        assert engine.keys() == [(105, "down"), (105, "up")]

    run_with_server(tmp_path, scenario)


def test_text_types_with_shift_for_capitals(tmp_path):
    async def scenario(ws, engine):
        await ws.send(json.dumps({"t": "text", "s": "Hi"}))
        await roundtrip(ws)
        assert engine.keys() == [
            (42, "down"), (35, "down"), (35, "up"), (42, "up"),   # Shift+h
            (23, "down"), (23, "up"),                             # i
        ]

    run_with_server(tmp_path, scenario)


def test_unicode_character_uses_ctrl_shift_u(tmp_path):
    async def scenario(ws, engine):
        await ws.send(json.dumps({"t": "text", "s": "é"}))
        await roundtrip(ws)
        keys = engine.keys()
        assert keys[:6] == [(29, "down"), (42, "down"), (22, "down"), (22, "up"), (42, "up"), (29, "up")]
        assert keys[6:] == [(18, "down"), (18, "up"), (10, "down"), (10, "up"), (57, "down"), (57, "up")]

    run_with_server(tmp_path, scenario)


def test_every_press_is_released(tmp_path):
    async def scenario(ws, engine):
        await ws.send(json.dumps({"t": "text", "s": "Hello, World! 123\n"}))
        await ws.send(json.dumps({"t": "key", "name": "f5", "mods": ["ctrl", "shift"]}))
        await roundtrip(ws)
        held = set()
        for code, state in engine.keys():
            (held.add if state == "down" else held.remove)(code)
        assert held == set()

    run_with_server(tmp_path, scenario)


def test_invalid_key_closes_with_protocol_error(tmp_path):
    async def scenario(ws, engine):
        await ws.send(json.dumps({"t": "key", "name": "nonsense"}))
        assert json.loads(await ws.recv())["code"] == "bad_message"
        try:
            await ws.recv()
        except ConnectionClosed as exc:
            assert exc.rcvd.code == 4002
        assert engine.keys() == []

    run_with_server(tmp_path, scenario)


def test_overlong_text_is_rejected(tmp_path):
    async def scenario(ws, engine):
        await ws.send(json.dumps({"t": "text", "s": "a" * 501}))
        assert json.loads(await ws.recv())["code"] == "bad_message"
        assert engine.keys() == []

    run_with_server(tmp_path, scenario)


def test_typing_stops_when_the_phone_disconnects(tmp_path):
    async def main():
        auth = AuthManager(tmp_path / "state")
        pin = auth.open_pairing_window()
        engine = FakeEngine()
        server = Server(auth, engine)
        async with serve(server.handler, "127.0.0.1", 0, compression=None) as s:
            port = s.sockets[0].getsockname()[1]
            ws = await connect(f"ws://127.0.0.1:{port}")
            await ws.send(json.dumps({"t": "pair", "pin": pin, "name": "t"}))
            await ws.recv(); await ws.recv()
            await ws.send(json.dumps({"t": "text", "s": "a" * 500}))
            await asyncio.sleep(0.15)
            await ws.close()
            await asyncio.sleep(1.5)  # long enough for all 500 characters, if it kept going
            keys = engine.keys()
            assert 0 < len(keys) < 1000          # typed some, then stopped
            held = set()
            for code, state in keys:
                (held.add if state == "down" else held.remove)(code)
            assert held == set()                 # and nothing was left pressed

    asyncio.run(main())
