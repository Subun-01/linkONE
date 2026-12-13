"""Macro deck: named buttons on the phone that run actions YOU defined on the PC.

The file is ~/.config/linkone/macros.json:

    {"macros": [
      {"id": "terminal", "label": "Terminal", "keys": ["ctrl+alt+t"]},
      {"id": "sig",      "label": "Signature", "text": "Best regards,\\nSoumitra"},
      {"id": "files",    "label": "Files",    "launch": ["nautilus", "--new-window"]},
      {"id": "close",    "label": "Close app", "keys": ["alt+f4"], "confirm": true}
    ]}

Security model, in order of importance:
  * The phone sends only a macro id. It never sees, sends or influences a command. Listing a
    deck returns id, label and confirm flag only.
  * The file must belong to you and not be writable by group/others: whoever can write it can
    run programs as you, so a loose mode is refused (like ssh refuses a loose ~/.ssh/config).
  * `launch` runs one program with fixed arguments, NO shell (no pipes, globbing, $VARS). The
    program is resolved to an absolute path when the file is loaded.
  * `keys` / `text` reuse the keyboard path (same validation as typing on the phone).
  * "confirm": true needs a server-timed hold (HoldGate): "hold_ms" (default 1000) is how long
    the phone shows the fill; the server requires hold_ms - 0.5 s (min 0.5 s) between arm and run.
  * Every run is logged with the device name; a short per-macro cooldown stops repeats.

The file is re-read when it changes (mtime), so editing it needs no restart.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from . import keymap
from .protocol import ProtocolError
from .system_actions import HoldGate, min_hold_for

log = logging.getLogger("macros")

MAX_MACROS = 48
MAX_CHORDS = 16
MAX_ARGS = 16
MAX_ARG_LEN = 256
MAX_LABEL = 24
COOLDOWN = 1.0
DEFAULT_HOLD_MS = 1000       # confirm-macros: how long the phone's hold lasts unless hold_ms says otherwise
HOLD_MS_RANGE = (1000, 10000)
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

EXAMPLE = {
    "macros": [
        {"id": "terminal", "label": "Terminal", "keys": ["ctrl+alt+t"]},
        {"id": "copy", "label": "Copy", "keys": ["ctrl+c"]},
        {"id": "paste", "label": "Paste", "keys": ["ctrl+v"]},
        {"id": "overview", "label": "Overview", "keys": ["super"]},
        {"id": "close-window", "label": "Close window", "keys": ["alt+f4"], "confirm": True, "hold_ms": 1000},
    ]
}


class MacroConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Macro:
    id: str
    label: str
    kind: str                       # keys | text | launch
    chords: tuple = ()              # keys: tuple of keycode lists
    text: str = ""
    argv: tuple = ()
    confirm: bool = False
    hold_ms: int = DEFAULT_HOLD_MS

    def public(self) -> dict:
        """What the phone may know. Never the command."""
        out = {"id": self.id, "label": self.label, "confirm": self.confirm}
        if self.confirm:
            out["hold_ms"] = self.hold_ms
        return out


def parse_chord(chord: object) -> list[int]:
    """'ctrl+alt+t' -> keycodes, validated by the same keymap as phone typing."""
    if not isinstance(chord, str) or not chord or len(chord) > 64:
        raise MacroConfigError(f"bad chord {chord!r}")
    if chord.endswith("++"):                     # 'ctrl++' means ctrl and the '+' key
        parts, key = chord[:-2].split("+"), "+"
    else:
        *parts, key = chord.split("+")
    mods = [p.strip().lower() for p in parts if p.strip()]
    if key == "super" and not mods:              # the Super key alone (GNOME overview)
        return [keymap.MODS["super"]]
    try:
        return keymap.resolve_key(key.strip() if len(key.strip()) > 1 else key, mods)
    except ProtocolError as exc:
        raise MacroConfigError(f"chord {chord!r}: {exc}") from None


def _parse_one(raw: object, seen: set[str]) -> Macro:
    if not isinstance(raw, dict):
        raise MacroConfigError("each macro must be an object")
    mid = raw.get("id")
    if not isinstance(mid, str) or not ID_RE.match(mid):
        raise MacroConfigError(f"bad id {mid!r} (lowercase letters, digits, - and _, max 32)")
    if mid in seen:
        raise MacroConfigError(f"duplicate id {mid!r}")
    label = raw.get("label", mid)
    if not isinstance(label, str) or not label.strip() or len(label) > MAX_LABEL:
        raise MacroConfigError(f"{mid}: label must be 1..{MAX_LABEL} characters")
    confirm = raw.get("confirm", False)
    if not isinstance(confirm, bool):
        raise MacroConfigError(f"{mid}: confirm must be true or false")
    hold_ms = raw.get("hold_ms", DEFAULT_HOLD_MS)
    if "hold_ms" in raw and not confirm:
        raise MacroConfigError(f"{mid}: hold_ms only makes sense with \"confirm\": true")
    if type(hold_ms) is not int or not HOLD_MS_RANGE[0] <= hold_ms <= HOLD_MS_RANGE[1]:
        raise MacroConfigError(f"{mid}: hold_ms must be a whole number from {HOLD_MS_RANGE[0]} to {HOLD_MS_RANGE[1]}")
    kinds = [k for k in ("keys", "text", "launch") if k in raw]
    if len(kinds) != 1:
        raise MacroConfigError(f"{mid}: needs exactly one of keys, text, launch")
    unknown = set(raw) - {"id", "label", "confirm", "hold_ms", "keys", "text", "launch"}
    if unknown:
        raise MacroConfigError(f"{mid}: unknown field(s) {sorted(unknown)}")
    kind = kinds[0]
    if kind == "keys":
        keys = raw["keys"]
        if not isinstance(keys, list) or not 1 <= len(keys) <= MAX_CHORDS:
            raise MacroConfigError(f"{mid}: keys must be a list of 1..{MAX_CHORDS} chords")
        return Macro(mid, label, kind, chords=tuple(tuple(parse_chord(c)) for c in keys), confirm=confirm, hold_ms=hold_ms)
    if kind == "text":
        try:
            text = keymap.validate_text(raw["text"])
        except ProtocolError as exc:
            raise MacroConfigError(f"{mid}: {exc}") from None
        if not text:
            raise MacroConfigError(f"{mid}: text is empty")
        return Macro(mid, label, kind, text=text, confirm=confirm, hold_ms=hold_ms)
    argv = raw["launch"]
    if (not isinstance(argv, list) or not 1 <= len(argv) <= MAX_ARGS
            or not all(isinstance(a, str) and 0 < len(a) <= MAX_ARG_LEN and "\0" not in a for a in argv)):
        raise MacroConfigError(f"{mid}: launch must be a list of 1..{MAX_ARGS} non-empty strings")
    exe = argv[0] if os.path.isabs(argv[0]) else shutil.which(argv[0])
    if not exe or not os.access(exe, os.X_OK):
        raise MacroConfigError(f"{mid}: program {argv[0]!r} not found or not executable")
    return Macro(mid, label, kind, argv=(exe, *argv[1:]), confirm=confirm, hold_ms=hold_ms)


def check_file_safety(path: Path) -> None:
    st = path.stat()
    if st.st_uid != os.getuid():
        raise MacroConfigError(f"{path} is not owned by you")
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise MacroConfigError(f"{path} is writable by others; run: chmod 600 {path}")


def load(path: Path) -> list[Macro]:
    """Parse and validate the whole file. All-or-nothing: one bad macro rejects the file."""
    check_file_safety(path)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise MacroConfigError(f"cannot read {path}: {exc}") from None
    if not isinstance(data, dict) or not isinstance(data.get("macros"), list):
        raise MacroConfigError('the file must look like {"macros": [ ... ]}')
    if len(data["macros"]) > MAX_MACROS:
        raise MacroConfigError(f"at most {MAX_MACROS} macros")
    seen: set[str] = set()
    out = []
    for raw in data["macros"]:
        m = _parse_one(raw, seen)
        seen.add(m.id)
        out.append(m)
    return out


Launcher = Callable[[tuple], Awaitable[bool]]


async def launch_detached(argv: tuple) -> bool:
    """Start a program and let it live on its own: new session, no stdio, not awaited."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        log.error("launch %s failed: %s", argv[0], exc)
        return False
    asyncio.get_running_loop().create_task(proc.wait())   # reap it when it exits: no zombies
    return True


class MacroDeck:
    def __init__(self, path: Path, launcher: Launcher = launch_detached,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.path = Path(path)
        self._launch = launcher
        self._clock = clock
        self._gate = HoldGate(clock)
        self._stamp: tuple | None = None
        self._macros: dict[str, Macro] = {}
        self._error: str | None = None
        self._last_run: dict[str, float] = {}

    def _refresh(self) -> None:
        try:
            st = self.path.stat()
        except FileNotFoundError:
            self._stamp, self._macros, self._error = None, {}, None
            return
        stamp = (st.st_mtime_ns, st.st_size, st.st_mode, st.st_uid)
        if stamp == self._stamp:
            return
        self._stamp = stamp
        try:
            self._macros = {m.id: m for m in load(self.path)}
            self._error = None
            log.info("loaded %d macro(s) from %s", len(self._macros), self.path)
        except MacroConfigError as exc:
            self._macros, self._error = {}, str(exc)   # fail closed: a broken file runs nothing
            log.error("macros disabled: %s", exc)

    def listing(self) -> tuple[list[dict], str | None]:
        self._refresh()
        return [m.public() for m in self._macros.values()], self._error

    @staticmethod
    def validate_id(value: object) -> str:
        if not isinstance(value, str) or not ID_RE.match(value):
            raise ProtocolError("bad macro id")
        return value

    def arm(self, arms: dict[str, float], mid: object) -> None:
        self._gate.arm(arms, "macro:" + self.validate_id(mid))

    def prepare(self, arms: dict[str, float], mid: object, who: str) -> tuple[Macro | None, str | None]:
        """Check the rules. Returns (macro to run, None) or (None, error code)."""
        mid = self.validate_id(mid)
        self._refresh()
        m = self._macros.get(mid)
        if m is None:
            arms.pop("macro:" + mid, None)
            return None, "unknown_macro"      # e.g. the file changed after the phone listed it
        if m.confirm:
            refused = self._gate.check(arms, "macro:" + mid, min_hold_for(m.hold_ms))
            if refused:
                return None, refused
        now = self._clock()
        last = self._last_run.get(mid)
        if last is not None and now - last < COOLDOWN:
            return None, "cooldown"
        self._last_run[mid] = now
        log.info("macro %r run by %s", mid, who)
        return m, None

    async def launch(self, m: Macro) -> bool:
        return await self._launch(m.argv)
