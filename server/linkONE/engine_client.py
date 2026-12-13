"""Client for the C++ engine's Unix socket (SOCK_SEQPACKET).

asyncio streams only support SOCK_STREAM, so this uses a raw non-blocking socket.

Two classes of message:
  * droppable (cursor moves, scrolls): if the socket is full, drop them. A newer move
    replaces an older one anyway, and waiting would add latency.
  * non-droppable (key and button presses/releases): never dropped. If the socket is full
    they wait in a small backlog and go out, in order, as soon as it drains. Dropping a
    key-up would leave a key stuck on the PC.
  * if even the backlog overflows (the engine has stopped reading), dropping is NOT an
    option either. Instead the connection is reset on purpose: the engine releases every
    held key and button when a client disconnects, so the PC ends in a safe state, and the
    client reconnects by itself.
"""
from __future__ import annotations

import asyncio
import logging
import socket
from collections import deque

log = logging.getLogger("engine")

MAX_BACKLOG = 256  # messages; bounds memory if the engine stops reading


class EngineClient:
    def __init__(self, path: str) -> None:
        self._path = path
        self._sock: socket.socket | None = None
        self._lost = asyncio.Event()
        self._stopping = False
        self._backlog: deque[bytes] = deque()
        self._writer_on = False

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
        """Send one message. Returns False if it was dropped or could not be queued."""
        sock = self._sock
        if sock is None or self._lost.is_set():   # no engine, or a reset is already under way
            return False

        if self._backlog:
            # Something is already waiting: nothing may overtake it, or a key-up could be
            # delivered before its key-down.
            if droppable:
                return False
            return self._enqueue(message)

        try:
            sock.send(message)
            return True
        except BlockingIOError:
            if droppable:
                return False
            return self._enqueue(message)
        except OSError as exc:
            log.warning("engine send failed: %s", exc.strerror or exc)
            self._lost.set()
            return False

    # --- backlog -----------------------------------------------------------------

    def _enqueue(self, message: bytes) -> bool:
        if len(self._backlog) >= MAX_BACKLOG:
            # Never drop a key-up silently (the key would stay down). Reset instead: the engine
            # releases everything on disconnect, the stale backlog is discarded, we reconnect.
            log.warning("engine backlog full (%d); resetting the engine connection", MAX_BACKLOG)
            self._lost.set()
            return False
        self._backlog.append(message)
        self._start_writer()
        return True

    def _start_writer(self) -> None:
        sock = self._sock
        if sock is not None and not self._writer_on:
            asyncio.get_running_loop().add_writer(sock.fileno(), self._flush)
            self._writer_on = True

    def _stop_writer(self) -> None:
        sock = self._sock
        if sock is not None and self._writer_on:
            try:
                asyncio.get_running_loop().remove_writer(sock.fileno())
            except (ValueError, OSError):
                pass
        self._writer_on = False

    def _flush(self) -> None:
        sock = self._sock
        if sock is None:
            self._backlog.clear()
            return
        while self._backlog:
            try:
                sock.send(self._backlog[0])
            except BlockingIOError:
                return  # still full; the writer callback fires again when there is room
            except OSError as exc:
                log.warning("engine send failed: %s", exc.strerror or exc)
                self._lost.set()
                break
            self._backlog.popleft()
        self._stop_writer()

    # --- connection state --------------------------------------------------------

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
        # Queued messages are stale after a disconnect: the engine releases everything
        # itself when a client goes away, so replaying them later would do harm.
        self._backlog.clear()
        self._stop_writer()
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                asyncio.get_running_loop().remove_reader(sock.fileno())
            except (ValueError, OSError):
                pass
            sock.close()
