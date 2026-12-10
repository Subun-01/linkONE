"""Serve the phone UI (web/) over plain HTTP on the same port as the WebSocket.

Only an allowlist of file types is served, paths are resolved and checked to stay inside
the web root, and nothing here can reach the engine or the auth state.
"""
from __future__ import annotations

from http import HTTPStatus
from pathlib import Path

from websockets.datastructures import Headers
from websockets.http11 import Request, Response

TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".webmanifest": "application/manifest+json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}

# The page needs no external resources, so forbid them: a compromised CDN or an injected
# script tag cannot load code, and the page cannot talk to anything but this server.
CSP = (
    "default-src 'self'; connect-src 'self' ws: wss:; img-src 'self' data:; "
    "style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'"
)


def make_process_request(web_root: Path):
    root = web_root.resolve()

    def reply(status: HTTPStatus, body: bytes, ctype: str = "text/plain; charset=utf-8") -> Response:
        headers = Headers(
            {
                "Content-Type": ctype,
                "Content-Length": str(len(body)),
                "Cache-Control": "no-store",
                "Content-Security-Policy": CSP,
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Connection": "close",
            }
        )
        return Response(status.value, status.phrase, headers, body)

    def process_request(connection, request: Request):
        # A WebSocket upgrade carries an Upgrade header: let websockets handle it.
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return None

        path = request.path.split("?", 1)[0].split("#", 1)[0]
        if path in ("", "/"):
            path = "/index.html"
        target = (root / path.lstrip("/")).resolve()

        if root not in target.parents or target.suffix not in TYPES:
            return reply(HTTPStatus.NOT_FOUND, b"not found\n")
        try:
            body = target.read_bytes()
        except OSError:
            return reply(HTTPStatus.NOT_FOUND, b"not found\n")
        return reply(HTTPStatus.OK, body, TYPES[target.suffix])

    return process_request
