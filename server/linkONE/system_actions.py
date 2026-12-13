"""Lock / suspend / power off, with a server-enforced "hold to confirm".

Policy lives here; the commands are FIXED argument lists. The phone only ever names an
action from ACTIONS: it cannot supply any part of a command line.

Destructive actions (suspend, poweroff) need a hold: the phone sends `system_arm` when the
finger goes down and `system` after 3 s of holding. The server checks the elapsed time itself,
so a buggy or hostile client that skips the hold is refused. Lock is reversible and instant.

Per connection, `arms` maps action -> time it was armed. An arm is single-use, expires after
ARM_TTL, and is consumed by ANY attempt (so a refused attempt needs a fresh hold).
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

from .protocol import ProtocolError

log = logging.getLogger("system")

ACTIONS: dict[str, list[str]] = {
    "lock": ["loginctl", "lock-session"],
    "suspend": ["systemctl", "suspend"],
    "poweroff": ["systemctl", "poweroff"],
}
NEEDS_HOLD = frozenset({"suspend", "poweroff"})

MIN_HOLD = 2.5      # seconds; the phone holds 3 s, the gap absorbs network jitter
JITTER = 0.5        # seconds the server forgives between the phone's timer and its own


def min_hold_for(hold_ms: int) -> float:
    """Server-side minimum for a hold the phone times as `hold_ms` (3000 ms -> 2.5 s)."""
    return max(0.5, hold_ms / 1000 - JITTER)
ARM_TTL = 15.0      # an arm older than this is stale
COOLDOWN = {"lock": 2.0, "suspend": 10.0, "poweroff": 10.0}
COMMAND_TIMEOUT = 10.0

Runner = Callable[[list[str]], Awaitable[int]]


async def run_command(argv: list[str]) -> int:
    """Run a fixed command, no shell. Returns its exit code (127 if it is missing)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    except FileNotFoundError:
        return 127
    try:
        return await asyncio.wait_for(proc.wait(), COMMAND_TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        return 124


class HoldGate:
    """Server-timed "hold to confirm", shared by system actions and confirm-macros.

    `arms` is per connection: key -> time armed. An arm is single-use, consumed by ANY check,
    and must be between MIN_HOLD and ARM_TTL old.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock

    def arm(self, arms: dict[str, float], key: str) -> None:
        arms[key] = self._clock()

    def check(self, arms: dict[str, float], key: str, min_hold: float = MIN_HOLD) -> str | None:
        armed_at = arms.pop(key, None)      # consumed whatever happens next
        if armed_at is None:
            return "not_armed"
        held = self._clock() - armed_at
        if held < min_hold:
            return "too_soon"
        if held > ARM_TTL:
            return "expired"
        return None


def validate_action(value: object) -> str:
    if not isinstance(value, str) or value not in ACTIONS:
        raise ProtocolError("unknown system action")
    return value


class SystemActions:
    def __init__(self, runner: Runner = run_command, clock: Callable[[], float] = time.monotonic) -> None:
        self._run = runner
        self._clock = clock
        self._gate = HoldGate(clock)
        self._last_run: dict[str, float] = {}

    def arm(self, arms: dict[str, float], action: object) -> None:
        """The finger went down on a destructive button. Malformed or non-destructive: protocol error."""
        name = validate_action(action)
        if name not in NEEDS_HOLD:
            raise ProtocolError("this action needs no arming")
        self._gate.arm(arms, name)

    @staticmethod
    def cancel(arms: dict[str, float]) -> None:
        arms.clear()

    async def execute(self, arms: dict[str, float], action: object, who: str) -> str | None:
        """Run the action if the rules allow. Returns None on success, else an error code."""
        name = validate_action(action)
        now = self._clock()
        if name in NEEDS_HOLD:
            refused = self._gate.check(arms, name)
            if refused:
                return refused
        last = self._last_run.get(name)
        if last is not None and now - last < COOLDOWN[name]:
            return "cooldown"
        self._last_run[name] = now
        log.warning("system action %r requested by %s", name, who)   # no secrets: name only
        code = await self._run(ACTIONS[name])
        if code != 0:
            log.error("system action %r failed (exit %s)", name, code)
            return "failed"
        return None
