"""US QWERTY keymap: turns names and text into Linux keycodes.

The phone never sends keycodes. It sends meaning ("ctrl+c", "type this text"), and this
module, which knows the PC's keyboard layout, turns that into key presses. Layout
knowledge belongs on the machine that has the layout.

Codes come from <linux/input-event-codes.h>. tests/test_keymap.py re-checks every number
against the real kernel header, so a typo here cannot ship.
"""
from __future__ import annotations

from collections.abc import Iterator

from .protocol import ProtocolError

MAX_TEXT_CHARS = 500
MAX_MODS = 4

# Modifier name -> keycode. A fixed order keeps combos deterministic.
MODS: dict[str, int] = {"ctrl": 29, "alt": 56, "shift": 42, "super": 125}
_MOD_ORDER = ("ctrl", "alt", "shift", "super")
KEY_LEFTSHIFT, KEY_LEFTCTRL, KEY_SPACE, KEY_ENTER, KEY_TAB, KEY_U = 42, 29, 57, 28, 15, 22

# Keys that have a name rather than a printable character.
NAMED: dict[str, int] = {
    "esc": 1, "backspace": 14, "tab": 15, "enter": 28, "space": 57, "capslock": 58,
    "home": 102, "up": 103, "pageup": 104, "left": 105, "right": 106, "end": 107,
    "down": 108, "pagedown": 109, "insert": 110, "delete": 111,
    **{f"f{i}": code for i, code in enumerate((59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 87, 88), start=1)},
}

# Consumer/media keys. GNOME listens for these keycodes system-wide, so the same uinput path
# that types letters also drives play/pause and volume. They take no modifiers.
MEDIA: dict[str, int] = {
    "mute": 113, "volumedown": 114, "volumeup": 115,
    "next": 163, "playpause": 164, "previous": 165,
}

# Printable characters. Each physical key has an unshifted and a shifted character.
_UNSHIFTED: dict[str, int] = {
    **dict(zip("1234567890-=", range(2, 14))),
    **dict(zip("qwertyuiop[]", range(16, 28))),
    **dict(zip("asdfghjkl;'`", range(30, 42))),
    "\\": 43,
    **dict(zip("zxcvbnm,./", range(44, 54))),
}
_SHIFTED: dict[str, int] = {
    **dict(zip("!@#$%^&*()_+", range(2, 14))),
    **dict(zip("QWERTYUIOP{}", range(16, 28))),
    **dict(zip('ASDFGHJKL:"~', range(30, 42))),
    "|": 43,
    **dict(zip("ZXCVBNM<>?", range(44, 54))),
}

# char -> (keycode, needs_shift)
CHARS: dict[str, tuple[int, bool]] = {
    **{c: (code, False) for c, code in _UNSHIFTED.items()},
    **{c: (code, True) for c, code in _SHIFTED.items()},
    " ": (KEY_SPACE, False),
    "\n": (KEY_ENTER, False),
    "\t": (KEY_TAB, False),
}

# Timing (seconds). Plain keys need only a breath between them so the engine socket never
# backs up; the Unicode path needs longer because the input method reacts to each step.
PACE = 0.002
UNICODE_START_PAUSE = 0.03
UNICODE_DIGIT_PAUSE = 0.012
UNICODE_END_PAUSE = 0.02

Chord = tuple[list[int], float]  # (keycodes pressed together then released in reverse, pause after)


def validate_text(value: object) -> str:
    if not isinstance(value, str):
        raise ProtocolError("text must be a string")
    if len(value) > MAX_TEXT_CHARS:
        raise ProtocolError("text too long")
    return value


def resolve_key(name: object, mods: object = None) -> list[int]:
    """Keycodes for one key tap with modifiers, in press order (modifiers first)."""
    if not isinstance(name, str) or not name:
        raise ProtocolError("bad key name")
    if mods is None:
        mods = []
    if not isinstance(mods, list) or len(mods) > MAX_MODS or not all(isinstance(m, str) for m in mods):
        raise ProtocolError("bad modifiers")
    wanted = set(mods)
    if len(wanted) != len(mods) or not wanted <= MODS.keys():
        raise ProtocolError("bad modifiers")

    if len(name) == 1:
        if name not in CHARS:
            raise ProtocolError("unknown key")
        code, needs_shift = CHARS[name]
        if needs_shift:
            wanted.add("shift")
    else:
        code = NAMED.get(name.lower())
        if code is None:
            code = MEDIA.get(name.lower())
            if code is not None:
                if mods:
                    raise ProtocolError("media keys take no modifiers")
                return [code]
            raise ProtocolError("unknown key")
    return [MODS[m] for m in _MOD_ORDER if m in wanted] + [code]


def text_chords(text: str, unicode_ok: bool = True) -> Iterator[Chord]:
    """Key presses that type `text`. Characters with no key are entered as Unicode hex."""
    for ch in text:
        if ch == "\r":
            continue  # treat CRLF as LF
        entry = CHARS.get(ch)
        if entry is not None:
            code, needs_shift = entry
            yield ([KEY_LEFTSHIFT, code] if needs_shift else [code]), PACE
            continue
        cp = ord(ch)
        if cp < 32 or cp == 127 or 0xD800 <= cp <= 0xDFFF or not unicode_ok:
            continue  # control characters, lone surrogates, or Unicode disabled: skip
        # GTK / IBus Unicode entry: Ctrl+Shift+U, hex digits, Space.
        yield [KEY_LEFTCTRL, KEY_LEFTSHIFT, KEY_U], UNICODE_START_PAUSE
        for digit in format(cp, "x"):
            yield [CHARS[digit][0]], UNICODE_DIGIT_PAUSE
        yield [KEY_SPACE], UNICODE_END_PAUSE
