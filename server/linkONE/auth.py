"""Pairing and token authentication.

Threat model: anyone on the same Wi-Fi can reach the port, and an authenticated client
can inject keystrokes (effectively run code as the user). So:
  * pairing needs a short-lived, single-use PIN that only the PC's owner can see
  * long-term access uses 256-bit random tokens; only their SHA-256 hash is stored
  * failures are rate-limited per IP, and wrong PINs burn the PIN
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Callable

PIN_TTL = 300.0          # seconds a PIN stays valid
PIN_ATTEMPTS = 5         # wrong guesses (across all clients) before the PIN is burned
IP_FAIL_LIMIT = 10       # failures per IP ...
IP_FAIL_WINDOW = 60.0    # ... within this many seconds cause a lockout
MAX_TOKEN_LEN = 200


class PairingError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class AuthManager:
    def __init__(self, state_dir: Path, clock: Callable[[], float] = time.monotonic) -> None:
        self._dir = state_dir
        self._file = state_dir / "devices.json"
        self._clock = clock
        self._pin: str | None = None
        self._pin_expires = 0.0
        self._pin_attempts = 0
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._devices: list[dict] = self._load()

    # --- persistence -------------------------------------------------------------

    def _load(self) -> list[dict]:
        self._dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self._dir, 0o700)
        if not self._file.exists():
            return []
        return json.loads(self._file.read_text())

    def _save(self) -> None:
        tmp = self._file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(self._devices, fh, indent=2)
        os.replace(tmp, self._file)  # atomic: never leaves a half-written file

    @property
    def has_devices(self) -> bool:
        return bool(self._devices)

    # --- rate limiting -----------------------------------------------------------

    def record_failure(self, ip: str) -> None:
        self._failures[ip].append(self._clock())

    def is_locked(self, ip: str) -> bool:
        window = self._failures[ip]
        cutoff = self._clock() - IP_FAIL_WINDOW
        while window and window[0] < cutoff:
            window.popleft()
        return len(window) >= IP_FAIL_LIMIT

    # --- pairing -----------------------------------------------------------------

    def open_pairing_window(self) -> str:
        """Create a fresh PIN. Any previous PIN stops working."""
        self._pin = f"{secrets.randbelow(10**6):06d}"
        self._pin_expires = self._clock() + PIN_TTL
        self._pin_attempts = 0
        return self._pin

    def pairing_open(self) -> bool:
        if self._pin is not None and self._clock() >= self._pin_expires:
            self._pin = None
        return self._pin is not None

    def pair(self, pin: object, name: object, ip: str) -> str:
        """Check the PIN and register a new device. Returns the plaintext token (once)."""
        if not self.pairing_open():
            self.record_failure(ip)
            raise PairingError("no_pairing_window")
        assert self._pin is not None
        good = isinstance(pin, str) and hmac.compare_digest(pin.encode(), self._pin.encode())
        if not good:
            self._pin_attempts += 1
            if self._pin_attempts >= PIN_ATTEMPTS:
                self._pin = None  # burn the PIN
            self.record_failure(ip)
            raise PairingError("bad_pin")
        token = secrets.token_urlsafe(32)
        label = name.strip()[:40] if isinstance(name, str) and name.strip() else "unnamed device"
        self._devices.append(
            {"id": secrets.token_hex(4), "name": label, "hash": _hash(token), "created": int(time.time())}
        )
        self._save()
        self._pin = None  # single use
        return token

    # --- device management -------------------------------------------------------

    def devices(self) -> list[dict]:
        """Paired devices WITHOUT their token hashes."""
        return [{"id": d["id"], "name": d["name"], "created": d["created"]} for d in self._devices]

    def revoke(self, ident: str) -> dict | None:
        """Remove a device by id (or a unique id prefix). Its token stops working at once."""
        if not isinstance(ident, str) or not ident:
            return None
        matches = [d for d in self._devices if d["id"] == ident] or [
            d for d in self._devices if d["id"].startswith(ident)
        ]
        if len(matches) != 1:
            return None
        gone = matches[0]
        self._devices = [d for d in self._devices if d is not gone]
        self._save()
        return {"id": gone["id"], "name": gone["name"]}

    # --- tokens ------------------------------------------------------------------

    def verify_token(self, token: object, ip: str) -> dict | None:
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LEN:
            self.record_failure(ip)
            return None
        digest = _hash(token)
        for device in self._devices:
            if hmac.compare_digest(device["hash"], digest):
                return device
        self.record_failure(ip)
        return None
