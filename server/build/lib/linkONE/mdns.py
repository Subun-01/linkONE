"""Optional mDNS advertisement (linkone.local). Convenience only: failure is never fatal.

Android Chrome often cannot resolve .local names, so the QR code / numeric URL stays the
primary path. This is a bonus for laptops and iPhones.
"""
from __future__ import annotations

import logging
import socket

log = logging.getLogger("mdns")


class Advertiser:
    def __init__(self) -> None:
        self._zc = None
        self._info = None

    async def start(self, port: int, ips: list[str]) -> bool:
        if not ips:
            return False
        try:
            from zeroconf import ServiceInfo
            from zeroconf.asyncio import AsyncZeroconf

            self._info = ServiceInfo(
                "_http._tcp.local.",
                "linkONE._http._tcp.local.",
                addresses=[socket.inet_aton(ip) for ip in ips],
                port=port,
                server="linkone.local.",
            )
            self._zc = AsyncZeroconf()
            await self._zc.async_register_service(self._info)
        except Exception as exc:  # missing package, no multicast, odd network: all non-fatal
            log.warning("mDNS not available (%s); use the QR code or the IP address", exc)
            await self.stop()
            return False
        log.info("advertising http://linkone.local:%d/", port)
        return True

    async def stop(self) -> None:
        zc, self._zc = self._zc, None
        if zc is not None:
            try:
                if self._info is not None:
                    await zc.async_unregister_service(self._info)
                await zc.async_close()
            except Exception:
                pass
