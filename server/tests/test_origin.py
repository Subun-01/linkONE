"""Cross-site WebSocket hijacking: a browser page from another site must be refused."""
import asyncio

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import InvalidStatus

from linkONE import net
from linkONE.auth import AuthManager
from linkONE.ws_server import Server
from test_keyboard_server import FakeEngine


def attempt(tmp_path, origin):
    """Open a WebSocket with the given Origin header (None = header absent)."""
    async def main():
        server = Server(AuthManager(tmp_path / "state"), FakeEngine())
        async with serve(server.handler, "127.0.0.1", 0, compression=None,
                         origins=net.allowed_origins(8765, ["192.168.1.20"], "http")) as s:
            port = s.sockets[0].getsockname()[1]
            kwargs = {} if origin is None else {"origin": origin}
            async with connect(f"ws://127.0.0.1:{port}", **kwargs):
                return "accepted"
    return asyncio.run(main())


@pytest.mark.parametrize("origin", [None, "http://192.168.1.20:8765", "http://linkone.local:8765"])
def test_own_origins_and_headerless_clients_are_accepted(tmp_path, origin):
    assert attempt(tmp_path, origin) == "accepted"


@pytest.mark.parametrize("origin", [
    "https://evil.example", "http://evil.example:8765", "http://192.168.1.20:9999",
    "http://192.168.1.21:8765", "null", "http://192.168.1.20:8765.evil.example",
])
def test_foreign_origins_are_refused_with_403(tmp_path, origin):
    with pytest.raises(InvalidStatus) as exc:
        attempt(tmp_path, origin)
    assert exc.value.response.status_code == 403
