"""Wire format for phone->server input frames and server->engine messages.

Both use the same byte layout (see docs/protocol.md). The server never forwards bytes
blindly: every frame is parsed, validated, clamped and re-encoded.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

MOVE, BUTTON, SCROLL, KEY, RELEASE_ALL, ABS = 1, 2, 3, 4, 5, 6

MAX_DELTA = 1000
MAX_SCROLL = 20
MAX_BUTTON = 2
MAX_KEYCODE = 255

_MOVE = struct.Struct("<Bhh")
_BUTTON = struct.Struct("<BBB")
_SCROLL = struct.Struct("<Bhh")
_KEY = struct.Struct("<BHB")
_ABS = struct.Struct("<BHH")   # x, y in 0..65535 = fractions of the whole desktop (touch-screen mode)


class ProtocolError(ValueError):
    """A frame violated the protocol. The connection should be closed."""


@dataclass(frozen=True)
class Command:
    wire: bytes                 # message for the engine
    droppable: bool             # True for high-rate messages that may be dropped under load
    hold: tuple[str, int] | None = None   # ("b", button) or ("k", code) when it changes held state
    down: bool = False


def encode_button(button: int, down: bool) -> bytes:
    return _BUTTON.pack(BUTTON, button, 1 if down else 0)


def encode_key(code: int, down: bool) -> bytes:
    return _KEY.pack(KEY, code, 1 if down else 0)


def encode_release_all() -> bytes:
    return bytes([RELEASE_ALL])


def _clamp(value: int, limit: int) -> int:
    return max(-limit, min(limit, value))


def parse_input_frame(frame: bytes) -> Command:
    """Validate one binary frame from the phone and return what to send to the engine."""
    if not frame:
        raise ProtocolError("empty frame")
    kind = frame[0]
    try:
        if kind == MOVE:
            if len(frame) != _MOVE.size:
                raise ProtocolError("bad MOVE length")
            _, dx, dy = _MOVE.unpack(frame)
            return Command(_MOVE.pack(MOVE, _clamp(dx, MAX_DELTA), _clamp(dy, MAX_DELTA)), True)
        if kind == SCROLL:
            if len(frame) != _SCROLL.size:
                raise ProtocolError("bad SCROLL length")
            _, v, h = _SCROLL.unpack(frame)
            return Command(_SCROLL.pack(SCROLL, _clamp(v, MAX_SCROLL), _clamp(h, MAX_SCROLL)), True)
        if kind == BUTTON:
            if len(frame) != _BUTTON.size:
                raise ProtocolError("bad BUTTON length")
            _, button, down = _BUTTON.unpack(frame)
            if button > MAX_BUTTON or down > 1:
                raise ProtocolError("bad BUTTON value")
            return Command(encode_button(button, bool(down)), False, ("b", button), bool(down))
        if kind == KEY:
            if len(frame) != _KEY.size:
                raise ProtocolError("bad KEY length")
            _, code, down = _KEY.unpack(frame)
            if not 1 <= code <= MAX_KEYCODE or down > 1:
                raise ProtocolError("bad KEY value")
            return Command(encode_key(code, bool(down)), False, ("k", code), bool(down))
        if kind == ABS:
            if len(frame) != _ABS.size:
                raise ProtocolError("bad ABS length")
            _, x, y = _ABS.unpack(frame)   # every uint16 is a valid position: nothing to clamp
            return Command(_ABS.pack(ABS, x, y), True)   # droppable like MOVE: the newest wins
        if kind == RELEASE_ALL:
            if len(frame) != 1:
                raise ProtocolError("bad RELEASE_ALL length")
            return Command(encode_release_all(), False)
    except struct.error as exc:  # cannot happen after the length checks, but never trust that
        raise ProtocolError(str(exc)) from exc
    raise ProtocolError(f"unknown frame type {kind}")


def release_message(hold: tuple[str, int]) -> bytes:
    """Engine message that releases one held button or key."""
    kind, ident = hold
    return encode_button(ident, False) if kind == "b" else encode_key(ident, False)
