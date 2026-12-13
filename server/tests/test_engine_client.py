import asyncio
import socket

from linkONE.engine_client import MAX_BACKLOG, EngineClient


def pair():
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    a.setblocking(False)
    b.setblocking(False)
    a.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    return a, b


def fill_until_full(client, limit=200000):
    n = 0
    while client.send(b"MOVE-", droppable=True):
        n += 1
        assert n < limit, "socket never filled"
    return n


async def drain(b, count, timeout=3.0):
    got = []
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while len(got) < count and loop.time() < end:
        try:
            got.append(b.recv(64))
        except BlockingIOError:
            await asyncio.sleep(0.005)
    return got


def test_key_messages_are_queued_not_dropped_and_keep_their_order():
    async def scenario():
        a, b = pair()
        client = EngineClient("unused")
        client._sock = a
        filled = fill_until_full(client)

        assert client.send(b"KEY-DOWN") is True          # full socket: queued
        assert client.send(b"KEY-UP") is True
        assert client.send(b"MOVE-", droppable=True) is False   # a move may not overtake them
        assert client.send(b"BTN-UP") is True

        got = await drain(b, filled + 3)
        assert got[:filled] == [b"MOVE-"] * filled
        assert got[filled:] == [b"KEY-DOWN", b"KEY-UP", b"BTN-UP"]
        assert not client._backlog

        assert client.send(b"MOVE-", droppable=True) is True   # moves flow again once drained
        client._teardown()
        b.close()

    asyncio.run(scenario())


def test_backlog_overflow_resets_the_connection_instead_of_dropping_silently():
    async def scenario():
        a, b = pair()
        client = EngineClient("unused")
        client._sock = a
        fill_until_full(client)
        results = [client.send(b"K") for _ in range(MAX_BACKLOG + 10)]
        assert results.count(True) == MAX_BACKLOG      # the backlog is still bounded
        assert client._lost.is_set()                    # ...and overflow demands a reset
        assert client.send(b"K") is False               # nothing is queued behind a pending reset
        client._teardown()
        b.close()

    asyncio.run(scenario())


def test_overflow_closes_the_engine_connection_so_the_engine_releases_all_keys(tmp_path):
    """End to end with a real listening socket that never reads (a stalled engine)."""
    async def scenario():
        path = str(tmp_path / "e.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        srv.bind(path)
        srv.listen(2)
        srv.setblocking(False)
        loop = asyncio.get_running_loop()
        client = EngineClient(path)
        task = asyncio.create_task(client.run())
        first, _ = await asyncio.wait_for(loop.sock_accept(srv), 3)
        first.setblocking(False)
        while not client.connected:
            await asyncio.sleep(0.01)
        client._sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        fill_until_full(client)
        for _ in range(MAX_BACKLOG + 5):
            client.send(b"KEY-UP")                      # overflows -> reset
        # the engine side sees the buffered data and then EOF: that EOF is what triggers release_all()
        saw_eof = False
        end = loop.time() + 3
        while loop.time() < end:
            try:
                if first.recv(64) == b"":
                    saw_eof = True
                    break
            except BlockingIOError:
                await asyncio.sleep(0.01)
        assert saw_eof
        second, _ = await asyncio.wait_for(loop.sock_accept(srv), 5)   # and it reconnects by itself
        assert not client._backlog
        client.stop()
        task.cancel()
        for s in (first, second, srv):
            s.close()

    asyncio.run(scenario())


def test_backlog_is_discarded_when_the_engine_goes_away():
    async def scenario():
        a, b = pair()
        client = EngineClient("unused")
        client._sock = a
        fill_until_full(client)
        client.send(b"KEY-UP")
        client._teardown()
        assert not client._backlog and client._sock is None
        assert client.send(b"x") is False
        b.close()

    asyncio.run(scenario())


def test_send_without_a_connection_returns_false():
    assert EngineClient("unused").send(b"x") is False
