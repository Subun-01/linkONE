import asyncio
import json
import os
import socket
import stat
import threading

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from linkONE import cli, control, net, paths
from linkONE.auth import AuthManager
from linkONE.control import ControlServer, Controller
from linkONE.ws_server import Server


class FakeEngine:
    def __init__(self, connected=True):
        self.connected = connected
        self.sent = []

    def send(self, message, droppable=False):
        self.sent.append(message)
        return True


# --- auth: device management -----------------------------------------------------------------

def _paired(tmp_path, n=2):
    auth = AuthManager(tmp_path / "state")
    tokens = []
    for i in range(n):
        auth.open_pairing_window()
        tokens.append(auth.pair(auth._pin, f"phone{i}", "1.1.1.1"))
    return auth, tokens


def test_devices_listing_never_exposes_token_hashes(tmp_path):
    auth, _ = _paired(tmp_path)
    for d in auth.devices():
        assert set(d) == {"id", "name", "created"}


def test_revoke_by_id_kills_only_that_token_and_persists(tmp_path):
    auth, (t0, t1) = _paired(tmp_path)
    ident = auth.devices()[0]["id"]
    assert auth.revoke(ident)["name"] == "phone0"
    assert auth.verify_token(t0, "1.1.1.1") is None
    assert auth.verify_token(t1, "1.1.1.1") is not None
    assert len(AuthManager(tmp_path / "state").devices()) == 1  # survives a restart


def test_revoke_rejects_unknown_empty_and_ambiguous(tmp_path):
    auth, _ = _paired(tmp_path)
    assert auth.revoke("") is None
    assert auth.revoke("zzzz") is None
    assert auth.revoke(None) is None
    assert len(auth.devices()) == 2


def test_revoke_accepts_a_unique_prefix(tmp_path):
    auth, _ = _paired(tmp_path)
    ident = auth.devices()[0]["id"]
    assert auth.revoke(ident[:6]) is not None


# --- the control socket ----------------------------------------------------------------------

def short_sock(tmp_path_factory_dir):
    # AF_UNIX paths are limited to ~108 bytes; pytest's tmp_path can be longer.
    return os.path.join(tmp_path_factory_dir, "c.sock")


@pytest.fixture
def sockdir():
    import tempfile
    d = tempfile.mkdtemp(prefix="lk")
    yield d
    import shutil
    shutil.rmtree(d, ignore_errors=True)


def run_control(tmp_path, sockdir, scenario, engine_connected=True):
    """Start the real control server (and WS server) in a thread; run `scenario` in the test thread."""
    path = os.path.join(sockdir, "run", "control.sock")
    ready = threading.Event()
    stop = {}
    box = {}

    async def serve_all():
        auth, tokens = _paired(tmp_path)
        engine = FakeEngine(engine_connected)
        server = Server(auth, engine)
        ctl = ControlServer(path, Controller(auth, server, engine, 8765))
        await ctl.start()
        async with serve(server.handler, "127.0.0.1", 0, compression=None) as s:
            box.update(auth=auth, tokens=tokens, server=server, ws_port=s.sockets[0].getsockname()[1])
            stop["ev"] = asyncio.Event()
            stop["loop"] = asyncio.get_running_loop()
            ready.set()
            await stop["ev"].wait()
        await ctl.stop()

    t = threading.Thread(target=lambda: asyncio.run(serve_all()), daemon=True)
    t.start()
    assert ready.wait(5)
    try:
        return scenario(path, box)
    finally:
        stop["loop"].call_soon_threadsafe(stop["ev"].set)
        t.join(5)


def test_socket_permissions_are_private(tmp_path, sockdir):
    def scenario(path, box):
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        assert stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode) == 0o700
    run_control(tmp_path, sockdir, scenario)


def test_status_and_unknown_command(tmp_path, sockdir):
    def scenario(path, box):
        st = control.request(path, {"cmd": "status"})
        assert st["ok"] and st["engine"] is True and st["devices"] == 2 and st["port"] == 8765
        assert control.request(path, {"cmd": "rm -rf"})["ok"] is False
    run_control(tmp_path, sockdir, scenario)


def test_status_reports_engine_offline(tmp_path, sockdir):
    def scenario(path, box):
        assert control.request(path, {"cmd": "status"})["engine"] is False
    run_control(tmp_path, sockdir, scenario, engine_connected=False)


def test_garbage_does_not_kill_the_server(tmp_path, sockdir):
    def scenario(path, box):
        for junk in (b"not json\n", b"[1,2]\n", b"\n", b"x" * 10000 + b"\n"):
            with socket.socket(socket.AF_UNIX) as s:
                s.settimeout(3)
                s.connect(path)
                s.sendall(junk)
                reply = json.loads(s.recv(4096))
                assert reply["ok"] is False
        assert control.request(path, {"cmd": "status"})["ok"]
    run_control(tmp_path, sockdir, scenario)


def test_pair_command_opens_a_working_pin(tmp_path, sockdir):
    def scenario(path, box):
        r = control.request(path, {"cmd": "pair"})
        assert r["ok"] and len(r["pin"]) == 6 and r["ttl"] == 300
        assert box["auth"].pairing_open()
    run_control(tmp_path, sockdir, scenario)


def test_a_different_uid_is_refused(tmp_path, sockdir, monkeypatch):
    def scenario(path, box):
        # The server thinks it runs as another user, so our (real) uid no longer matches.
        monkeypatch.setattr(control.os, "getuid", lambda: os.geteuid() + 1)
        try:
            r = control.request(path, {"cmd": "status"})
        except (ConnectionError, ValueError):
            return  # closed without answering: refused
        assert r.get("ok") is not True
    run_control(tmp_path, sockdir, scenario)


def test_stale_socket_is_replaced_but_a_live_one_is_not(tmp_path, sockdir):
    path = os.path.join(sockdir, "run", "control.sock")
    os.makedirs(os.path.dirname(path))
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(path)
    stale.close()  # file remains, nobody listening: a crash leftover

    async def go():
        ctl = ControlServer(path, lambda r: asyncio.sleep(0, {"ok": True}))
        await ctl.start()
        dup = ControlServer(path, lambda r: asyncio.sleep(0, {"ok": True}))
        with pytest.raises(RuntimeError):
            await dup.start()
        await ctl.stop()
        assert not os.path.exists(path)
    asyncio.run(go())


def test_revoke_disconnects_a_live_phone(tmp_path, sockdir):
    def scenario(path, box):
        async def phone():
            async with connect(f"ws://127.0.0.1:{box['ws_port']}") as ws:
                await ws.send(json.dumps({"t": "auth", "token": box["tokens"][0]}))
                assert json.loads(await ws.recv())["t"] == "ready"
                devs = await asyncio.to_thread(control.request, path, {"cmd": "devices"})
                mine = [d for d in devs["devices"] if d["name"] == "phone0"][0]
                assert mine["connected"] is True
                res = await asyncio.to_thread(control.request, path, {"cmd": "revoke", "id": mine["id"]})
                assert res["ok"] and res["disconnected"] == 1
                async def drain():
                    while True:
                        await ws.recv()
                with pytest.raises(ConnectionClosed):
                    await asyncio.wait_for(drain(), 3)  # a hang here means the phone was NOT kicked
                return ws.close_code
            
        assert asyncio.run(phone()) == 4001
        # and the revoked token cannot come back
        async def again():
            async with connect(f"ws://127.0.0.1:{box['ws_port']}") as ws:
                await ws.send(json.dumps({"t": "auth", "token": box["tokens"][0]}))
                await ws.recv()  # error message
                with pytest.raises(ConnectionClosed):
                    await ws.recv()
        asyncio.run(again())
    run_control(tmp_path, sockdir, scenario)


# --- CLI ---------------------------------------------------------------------------------------

def cli_run(argv, path):
    lines = []
    args = cli.build_parser().parse_args(["--sock", path, *argv])
    rc = cli.COMMANDS[args.command](args, out=lambda *a: lines.append(" ".join(map(str, a))))
    return rc, "\n".join(lines)


def test_cli_devices_pair_status_revoke(tmp_path, sockdir):
    def scenario(path, box):
        rc, out = cli_run(["devices"], path)
        assert rc == 0 and "phone0" in out and "phone1" in out
        rc, out = cli_run(["pair"], path)
        assert rc == 0 and "PIN:" in out
        rc, out = cli_run(["status"], path)
        assert rc == 0 and "engine:         connected" in out
        ident = box["auth"].devices()[0]["id"]
        rc, out = cli_run(["revoke", ident], path)
        assert rc == 0 and "Revoked" in out
        rc, out = cli_run(["revoke", "nope"], path)
        assert rc == 1
    run_control(tmp_path, sockdir, scenario)


def test_cli_status_exit_code_flags_a_dead_engine(tmp_path, sockdir):
    def scenario(path, box):
        rc, out = cli_run(["status"], path)
        assert rc == 2 and "NOT connected" in out
    run_control(tmp_path, sockdir, scenario, engine_connected=False)


def test_cli_without_server_says_so(sockdir, capsys):
    rc, _ = cli_run(["status"], os.path.join(sockdir, "none.sock"))
    assert rc == 1
    assert "not running" in capsys.readouterr().err


def test_qr_renders_scannable_text():
    out = cli.render_qr("http://192.168.1.20:8765/")
    assert len(out.splitlines()) > 10 and any(ch in out for ch in "█▀▄")


def test_qr_light_mode_is_a_true_inversion():
    dark = cli.render_qr("http://192.168.1.20:8765/")
    light = cli.render_qr("http://192.168.1.20:8765/", light_terminal=True)
    assert dark != light
    assert light.translate(cli._INVERT) == dark  # inverting twice gives the original back


def test_doctor_names_a_fix_for_each_failure(sockdir):
    checks = cli.run_doctor(os.path.join(sockdir, "none.sock"), os.path.join(sockdir, "none"), uinput=os.path.join(sockdir, "nouinput"))
    fails = [c for c in checks if c[0] == "fail"]
    assert len(fails) >= 3
    assert all(c[2] for c in fails)  # every failure comes with advice


# --- paths and net -------------------------------------------------------------------------------

def test_state_dir_migrates_the_old_config_once(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    old = tmp_path / "phone-remote"
    old.mkdir()
    (old / "devices.json").write_text("[]")
    new = paths.state_dir()
    assert new == tmp_path / "linkone" and (new / "devices.json").exists() and not old.exists()
    assert paths.state_dir() == new  # idempotent


def test_state_dir_does_not_clobber_existing_new_config(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "linkone").mkdir()
    (tmp_path / "linkone" / "devices.json").write_text("NEW")
    (tmp_path / "phone-remote").mkdir()
    paths.state_dir()
    assert (tmp_path / "linkone" / "devices.json").read_text() == "NEW"


def test_net_filters_unusable_addresses():
    assert not net._usable("127.0.0.1") and not net._usable("169.254.1.1") and not net._usable("::1")
    assert net._usable("192.168.1.20")
    assert net.urls(8765, ["192.168.1.20"]) == ["https://192.168.1.20:8765/"]
    assert net.urls(8765, ["192.168.1.20"], "http") == ["http://192.168.1.20:8765/"]


def test_allowed_origins_are_this_servers_own_addresses():
    o = net.allowed_origins(8765, ["192.168.1.20"])
    assert "https://192.168.1.20:8765" in o and "https://linkone.local:8765" in o
    assert None in o and not any(x and x.startswith("http://") for x in o)
    assert "https://evil.example:8765" not in o
    assert all(x is None or x.startswith("http://") for x in net.allowed_origins(8765, ["10.0.0.5"], "http"))
