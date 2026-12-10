"""Entry point: python -m linkONE [--host H] [--port P] [--pair]"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import signal
import sys
from pathlib import Path

from websockets.asyncio.server import serve

from .auth import PIN_TTL, AuthManager
from .engine_client import EngineClient
from .ws_server import MAX_MESSAGE_BYTES, Server
from .static import make_process_request

log = logging.getLogger("main")

def default_web_root() -> Path:                                # 2. new helper
    return Path(__file__).resolve().parents[2] / "web"


def default_engine_socket() -> str:
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "phone-remote", "engine.sock")


def default_state_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "phone-remote"


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="phone_remote")
    p.add_argument("--host", default="0.0.0.0", help="address to listen on (default: all interfaces)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--engine-socket", default=default_engine_socket())
    p.add_argument("--state-dir", type=Path, default=default_state_dir())
    p.add_argument("--pair", action="store_true", help="open a pairing window at startup")
    p.add_argument("--web-root", type=Path, default=default_web_root())   # 3. in parse_args
    return p.parse_args(argv)


async def amain(args: argparse.Namespace) -> None:
    auth = AuthManager(args.state_dir)
    engine = EngineClient(args.engine_socket)
    server = Server(auth, engine)

    def open_pairing() -> None:
        pin = auth.open_pairing_window()
        print(
            f"\n  PAIRING PIN: {pin}   (valid {int(PIN_TTL // 60)} minutes, single use)\n",
            file=sys.stderr,
            flush=True,
        )

    if args.pair or not auth.has_devices:
        open_pairing()

    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    loop.add_signal_handler(signal.SIGINT, stop.set)
    loop.add_signal_handler(signal.SIGTERM, stop.set)
    loop.add_signal_handler(signal.SIGUSR1, open_pairing)  # kill -USR1 <pid> for a new PIN

    engine_task = asyncio.create_task(engine.run())
    async with serve(
        server.handler,
        args.host,
        args.port,
        compression=None,            # per-message deflate only adds latency for 5-byte frames
        process_request=make_process_request(args.web_root),           # 4. inside serve(...), next to compression=None
        max_size=MAX_MESSAGE_BYTES,  # reject oversized frames before they are buffered

    ):
        log.info("listening on ws://%s:%d", args.host, args.port)
        await stop.wait()
        log.info("shutting down")

    engine_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await engine_task


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(amain(parse_args(sys.argv[1:])))


if __name__ == "__main__":
    main()
