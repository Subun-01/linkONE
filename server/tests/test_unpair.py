"""A phone removing its own pairing."""
import asyncio
import json

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from linkONE.auth import AuthManager
from linkONE.ws_server import Server
from test_keyboard_server import FakeEngine


def test_unpair_revokes_the_token_and_closes_all_sessions_of_that_device_only(tmp_path):
    async def main():
        auth = AuthManager(tmp_path / "state")
        server = Server(auth, FakeEngine())
        async with serve(server.handler, "127.0.0.1", 0, compression=None) as s:
            url = f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}"

            async def pair(name):
                ws = await connect(url)
                await ws.send(json.dumps({"t": "pair", "pin": auth.open_pairing_window(), "name": name}))
                token = json.loads(await ws.recv())["token"]
                await ws.recv()
                return ws, token

            async def login(token):
                ws = await connect(url)
                await ws.send(json.dumps({"t": "auth", "token": token}))
                return ws, json.loads(await ws.recv())

            a1, token_a = await pair("A")
            b, token_b = await pair("B")
            a2, r = await login(token_a)           # same phone, second tab
            assert r["t"] == "ready"

            await a1.send(json.dumps({"t": "unpair"}))
            assert json.loads(await a1.recv()) == {"t": "unpaired"}
            for ws in (a1, a2):
                try:
                    while True:
                        await ws.recv()
                except ConnectionClosed as exc:
                    assert exc.rcvd.code == 4001
            assert [d["name"] for d in auth.devices()] == ["B"]

            again, r = await login(token_a)         # the old token is dead
            assert r == {"t": "error", "code": "bad_token"}
            await again.close()

            await b.send(json.dumps({"t": "ping", "n": 1}))   # the other phone is untouched
            assert json.loads(await b.recv())["t"] == "pong"
            await b.close()

    asyncio.run(main())
