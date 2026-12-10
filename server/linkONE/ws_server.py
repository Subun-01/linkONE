"""WebSocket front door: authenticate phones, validate their input, drive the engine."""
from __future__ import annotations

import asyncio
import json
import logging
import socket
import time

from websockets.exceptions import ConnectionClosed

from .auth import AuthManager, PairingError
from .engine_client import EngineClient
from .protocol import RELEASE_ALL, ProtocolError, parse_input_frame, release_message

log = logging.getLogger("server")

AUTH_TIMEOUT = 5.0
MAX_MESSAGE_BYTES = 4096
RATE_PER_SECOND = 300.0
RATE_BURST = 300.0

CLOSE_AUTH, CLOSE_PROTOCOL, CLOSE_RATE, CLOSE_LOCKED = 4001, 4002, 4003, 4004


class RateLimiter:
    """Token bucket: allows short bursts, caps the sustained message rate."""

    def __init__(self, rate: float, burst: float) -> None:
        self._rate = rate
        self._burst = burst
        self._tokens = burst
        self._last = time.monotonic()

    def allow(self) -> bool:
        now = time.monotonic()
        self._tokens = min(self._burst, self._tokens + (now - self._last) * self._rate)
        self._last = now
        if self._tokens < 1.0:
            return False
        self._tokens -= 1.0
        return True


class Server:
    def __init__(self, auth: AuthManager, engine: EngineClient) -> None:
        self._auth = auth
        self._engine = engine

    async def handler(self, ws) -> None:
        peer = ws.remote_address[0] if ws.remote_address else "unknown"
        self._tune_socket(ws)
        holds: set[tuple[str, int]] = set()  # keys/buttons this connection currently holds
        try:
            if self._auth.is_locked(peer):
                await self._fail(ws, CLOSE_LOCKED, "locked_out")
                return
            device = await self._authenticate(ws, peer)
            if device is None:
                return
            log.info("%s connected (%s)", device["name"], peer)
            await self._serve(ws, holds)
        except ConnectionClosed:
            pass
        finally:
            # Whatever the reason the phone went away, nothing it held stays held.
            for hold in holds:
                self._engine.send(release_message(hold))
            if holds:
                log.info("released %d held input(s) from %s", len(holds), peer)

    # --- authentication ----------------------------------------------------------

    async def _authenticate(self, ws, peer: str) -> dict | None:
        try:
            raw = await asyncio.wait_for(ws.recv(), AUTH_TIMEOUT)
        except asyncio.TimeoutError:
            await self._fail(ws, CLOSE_PROTOCOL, "auth_timeout")
            return None
        msg = self._parse_json(raw)
        if msg is None:
            await self._fail(ws, CLOSE_PROTOCOL, "bad_message")
            return None

        kind = msg.get("t")
        if kind == "auth":
            device = self._auth.verify_token(msg.get("token"), peer)
            if device is None:
                await self._fail(ws, CLOSE_AUTH, "bad_token")
                return None
        elif kind == "pair":
            try:
                token = self._auth.pair(msg.get("pin"), msg.get("name"), peer)
            except PairingError as exc:
                await self._fail(ws, CLOSE_AUTH, exc.code)
                return None
            await ws.send(json.dumps({"t": "paired", "token": token}))
            device = {"name": str(msg.get("name") or "new device")[:40]}
            log.info("paired new device %r from %s", device["name"], peer)
        else:
            await self._fail(ws, CLOSE_PROTOCOL, "bad_message")
            return None

        await ws.send('{"t":"ready"}')
        return device

    # --- main loop ---------------------------------------------------------------

    async def _serve(self, ws, holds: set[tuple[str, int]]) -> None:
        limiter = RateLimiter(RATE_PER_SECOND, RATE_BURST)
        async for message in ws:
            if not limiter.allow():
                await self._fail(ws, CLOSE_RATE, "rate_limited")
                return
            if isinstance(message, bytes):  # hot path: no logging, no JSON
                try:
                    cmd = parse_input_frame(message)
                except ProtocolError:
                    await self._fail(ws, CLOSE_PROTOCOL, "bad_message")
                    return
                if cmd.wire[0] == RELEASE_ALL:
                    self._release_own(holds)
                    continue
                self._engine.send(cmd.wire, cmd.droppable)
                if cmd.hold is not None:
                    (holds.add if cmd.down else holds.discard)(cmd.hold)
            else:
                if not await self._handle_control(ws, message, holds):
                    return

    async def _handle_control(self, ws, raw: str, holds: set[tuple[str, int]]) -> bool:
        msg = self._parse_json(raw)
        kind = msg.get("t") if msg else None
        if kind == "ping" and isinstance(msg.get("n"), int):
            await ws.send(json.dumps({"t": "pong", "n": msg["n"]}))
            return True
        if kind == "release_all":
            self._release_own(holds)
            return True
        await self._fail(ws, CLOSE_PROTOCOL, "bad_message")
        return False

    # --- helpers -----------------------------------------------------------------

    def _release_own(self, holds: set[tuple[str, int]]) -> None:
        """Release only what THIS connection holds, never another phone's input."""
        for hold in holds:
            self._engine.send(release_message(hold))
        holds.clear()

    @staticmethod
    def _parse_json(raw) -> dict | None:
        if not isinstance(raw, str):
            return None
        try:
            msg = json.loads(raw)
        except ValueError:
            return None
        return msg if isinstance(msg, dict) else None

    @staticmethod
    async def _fail(ws, close_code: int, reason: str) -> None:
        try:
            await ws.send(json.dumps({"t": "error", "code": reason}))
            await ws.close(close_code, reason)
        except ConnectionClosed:
            pass

    @staticmethod
    def _tune_socket(ws) -> None:
        """Disable Nagle's algorithm: tiny cursor packets must not wait to be batched."""
        sock = ws.transport.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
