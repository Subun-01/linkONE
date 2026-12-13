"""Local control channel: how the `linkone` CLI talks to the running server.

A Unix socket, not a network port, so nothing on the Wi-Fi can reach it. Defence in depth:
  * the directory is 0700 and the socket 0600, so only this user can open it
  * every connection is also checked with SO_PEERCRED (the kernel tells us the peer's uid)
  * one JSON line in, one JSON line out, then the connection closes
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import struct
from pathlib import Path
from typing import Awaitable, Callable

from . import __version__, net
from .auth import PIN_TTL, AuthManager

log = logging.getLogger("control")

MAX_LINE = 4096
Handler = Callable[[dict], Awaitable[dict]]


class Controller:
    """The commands. Kept separate from the socket plumbing so tests can call it directly."""

    def __init__(self, auth: AuthManager, server, engine, port: int, scheme: str = "https") -> None:
        self._auth = auth
        self._server = server
        self._engine = engine
        self._port = port
        self._scheme = scheme

    async def __call__(self, req: dict) -> dict:
        cmd = req.get("cmd")
        fn = {
            "status": self._status,
            "pair": self._pair,
            "devices": self._devices,
            "revoke": self._revoke,
        }.get(cmd)
        if fn is None:
            return {"ok": False, "error": f"unknown command {cmd!r}"}
        return await fn(req)

    def _urls(self) -> list[str]:
        return net.urls(self._port, scheme=self._scheme)

    async def _status(self, _req: dict) -> dict:
        return {
            "ok": True,
            "version": __version__,
            "pid": os.getpid(),
            "port": self._port,
            "engine": self._engine.connected,
            "sessions": self._server.session_count,
            "devices": len(self._auth.devices()),
            "pairing_open": self._auth.pairing_open(),
            "urls": self._urls(),
        }

    async def _pair(self, _req: dict) -> dict:
        pin = self._auth.open_pairing_window()
        return {"ok": True, "pin": pin, "ttl": int(PIN_TTL), "port": self._port, "urls": self._urls()}

    async def _devices(self, _req: dict) -> dict:
        online = self._server.connected_ids()
        rows = [{**d, "connected": d["id"] in online} for d in self._auth.devices()]
        return {"ok": True, "devices": rows}

    async def _revoke(self, req: dict) -> dict:
        gone = self._auth.revoke(req.get("id"))
        if gone is None:
            return {"ok": False, "error": "no single device matches that id"}
        kicked = await self._server.kick(gone["id"])
        return {"ok": True, "revoked": gone, "disconnected": kicked}


class ControlServer:
    def __init__(self, path: str, handler: Handler) -> None:
        self._path = path
        self._handler = handler
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        directory = Path(self._path).parent
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        await self._clear_stale()
        old_umask = os.umask(0o177)  # the socket file is created 0600, with no window of exposure
        try:
            self._server = await asyncio.start_unix_server(self._client, path=self._path)
        finally:
            os.umask(old_umask)
        os.chmod(self._path, 0o600)
        log.info("control socket at %s", self._path)

    async def _clear_stale(self) -> None:
        """A leftover socket file from a crash is removed; a live one means we are a duplicate."""
        if not os.path.exists(self._path):
            return
        try:
            _r, w = await asyncio.open_unix_connection(self._path)
        except OSError:
            os.unlink(self._path)
            return
        w.close()
        raise RuntimeError(f"another linkONE server is already running ({self._path})")

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        try:
            os.unlink(self._path)
        except FileNotFoundError:
            pass

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            if not self._same_user(writer):
                log.warning("control: rejected a connection from another user")
                return
            try:
                line = await asyncio.wait_for(reader.readline(), 5.0)
                req = json.loads(line) if line and len(line) <= MAX_LINE else None
            except (asyncio.TimeoutError, ValueError, asyncio.LimitOverrunError):
                req = None
            if not isinstance(req, dict):
                resp = {"ok": False, "error": "bad request"}
            else:
                try:
                    resp = await self._handler(req)
                except Exception:  # a bug in a command must not kill the server
                    log.exception("control command failed")
                    resp = {"ok": False, "error": "internal error"}
            writer.write(json.dumps(resp).encode() + b"\n")
            await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()

    @staticmethod
    def _same_user(writer: asyncio.StreamWriter) -> bool:
        sock = writer.get_extra_info("socket")
        if sock is None:
            return False
        creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _pid, uid, _gid = struct.unpack("3i", creds)
        return uid == os.getuid()


def request(path: str, req: dict, timeout: float = 3.0) -> dict:
    """Blocking client used by the CLI. Raises ConnectionError if no server is listening."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(path)
            s.sendall(json.dumps(req).encode() + b"\n")
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
    except (FileNotFoundError, ConnectionRefusedError, socket.timeout) as exc:
        raise ConnectionError("server is not running") from exc
    return json.loads(buf)
