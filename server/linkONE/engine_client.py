"""Client for the C++ engine's Unix socket (SOCK_SEQPACKET).

asyncio streams only support SOCK_STREAM, so this uses a raw non-blocking socket.
send() is synchronous and never awaits: on the hot path a send is one syscall.
"""
from __future__ import annotations

import asyncio
import logging
import socket

log = logging.getLogger("engine")


class EngineClient:
    def __init__(self, path: str) -> None:
        self._path = path
        self._sock: socket.socket | None = None
        self._lost = asyncio.Event()
        self._stopping = False

    @property
    def connected(self) -> bool:
        return self._sock is not None

    async def run(self) -> None:
        """Keep a connection to the engine alive until stop() is called."""
        loop = asyncio.get_running_loop()
        delay = 0.2
        try:
            while not self._stopping:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_NONBLOCK)
                try:
                    await loop.sock_connect(sock, self._path)
                except OSError as exc:
                    sock.close()
                    log.warning("engine unavailable (%s); retrying in %.1fs", exc.strerror or exc, delay)
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 2.0)
                    continue
                delay = 0.2
                self._sock = sock
                self._lost.clear()
                # The engine never sends data, so readability means it closed the connection.
                loop.add_reader(sock.fileno(), self._on_readable)
                log.info("connected to engine at %s", self._path)
                await self._lost.wait()
                self._teardown()
        finally:
            self._teardown()  # also runs when the task is cancelled at shutdown

    def stop(self) -> None:
        self._stopping = True
        self._lost.set()

    def send(self, message: bytes, droppable: bool = False) -> bool:
        """Send one message. Returns False if it was not delivered."""
        sock = self._sock
        if sock is None:
            return False
        try:
            sock.send(message)
            return True
        except BlockingIOError:
            if not droppable:
                log.warning("engine socket full; dropped a non-droppable message")
            return False
        except OSError as exc:
            log.warning("engine send failed: %s", exc.strerror or exc)
            self._lost.set()
            return False

    def _on_readable(self) -> None:
        sock = self._sock
        if sock is None:
            return
        try:
            data = sock.recv(64)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            log.warning("engine closed the connection")
            self._lost.set()

    def _teardown(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                asyncio.get_running_loop().remove_reader(sock.fileno())
            except (ValueError, OSError):
                pass
            sock.close()
