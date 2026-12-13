"""Finding the PC's LAN address, so the phone gets a URL it can actually open."""
from __future__ import annotations

import ipaddress
import socket


def _usable(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.version == 4 and not (a.is_loopback or a.is_link_local or a.is_unspecified or a.is_multicast)


def lan_ips() -> list[str]:
    """IPv4 addresses a phone on the same Wi-Fi could reach, best guess first."""
    found: list[str] = []
    # Connecting a UDP socket sends nothing; it only asks the kernel which interface it
    # would use to reach the outside, which is the Wi-Fi/LAN one.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # TEST-NET-1: never routed anywhere
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    out: list[str] = []
    for ip in found:
        if _usable(ip) and ip not in out:
            out.append(ip)
    return out


def allowed_origins(port: int, ips: list[str], scheme: str = "https") -> list[str | None]:
    """Origins a browser may present when opening the WebSocket: this server's own addresses.

    A page from any other site (a malicious tab, or a DNS-rebinding page) carries its own
    origin, so it is refused before authentication is even attempted. `None` admits clients
    that send no Origin header at all (CLI tools, test clients, native apps): they are not
    browsers, so there is no cross-site attack to stop, and they still need a valid token.
    """
    hosts = ["linkone.local", "localhost", "127.0.0.1", *ips]
    out: list[str | None] = [f"{scheme}://{h}:{port}" for h in dict.fromkeys(hosts)]
    out.append(None)
    return out


def urls(port: int, ips: list[str] | None = None, scheme: str = "https") -> list[str]:
    return [f"{scheme}://{ip}:{port}/" for ip in (lan_ips() if ips is None else ips)]
