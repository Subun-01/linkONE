"""System monitor: formulas checked against a fake /proc + /sys tree, plus the WS subscription."""
import asyncio
import json

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from linkONE import monitor as mon
from linkONE.auth import AuthManager
from linkONE.ws_server import Server
from test_keyboard_server import FakeEngine

NETDEV = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: {lo} 0 0 0 0 0 0 0 {lo} 0 0 0 0 0 0 0
 wlan0: {rx} 0 0 0 0 0 0 0 {tx} 0 0 0 0 0 0 0
"""


class Clock:
    def __init__(self):
        self.t = 10.0

    def __call__(self):
        return self.t


def fake_root(tmp_path, *, cpu, rx=0, tx=0, lo=0, zones=(("acpitz", 40000), ("x86_pkg_temp", 55500)),
              battery=("Battery", "87", "Discharging")):
    r = tmp_path / "root"
    (r / "proc/net").mkdir(parents=True, exist_ok=True)
    (r / "proc/stat").write_text("\n".join(cpu) + "\nintr 1 2 3\n")
    (r / "proc/meminfo").write_text("MemTotal: 1000 kB\nMemFree: 100 kB\nMemAvailable: 400 kB\n"
                                    "SwapTotal: 200 kB\nSwapFree: 150 kB\n")
    (r / "proc/loadavg").write_text("0.50 0.25 0.10 1/100 1234\n")
    (r / "proc/uptime").write_text("3725.4 100.0\n")
    (r / "proc/net/dev").write_text(NETDEV.format(rx=rx, tx=tx, lo=lo))
    for i, (kind, milli) in enumerate(zones):
        z = r / f"sys/class/thermal/thermal_zone{i}"
        z.mkdir(parents=True, exist_ok=True)
        (z / "type").write_text(kind + "\n")
        (z / "temp").write_text(f"{milli}\n")
    if battery:
        b = r / "sys/class/power_supply/BAT0"
        b.mkdir(parents=True, exist_ok=True)
        (b / "type").write_text(battery[0] + "\n")
        (b / "capacity").write_text(battery[1] + "\n")
        (b / "status").write_text(battery[2] + "\n")
    return r


# user nice system idle iowait irq softirq steal
CPU0 = ["cpu  100 0 100 700 100 0 0 0", "cpu0 50 0 50 350 50 0 0 0", "cpu1 50 0 50 350 50 0 0 0"]
CPU1 = ["cpu  250 0 150 800 100 0 0 0", "cpu0 200 0 50 350 50 0 0 0", "cpu1 50 0 100 450 50 0 0 0"]


def test_cpu_percent_is_the_busy_share_of_elapsed_jiffies(tmp_path):
    clock = Clock()
    m = mon.Monitor(fake_root(tmp_path, cpu=CPU0), disk_path=str(tmp_path), clock=clock)
    first = m.snapshot()
    assert first["cpu"] is None and first["cores"] == []        # no delta yet
    fake_root(tmp_path, cpu=CPU1)
    clock.t += 1
    s = m.snapshot()
    # total: busy +200 of +300 jiffies = 66.7 %; core0 +150/+150 = 100 %; core1 +50/+150 = 33.3 %
    assert s["cpu"] == 66.7 and s["cores"] == [100.0, 33.3]


def test_iowait_counts_as_idle():
    assert mon.parse_cpu("cpu 0 0 0 50 50 0 0 0") == [(0, 100)]


def test_memory_swap_load_uptime(tmp_path):
    s = mon.Monitor(fake_root(tmp_path, cpu=CPU0), disk_path=str(tmp_path), clock=Clock()).snapshot()
    assert s["mem_total"] == 1000 * 1024 and s["mem_used"] == 600 * 1024    # total - available
    assert s["swap_used"] == 50 * 1024 and s["swap_total"] == 200 * 1024
    assert s["load"] == [0.5, 0.25, 0.1] and s["uptime"] == 3725
    assert 0 < s["disk_used"] <= s["disk_total"]


def test_network_rate_excludes_loopback(tmp_path):
    clock = Clock()
    m = mon.Monitor(fake_root(tmp_path, cpu=CPU0, rx=1000, tx=500, lo=10**9), disk_path=str(tmp_path), clock=clock)
    assert m.snapshot()["net_rx"] is None
    fake_root(tmp_path, cpu=CPU1, rx=3000, tx=1500, lo=2 * 10**9)
    clock.t += 2
    s = m.snapshot()
    assert (s["net_rx"], s["net_tx"]) == (1000, 500)               # bytes per second


def test_cpu_sensor_preferred_else_hottest_and_nonsense_ignored(tmp_path):
    s = mon.Monitor(fake_root(tmp_path, cpu=CPU0), disk_path=str(tmp_path), clock=Clock()).snapshot()
    assert s["temp_c"] == 55.5
    s = mon.Monitor(fake_root(tmp_path / "b", cpu=CPU0, zones=(("acpitz", 41000), ("wifi", 62000), ("bad", -273000))),
                    disk_path=str(tmp_path), clock=Clock()).snapshot()
    assert s["temp_c"] == 62.0


def test_battery_present_absent_and_non_battery_supplies(tmp_path):
    s = mon.Monitor(fake_root(tmp_path, cpu=CPU0), disk_path=str(tmp_path), clock=Clock()).snapshot()
    assert s["battery"] == {"percent": 87, "status": "Discharging"}
    s = mon.Monitor(fake_root(tmp_path / "ac", cpu=CPU0, battery=("Mains", "0", "x")), disk_path=str(tmp_path),
                    clock=Clock()).snapshot()
    assert s["battery"] is None


def test_missing_files_give_nulls_not_crashes(tmp_path):
    (tmp_path / "empty").mkdir()
    s = mon.Monitor(tmp_path / "empty", disk_path=str(tmp_path / "nope"), clock=Clock()).snapshot()
    assert s["cpu"] is None and s["mem_total"] is None and s["temp_c"] is None and s["battery"] is None
    assert s["disk_total"] is None and s["load"] is None


def test_samples_are_shared_within_the_interval(tmp_path):
    clock = Clock()
    m = mon.Monitor(fake_root(tmp_path, cpu=CPU0), disk_path=str(tmp_path), clock=clock)
    a = m.snapshot()
    clock.t += 0.5
    assert m.snapshot() is a                       # N phones do not cause N reads
    clock.t += 0.5
    assert m.snapshot() is not a


def test_no_process_information_is_exposed(tmp_path):
    s = mon.Monitor(fake_root(tmp_path, cpu=CPU0), disk_path=str(tmp_path), clock=Clock()).snapshot()
    assert set(s) == {"t", "cpu", "cores", "mem_used", "mem_total", "swap_used", "swap_total", "load",
                      "temp_c", "battery", "net_rx", "net_tx", "disk_used", "disk_total", "uptime"}


# --- subscription over a real WebSocket --------------------------------------------------------
def run_ws(tmp_path, scenario, interval=0.05):
    async def main():
        auth = AuthManager(tmp_path / "state")
        pin = auth.open_pairing_window()
        server = Server(auth, FakeEngine(), monitor=mon.Monitor(fake_root(tmp_path, cpu=CPU0), disk_path=str(tmp_path)))
        async with serve(server.handler, "127.0.0.1", 0, compression=None) as s:
            async with connect(f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}") as ws:
                await ws.send(json.dumps({"t": "pair", "pin": pin, "name": "t"}))
                await ws.recv(); await ws.recv()
                return await scenario(ws, server)
    old = mon.PUSH_INTERVAL
    import linkONE.ws_server as wss
    wss.PUSH_INTERVAL = interval
    try:
        return asyncio.run(main())
    finally:
        wss.PUSH_INTERVAL = old


def test_ws_subscribe_receives_stats_and_unsubscribe_stops_them(tmp_path):
    async def scenario(ws, server):
        await ws.send(json.dumps({"t": "monitor", "on": True}))
        got = [json.loads(await asyncio.wait_for(ws.recv(), 2)) for _ in range(3)]
        assert all(m["t"] == "stats" for m in got)
        await ws.send(json.dumps({"t": "monitor", "on": False}))
        await ws.send(json.dumps({"t": "ping", "n": 9}))
        while json.loads(await ws.recv())["t"] != "pong":    # drain anything already in flight
            pass
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(ws.recv(), 0.3)
        assert ws not in server._feeds and not server._feeds
    run_ws(tmp_path, scenario)


def test_ws_subscribing_twice_keeps_a_single_feed(tmp_path):
    async def scenario(ws, server):
        for _ in range(3):
            await ws.send(json.dumps({"t": "monitor", "on": True}))
        await ws.send(json.dumps({"t": "ping", "n": 1}))
        while json.loads(await ws.recv())["t"] != "pong":
            pass
        assert len(server._feeds) == 1
    run_ws(tmp_path, scenario)


def test_ws_disconnect_cancels_the_feed(tmp_path):
    async def scenario(ws, server):
        await ws.send(json.dumps({"t": "monitor", "on": True}))
        await asyncio.wait_for(ws.recv(), 2)
        task = next(iter(server._feeds.values()))
        await ws.close()
        for _ in range(50):
            if task.done() and not server._feeds:
                break
            await asyncio.sleep(0.02)
        assert task.done() and not server._feeds
    run_ws(tmp_path, scenario)


@pytest.mark.parametrize("msg", [{"t": "monitor"}, {"t": "monitor", "on": 1}, {"t": "monitor", "on": "yes"}])
def test_ws_malformed_monitor_message_closes(tmp_path, msg):
    async def scenario(ws, server):
        await ws.send(json.dumps(msg))
        with pytest.raises(ConnectionClosed) as exc:
            while True:
                await ws.recv()
        assert exc.value.rcvd.code == 4002
    run_ws(tmp_path, scenario)
