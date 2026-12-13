"""WebSocket front door: authenticate phones, validate their input, drive the engine."""
from __future__ import annotations

import asyncio
import json
import logging
import socket
import time

from websockets.exceptions import ConnectionClosed

from . import keymap
from .auth import AuthManager, PairingError
from .engine_client import EngineClient
from .macros import MacroDeck
from .mirror import Mirror
from .monitor import PUSH_INTERVAL, Monitor
from .system_actions import SystemActions
from .protocol import RELEASE_ALL, ProtocolError, encode_key, parse_input_frame, release_message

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
    def __init__(self, auth: AuthManager, engine: EngineClient, system: SystemActions | None = None,
                 macros: MacroDeck | None = None, monitor: Monitor | None = None,
                 mirror: Mirror | None = None) -> None:
        self._mirror = mirror or Mirror()
        self._monitor = monitor or Monitor()
        self._feeds: dict = {}  # ws -> task pushing live stats (Unit 11)
        self._system = system or SystemActions()
        self._macros = macros
        self._auth = auth
        self._engine = engine
        self._sessions: dict[str, set] = {}  # device id -> live connections

    @property
    def session_count(self) -> int:
        return sum(len(v) for v in self._sessions.values())

    def connected_ids(self) -> set[str]:
        return {k for k, v in self._sessions.items() if v}

    async def kick(self, device_id: str) -> int:
        """Disconnect every live connection of a (just revoked) device."""
        victims = list(self._sessions.get(device_id, ()))
        for ws in victims:
            await self._fail(ws, CLOSE_AUTH, "revoked")
        return len(victims)

    async def handler(self, ws) -> None:
        peer = ws.remote_address[0] if ws.remote_address else "unknown"
        self._tune_socket(ws)
        holds: set[tuple[str, int]] = set()  # keys/buttons this connection currently holds
        device_id: str | None = None
        try:
            if self._auth.is_locked(peer):
                await self._fail(ws, CLOSE_LOCKED, "locked_out")
                return
            device = await self._authenticate(ws, peer)
            if device is None:
                return
            device_id = device["id"]
            self._sessions.setdefault(device_id, set()).add(ws)
            log.info("%s connected (%s)", device["name"], peer)
            await self._serve(ws, holds, device["name"], device_id)
        except ConnectionClosed:
            pass
        finally:
            await self._mirror.stop(ws, notify=False)   # a vanished phone never keeps the screen streaming
            feed = self._feeds.pop(ws, None)
            if feed is not None:
                feed.cancel()
            if device_id is not None:
                self._sessions.get(device_id, set()).discard(ws)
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
            device = self._auth.verify_token(token, peer)  # the stored record, with its id
            assert device is not None
            log.info("paired new device %r from %s", device["name"], peer)
        else:
            await self._fail(ws, CLOSE_PROTOCOL, "bad_message")
            return None

        await ws.send('{"t":"ready"}')
        return device

    # --- main loop ---------------------------------------------------------------

    async def _serve(self, ws, holds: set[tuple[str, int]], who: str = "?", device_id: str | None = None) -> None:
        arms: dict[str, float] = {}   # destructive actions this connection has armed (see system_actions)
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
                if not await self._handle_control(ws, message, holds, arms, who, device_id):
                    return

    async def _handle_control(self, ws, raw: str, holds: set[tuple[str, int]],
                              arms: dict[str, float] | None = None, who: str = "?",
                              device_id: str | None = None) -> bool:
        arms = {} if arms is None else arms
        msg = self._parse_json(raw)
        kind = msg.get("t") if msg else None
        if kind == "ping" and isinstance(msg.get("n"), int):
            await ws.send(json.dumps({"t": "pong", "n": msg["n"], "engine": self._engine.connected}))
            return True
        if kind == "release_all":
            self._release_own(holds)
            return True
        if kind == "key":
            try:
                codes = keymap.resolve_key(msg.get("name"), msg.get("mods"))
            except ProtocolError:
                await self._fail(ws, CLOSE_PROTOCOL, "bad_message")
                return False
            self._tap(codes)
            return True
        if kind == "text":
            try:
                chords = list(keymap.text_chords(keymap.validate_text(msg.get("s"))))
            except ProtocolError:
                await self._fail(ws, CLOSE_PROTOCOL, "bad_message")
                return False
            await self._type(ws, chords)
            return True
        if kind == "monitor":
            on = msg.get("on")
            if not isinstance(on, bool):
                await self._fail(ws, CLOSE_PROTOCOL, "bad_message")
                return False
            feed = self._feeds.pop(ws, None)
            if feed is not None:
                feed.cancel()
            if on:
                self._feeds[ws] = asyncio.create_task(self._push_stats(ws))
            return True
        if kind == "mirror":
            on = msg.get("on")
            if not isinstance(on, bool):
                await self._fail(ws, CLOSE_PROTOCOL, "bad_message")
                return False
            if not on:
                await self._mirror.stop(ws)
                return True
            error = await self._mirror.start(ws)
            reply = {"t": "mirror_state", "state": "off" if error else "starting"}
            if error:
                reply["error"] = error
            else:
                log.info("%s started screen mirroring", who)
            await ws.send(json.dumps(reply))
            return True
        if kind == "unpair":
            # The phone removes its own pairing. Revoke FIRST, so the token is dead before
            # anything else happens; then close every live session of this device.
            if device_id is not None:
                self._auth.revoke(device_id)
                log.info("%s unpaired itself", who)
                for other in list(self._sessions.get(device_id, ())):
                    if other is not ws:
                        await self._fail(other, CLOSE_AUTH, "revoked")
            try:
                await ws.send('{"t":"unpaired"}')
            except ConnectionClosed:
                pass
            await self._fail(ws, CLOSE_AUTH, "unpaired")
            return False
        if kind in ("macros", "macro_arm", "macro", "macro_cancel"):
            return await self._handle_macro(ws, kind, msg, arms, who)
        if kind in ("system_arm", "system", "system_cancel"):
            try:
                if kind == "system_arm":
                    self._system.arm(arms, msg.get("action"))
                    return True
                if kind == "system_cancel":
                    self._system.cancel(arms)
                    return True
                action = msg.get("action")
                error = await self._system.execute(arms, action, who)
            except ProtocolError:
                await self._fail(ws, CLOSE_PROTOCOL, "bad_message")
                return False
            reply = {"t": "system_result", "action": action, "ok": error is None}
            if error:
                reply["error"] = error
            await ws.send(json.dumps(reply))
            return True
        await self._fail(ws, CLOSE_PROTOCOL, "bad_message")
        return False

    async def _push_stats(self, ws) -> None:
        """One small JSON message per second while the phone's Monitor panel is open."""
        try:
            while True:
                await ws.send(json.dumps(self._monitor.snapshot()))
                await asyncio.sleep(PUSH_INTERVAL)
        except ConnectionClosed:
            pass

    async def _handle_macro(self, ws, kind: str, msg: dict, arms: dict[str, float], who: str) -> bool:
        deck = self._macros
        try:
            if kind == "macros":
                items, error = deck.listing() if deck else ([], None)
                reply = {"t": "macros", "items": items}
                if error:
                    reply["error"] = "bad_config"     # details stay on the PC (linkone macro check)
                await ws.send(json.dumps(reply))
                return True
            if kind == "macro_cancel":
                for key in [k for k in arms if k.startswith("macro:")]:
                    del arms[key]
                return True
            if deck is None:
                MacroDeck.validate_id(msg.get("id"))
                await ws.send(json.dumps({"t": "macro_result", "id": msg.get("id"), "ok": False, "error": "unknown_macro"}))
                return True
            if kind == "macro_arm":
                deck.arm(arms, msg.get("id"))
                return True
            mid = msg.get("id")
            macro, error = deck.prepare(arms, mid, who)
        except ProtocolError:
            await self._fail(ws, CLOSE_PROTOCOL, "bad_message")
            return False
        if macro is not None:
            if macro.kind == "keys":
                for codes in macro.chords:
                    self._tap(list(codes))
                    await asyncio.sleep(keymap.PACE)
            elif macro.kind == "text":
                await self._type(ws, list(keymap.text_chords(macro.text)))
            elif not await deck.launch(macro):
                error = "failed"
        reply = {"t": "macro_result", "id": mid, "ok": error is None}
        if error:
            reply["error"] = error
        await ws.send(json.dumps(reply))
        return True

    # --- typing ------------------------------------------------------------------

    def _tap(self, codes: list[int]) -> None:
        """Press the keys together, then release them in reverse order.

        There is no await in here, so the whole chord is sent in one uninterrupted step: a
        cancelled task or a dropped connection can never leave a modifier held. The engine
        client queues key messages instead of dropping them, so the releases always follow
        their presses.
        """
        for code in codes:
            self._engine.send(encode_key(code, True))
        for code in reversed(codes):
            self._engine.send(encode_key(code, False))

    async def _type(self, ws, chords: list[keymap.Chord]) -> None:
        for codes, pause in chords:
            if ws.close_code is not None:  # the phone went away: stop typing
                return
            self._tap(codes)
            await asyncio.sleep(pause)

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
