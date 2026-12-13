"""Live system monitor: read the kernel's own counters from /proc and /sys, nothing else.

How the numbers are made (the kernel only gives cumulative counters, so rates need two samples):
  * CPU %:  /proc/stat lists, per CPU, the time spent in each state since boot (in "jiffies").
            busy% = (delta of non-idle time) / (delta of total time) between two samples.
  * Memory: /proc/meminfo. "Used" = MemTotal - MemAvailable (what apps could still get, which
            correctly counts reclaimable page cache as free).
  * Network: /proc/net/dev byte counters per interface (loopback excluded); rate = delta / dt.
  * Temperature: /sys/class/thermal/thermal_zone*/temp in millidegrees C; prefer the CPU
            package sensor, else the hottest zone.
  * Battery: /sys/class/power_supply/*/ with type "Battery": capacity (%) and status.
  * Disk: statvfs("/") (used = total - available-to-you).
  * Load and uptime: /proc/loadavg, /proc/uptime.

`root` lets tests point everything at a fake /proc + /sys tree. One Monitor is shared by every
connection; a sample is reused for MIN_INTERVAL so N phones do not cause N reads per second.
No process list on purpose: it would reveal what you are doing, and it is not needed here.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Callable

MIN_INTERVAL = 0.9          # seconds a sample is reused
PUSH_INTERVAL = 1.0         # seconds between messages to a subscribed phone
CPU_SENSORS = ("x86_pkg_temp", "cpu-thermal", "cpu_thermal", "k10temp", "coretemp", "soc_thermal")


def _read(path: Path) -> str | None:
    try:
        return path.read_text()
    except OSError:
        return None


def parse_cpu(text: str) -> list[tuple[int, int]]:
    """[(busy, total)] for the aggregate line first, then each core, in jiffies."""
    out = []
    for line in text.splitlines():
        if not line.startswith("cpu"):
            continue
        f = [int(x) for x in line.split()[1:]]
        idle = f[3] + (f[4] if len(f) > 4 else 0)            # idle + iowait
        total = sum(f[:8])                                   # guest time is already in user/nice
        out.append((total - idle, total))
    return out


def parse_meminfo(text: str) -> dict[str, int]:
    out = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            out[key] = int(parts[0]) * (1024 if len(parts) > 1 and parts[1] == "kB" else 1)
    return out


def parse_netdev(text: str) -> tuple[int, int]:
    rx = tx = 0
    for line in text.splitlines()[2:]:
        name, _, rest = line.partition(":")
        if name.strip() == "lo" or not rest:
            continue
        f = rest.split()
        rx += int(f[0])
        tx += int(f[8])
    return rx, tx


def _pct(busy_now: int, total_now: int, busy_before: int, total_before: int) -> float | None:
    dt = total_now - total_before
    if dt <= 0:
        return None
    return round(max(0.0, min(100.0, 100.0 * (busy_now - busy_before) / dt)), 1)


class Monitor:
    def __init__(self, root: str | Path = "/", disk_path: str = "/",
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.root = Path(root)
        self.disk_path = disk_path
        self._clock = clock
        self._prev: tuple[float, list, tuple[int, int] | None] | None = None
        self._cached: tuple[float, dict] | None = None

    def _p(self, rel: str) -> Path:
        return self.root / rel

    def snapshot(self) -> dict:
        now = self._clock()
        if self._cached and now - self._cached[0] < MIN_INTERVAL:
            return self._cached[1]
        stats = self._sample(now)
        self._cached = (now, stats)
        return stats

    def _sample(self, now: float) -> dict:
        cpu = parse_cpu(_read(self._p("proc/stat")) or "")
        net_text = _read(self._p("proc/net/dev"))
        net = parse_netdev(net_text) if net_text else None

        cpu_pct, cores, rx_rate, tx_rate = None, [], None, None
        if self._prev:
            t0, cpu0, net0 = self._prev
            if cpu and len(cpu0) == len(cpu):
                cpu_pct = _pct(*cpu[0], *cpu0[0])
                cores = [_pct(*cpu[i], *cpu0[i]) for i in range(1, len(cpu))]
            dt = now - t0
            if net and net0 and dt > 0:
                rx_rate = max(0, int((net[0] - net0[0]) / dt))
                tx_rate = max(0, int((net[1] - net0[1]) / dt))
        self._prev = (now, cpu, net)

        mem = parse_meminfo(_read(self._p("proc/meminfo")) or "")
        total, avail = mem.get("MemTotal"), mem.get("MemAvailable")
        swap_total, swap_free = mem.get("SwapTotal", 0), mem.get("SwapFree", 0)

        load_text = _read(self._p("proc/loadavg"))
        uptime_text = _read(self._p("proc/uptime"))
        try:
            vfs = os.statvfs(self.disk_path)
            disk_total = vfs.f_blocks * vfs.f_frsize
            disk_used = disk_total - vfs.f_bavail * vfs.f_frsize
        except OSError:
            disk_total = disk_used = None

        return {
            "t": "stats",
            "cpu": cpu_pct,
            "cores": cores,
            "mem_used": total - avail if total is not None and avail is not None else None,
            "mem_total": total,
            "swap_used": swap_total - swap_free,
            "swap_total": swap_total,
            "load": [float(x) for x in load_text.split()[:3]] if load_text else None,
            "temp_c": self._temperature(),
            "battery": self._battery(),
            "net_rx": rx_rate,
            "net_tx": tx_rate,
            "disk_used": disk_used,
            "disk_total": disk_total,
            "uptime": int(float(uptime_text.split()[0])) if uptime_text else None,
        }

    def _temperature(self) -> float | None:
        best, hottest = None, None
        base = self._p("sys/class/thermal")
        for zone in sorted(base.glob("thermal_zone*")) if base.is_dir() else []:
            raw, kind = _read(zone / "temp"), (_read(zone / "type") or "").strip()
            try:
                c = int(raw) / 1000.0
            except (TypeError, ValueError):
                continue
            if not -40 < c < 150:                  # unplugged sensors report nonsense
                continue
            if kind in CPU_SENSORS and best is None:
                best = c
            hottest = c if hottest is None else max(hottest, c)
        value = best if best is not None else hottest
        return round(value, 1) if value is not None else None

    def _battery(self) -> dict | None:
        base = self._p("sys/class/power_supply")
        for dev in sorted(base.iterdir()) if base.is_dir() else []:
            if (_read(dev / "type") or "").strip() != "Battery":
                continue
            try:
                pct = int((_read(dev / "capacity") or "").strip())
            except ValueError:
                continue
            return {"percent": max(0, min(100, pct)), "status": (_read(dev / "status") or "Unknown").strip()[:20]}
        return None
