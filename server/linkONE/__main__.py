"""Entry point.

    linkone                     run the server (what the systemd service does)
    linkone pair|devices|revoke|status|qr|doctor     manage a running server
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
from pathlib import Path

from websockets.asyncio.server import serve

from . import cli, net, paths, tls
from .auth import PIN_TTL, AuthManager
from .control import ControlServer, Controller
from .engine_client import EngineClient
from .macros import MacroDeck
from .mirror import Mirror, MirrorConfig
from .mdns import Advertiser
from .static import make_process_request
from .ws_server import MAX_MESSAGE_BYTES, Server

log = logging.getLogger("main")


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="linkone")
    p.add_argument("--host", default="0.0.0.0", help="address to listen on (default: all interfaces)")
    p.add_argument("--port", type=int, default=paths.DEFAULT_PORT)
    p.add_argument("--engine-socket", default=paths.engine_socket())
    p.add_argument("--control-socket", default=paths.control_socket())
    p.add_argument("--state-dir", type=Path, default=None)
    p.add_argument("--web-root", type=Path, default=paths.web_root(), help="directory with the phone UI")
    p.add_argument("--pair", action="store_true", help="open a pairing window at startup")
    p.add_argument("--insecure-http", action="store_true",
                   help="DEV ONLY: serve plain http/ws (tokens are readable on the network)")
    p.add_argument("--tls-dir", type=Path, default=None, help="where the CA and server certificate live")
    p.add_argument("--mirror-source", choices=["portal", "test"], default="portal",
                   help="screen mirror source; 'test' streams a moving test pattern (no screen access)")
    p.add_argument("--capture-python", default="/usr/bin/python3",
                   help="interpreter with python3-gi + GStreamer, used only for the capture process")
    p.add_argument("--no-mdns", action="store_true", help="do not advertise linkone.local")
    return p.parse_args(argv)


async def amain(args: argparse.Namespace) -> None:
    state = args.state_dir or paths.state_dir()
    auth = AuthManager(state)
    engine = EngineClient(args.engine_socket)
    mirror = Mirror(MirrorConfig(python=args.capture_python, source=args.mirror_source,
                                 token_file=state / "mirror.token"))
    server = Server(auth, engine, macros=MacroDeck(state / "macros.json"), mirror=mirror)
    ips = net.lan_ips()
    ssl_ctx = None
    if args.insecure_http:
        log.warning("INSECURE: serving plain HTTP/WS. Tokens are readable by anyone on the network.")
    else:
        pki = tls.Pki(args.tls_dir or paths.state_dir() / "tls")
        if pki.ensure_ca():
            log.info("created a local CA; install %s on your phone (see: linkone cert)", pki.ca_crt)
        if pki.ensure_leaf(ips):
            log.info("issued a server certificate for %s", ", ".join(sorted(tls.wanted_names(ips))))
        ssl_ctx = pki.server_context()
    scheme = "http" if args.insecure_http else "https"
    control = ControlServer(args.control_socket, Controller(auth, server, engine, args.port, scheme))
    await control.start()  # fails fast if another server is already running
    mdns = Advertiser()

    def open_pairing() -> None:
        pin = auth.open_pairing_window()
        print(f"\n  PAIRING PIN: {pin}   (valid {int(PIN_TTL // 60)} minutes, single use)\n",
              file=sys.stderr, flush=True)

    if args.pair or not auth.has_devices:
        open_pairing()

    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    loop.add_signal_handler(signal.SIGINT, stop.set)
    loop.add_signal_handler(signal.SIGTERM, stop.set)
    loop.add_signal_handler(signal.SIGUSR1, open_pairing)  # kill -USR1 <pid> for a new PIN

    engine_task = asyncio.create_task(engine.run())
    try:
        async with serve(
            server.handler,
            args.host,
            args.port,
            process_request=make_process_request(args.web_root),
            compression=None,            # per-message deflate only adds latency for 5-byte frames
            max_size=MAX_MESSAGE_BYTES,  # reject oversized frames before they are buffered
            ssl=ssl_ctx,                 # None only with --insecure-http
            origins=net.allowed_origins(args.port, ips, scheme),  # stop cross-site WebSocket hijacking
        ):
            for u in net.urls(args.port, ips, scheme):
                log.info("phone URL: %s", u)
            if not args.no_mdns:
                await mdns.start(args.port, ips)
            await stop.wait()
            log.info("shutting down")
    finally:
        await mdns.stop()
        await control.stop()
        engine_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await engine_task


def main() -> None:
    argv = sys.argv[1:]
    if argv and argv[0] in cli.SUBCOMMANDS:
        sys.exit(cli.main(argv))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(amain(parse_args(argv)))
    except (RuntimeError, tls.TlsError) as exc:
        print(f"linkone: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
