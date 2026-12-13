"""Screen mirror relay (Unit 12): run capture.py on demand and forward its JPEG frames to ONE phone.

Mechanism:
  * capture.py is a separate process (system python3 + GStreamer); the server only reads its
    stdout records (kind, length, payload) and never loads a media framework itself.
  * Latest frame wins. A reader task overwrites a single slot; a sender task sends whatever is
    newest each time the WebSocket has drained the previous frame. A slow Wi-Fi moment therefore
    skips frames instead of building a queue (which would add seconds of lag).
  * One owner at a time: a second phone gets "busy". The capture stops when the owner turns it
    off, disconnects, unpairs, or when the capture process exits (permission denied, error).

Frames to the phone are binary WebSocket messages:  0x10 | JPEG bytes   (docs/protocol.md)
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import struct
from dataclasses import dataclass, field
from pathlib import Path

from websockets.exceptions import ConnectionClosed

log = logging.getLogger("mirror")

FRAME = 0x10
MAX_RECORD = 4 * 1024 * 1024        # a 1280-wide JPEG is ~50-150 KB; anything huge is a bug
STOP_TIMEOUT = 2.0
CAPTURE_SCRIPT = Path(__file__).with_name("capture.py")


@dataclass
class MirrorConfig:
    python: str = "/usr/bin/python3"             # must have python3-gi + GStreamer
    script: Path = CAPTURE_SCRIPT
    source: str = "portal"                       # "test" = moving test pattern (tests, demos)
    width: int = 1024
    fps: int = 15
    quality: int = 45
    token_file: Path | None = None               # remembered portal permission (0600)
    extra_args: list[str] = field(default_factory=list)

    def argv(self) -> list[str]:
        out = [self.python, str(self.script), "--source", self.source, "--width", str(self.width),
               "--fps", str(self.fps), "--quality", str(self.quality), *self.extra_args]
        if self.token_file:
            out += ["--token-file", str(self.token_file)]
        return out


class Mirror:
    def __init__(self, config: MirrorConfig | None = None) -> None:
        self.config = config or MirrorConfig()
        self.owner = None
        self._proc: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task] = []
        self._latest: bytes | None = None
        self._ready = asyncio.Event()
        self._last_error: str | None = None
        self.frames_sent = 0
        self.frames_skipped = 0

    @property
    def active(self) -> bool:
        return self.owner is not None

    async def start(self, ws) -> str | None:
        """Start mirroring to ws. Returns None, or an error code ("busy", "unavailable")."""
        if self.owner is ws:
            return None
        if self.owner is not None:
            return "busy"
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self.config.argv(), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=MAX_RECORD + 16)
        except OSError as exc:
            log.error("cannot start capture: %s", exc)
            return "unavailable"
        self.owner = ws
        self._latest, self._last_error = None, None
        self._ready.clear()
        self.frames_sent = self.frames_skipped = 0
        self._tasks = [asyncio.create_task(self._read(ws)), asyncio.create_task(self._send(ws))]
        log.info("mirror started (%s)", self.config.source)
        return None

    async def stop(self, ws=None, notify: bool = True) -> None:
        """Stop if ws owns the mirror (or unconditionally when ws is None)."""
        if self.owner is None or (ws is not None and ws is not self.owner):
            return
        owner, self.owner = self.owner, None
        current = asyncio.current_task()
        for t in self._tasks:
            if t is not current:
                t.cancel()
        for t in self._tasks:
            if t is not current:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
        self._tasks = []
        await self._kill()
        log.info("mirror stopped (sent %d frames, skipped %d)", self.frames_sent, self.frames_skipped)
        if notify:
            msg = {"t": "mirror_state", "state": "off"}
            if self._last_error:
                msg["error"] = self._last_error
            with contextlib.suppress(ConnectionClosed):
                await owner.send(json.dumps(msg))

    async def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None or proc.returncode is not None:
            return
        with contextlib.suppress(Exception):
            proc.stdin.close()               # capture.py stops when its stdin closes
        try:
            await asyncio.wait_for(proc.wait(), STOP_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()

    async def _read(self, ws) -> None:
        """capture.py stdout -> status messages to the phone, frames into the single slot."""
        proc = self._proc
        try:
            while True:
                head = await proc.stdout.readexactly(5)
                kind, size = head[:1], struct.unpack("<I", head[1:])[0]
                if size > MAX_RECORD:
                    self._last_error = "capture_failed"
                    break
                payload = await proc.stdout.readexactly(size)
                if kind == b"J":
                    if self._latest is not None:
                        self.frames_skipped += 1      # the phone had not taken the previous one
                    self._latest = payload
                    self._ready.set()
                elif kind == b"S":
                    st = json.loads(payload)
                    if st.get("state") == "error":
                        self._last_error = str(st.get("error", "capture_failed"))[:40]
                        log.warning("capture error: %s", st.get("detail", self._last_error))
                        continue
                    msg = {"t": "mirror_state", "state": st.get("state")}
                    for k in ("width", "height"):
                        if isinstance(st.get(k), int):
                            msg[k] = st[k]
                    await ws.send(json.dumps(msg))
        except (asyncio.IncompleteReadError, ValueError, ConnectionClosed):
            pass
        # The capture process ended (or the phone vanished): tidy up, tell the phone why.
        if self.owner is ws:
            self._last_error = self._last_error or "capture_ended"
            asyncio.get_running_loop().create_task(self.stop(ws))

    async def _send(self, ws) -> None:
        """Send the newest frame whenever the socket has drained the previous one."""
        try:
            while True:
                await self._ready.wait()
                frame, self._latest = self._latest, None
                self._ready.clear()
                if frame is None:
                    continue
                await ws.send(bytes([FRAME]) + frame)   # awaits until the transport can take it
                self.frames_sent += 1
        except ConnectionClosed:
            pass
