"""Lock / suspend / poweroff: fixed commands, server-enforced hold, cooldown, no real commands run."""
import asyncio
import json

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from linkONE import system_actions as sa
from linkONE.auth import AuthManager
from linkONE.protocol import ProtocolError
from linkONE.ws_server import Server
from test_keyboard_server import FakeEngine


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Runner:
    def __init__(self, code=0):
        self.calls, self.code = [], code

    async def __call__(self, argv):
        self.calls.append(list(argv))
        return self.code


@pytest.fixture
def env():
    clock, runner = Clock(), Runner()
    return sa.SystemActions(runner=runner, clock=clock), clock, runner, {}


def run(coro):
    return asyncio.run(coro)


def test_commands_are_fixed_and_shell_free():
    assert set(sa.ACTIONS) == {"lock", "suspend", "poweroff"}
    for argv in sa.ACTIONS.values():
        assert isinstance(argv, list) and all(isinstance(a, str) and " " not in a for a in argv)
    assert sa.ACTIONS["suspend"] == ["systemctl", "suspend"]


@pytest.mark.parametrize("bad", [None, 5, "", "reboot", "lock; rm -rf ~", "LOCK", ["lock"], {"a": 1}])
def test_unknown_actions_are_protocol_errors(env, bad):
    s, _, runner, arms = env
    with pytest.raises(ProtocolError):
        s.arm(arms, bad)
    with pytest.raises(ProtocolError):
        run(s.execute(arms, bad, "t"))
    assert runner.calls == []


def test_lock_needs_no_hold_and_cannot_be_armed(env):
    s, _, runner, arms = env
    assert run(s.execute(arms, "lock", "phone")) is None
    assert runner.calls == [["loginctl", "lock-session"]]
    with pytest.raises(ProtocolError):
        s.arm(arms, "lock")


def test_destructive_action_without_arm_is_refused(env):
    s, _, runner, arms = env
    for action in ("suspend", "poweroff"):
        assert run(s.execute(arms, action, "t")) == "not_armed"
    assert runner.calls == []


def test_hold_too_short_refused_and_consumes_the_arm(env):
    s, clock, runner, arms = env
    s.arm(arms, "suspend")
    clock.t += sa.MIN_HOLD - 0.1
    assert run(s.execute(arms, "suspend", "t")) == "too_soon"
    assert run(s.execute(arms, "suspend", "t")) == "not_armed"   # consumed: must hold again
    assert runner.calls == []


def test_full_hold_runs_once_then_needs_a_new_hold(env):
    s, clock, runner, arms = env
    s.arm(arms, "suspend")
    clock.t += 3.0
    assert run(s.execute(arms, "suspend", "t")) is None
    assert runner.calls == [["systemctl", "suspend"]]
    assert run(s.execute(arms, "suspend", "t")) == "not_armed"


def test_stale_arm_expires(env):
    s, clock, runner, arms = env
    s.arm(arms, "poweroff")
    clock.t += sa.ARM_TTL + 1
    assert run(s.execute(arms, "poweroff", "t")) == "expired"
    assert runner.calls == []


def test_arming_one_action_does_not_authorise_another(env):
    s, clock, runner, arms = env
    s.arm(arms, "suspend")
    clock.t += 3
    assert run(s.execute(arms, "poweroff", "t")) == "not_armed"
    assert runner.calls == []


def test_cancel_clears_arms(env):
    s, clock, runner, arms = env
    s.arm(arms, "poweroff")
    s.cancel(arms)
    clock.t += 3
    assert run(s.execute(arms, "poweroff", "t")) == "not_armed"


def test_cooldown_blocks_a_second_run_even_after_a_new_hold(env):
    s, clock, runner, arms = env
    s.arm(arms, "suspend"); clock.t += 3
    assert run(s.execute(arms, "suspend", "t")) is None
    s.arm(arms, "suspend"); clock.t += 3                      # 3 s < 10 s cooldown
    assert run(s.execute(arms, "suspend", "t")) == "cooldown"
    s.arm(arms, "suspend"); clock.t += 8
    assert run(s.execute(arms, "suspend", "t")) is None
    assert len(runner.calls) == 2


def test_failed_command_is_reported():
    s = sa.SystemActions(runner=Runner(code=1), clock=Clock())
    assert run(s.execute({}, "lock", "t")) == "failed"


def test_missing_command_returns_127_without_raising():
    assert run(sa.run_command(["/nonexistent/linkone-test"])) == 127


# --- over a real WebSocket ------------------------------------------------------------------
def run_ws(tmp_path, scenario, clock=None):
    clock, runner = clock or Clock(), Runner()

    async def main():
        auth = AuthManager(tmp_path / "state")
        pin = auth.open_pairing_window()
        server = Server(auth, FakeEngine(), sa.SystemActions(runner=runner, clock=clock))
        async with serve(server.handler, "127.0.0.1", 0, compression=None) as s:
            port = s.sockets[0].getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}") as ws:
                await ws.send(json.dumps({"t": "pair", "pin": pin, "name": "test"}))
                await ws.recv(); await ws.recv()
                return await scenario(ws, clock, runner)

    return asyncio.run(main())


async def sync(ws):
    """Wait until the server has processed everything sent so far."""
    assert (await ask(ws, {"t": "ping", "n": 7}))["t"] == "pong"


async def ask(ws, msg):
    await ws.send(json.dumps(msg))
    return json.loads(await ws.recv())


def test_ws_lock_and_hold_flow(tmp_path):
    async def scenario(ws, clock, runner):
        assert await ask(ws, {"t": "system", "action": "lock"}) == {"t": "system_result", "action": "lock", "ok": True}
        r = await ask(ws, {"t": "system", "action": "poweroff"})
        assert r == {"t": "system_result", "action": "poweroff", "ok": False, "error": "not_armed"}
        await ws.send(json.dumps({"t": "system_arm", "action": "poweroff"}))
        await sync(ws)
        clock.t += 3
        assert (await ask(ws, {"t": "system", "action": "poweroff"}))["ok"] is True
        assert runner.calls == [["loginctl", "lock-session"], ["systemctl", "poweroff"]]
    run_ws(tmp_path, scenario)


def test_ws_arm_is_per_connection_not_global(tmp_path):
    """Phone A holding the button must not authorise phone B."""
    clock, runner = Clock(), Runner()

    async def main():
        auth = AuthManager(tmp_path / "state")
        server = Server(auth, FakeEngine(), sa.SystemActions(runner=runner, clock=clock))
        async with serve(server.handler, "127.0.0.1", 0, compression=None) as srv:
            port = srv.sockets[0].getsockname()[1]

            async def phone(name):
                ws = await connect(f"ws://127.0.0.1:{port}")
                await ws.send(json.dumps({"t": "pair", "pin": auth.open_pairing_window(), "name": name}))
                await ws.recv(); await ws.recv()
                return ws

            a, b = await phone("A"), await phone("B")
            await a.send(json.dumps({"t": "system_arm", "action": "suspend"}))
            await sync(a)
            clock.t += 3
            assert (await ask(b, {"t": "system", "action": "suspend"}))["error"] == "not_armed"
            assert runner.calls == []
            assert (await ask(a, {"t": "system", "action": "suspend"}))["ok"] is True
            await a.close(); await b.close()

    asyncio.run(main())


@pytest.mark.parametrize("msg", [
    {"t": "system", "action": "reboot"},
    {"t": "system", "action": None},
    {"t": "system", "action": "lock; id"},
    {"t": "system_arm", "action": "lock"},
    {"t": "system_arm"},
])
def test_ws_malformed_system_messages_close_the_connection(tmp_path, msg):
    async def scenario(ws, clock, runner):
        await ws.send(json.dumps(msg))
        with pytest.raises(ConnectionClosed) as exc:
            while True:
                await ws.recv()
        assert exc.value.rcvd.code == 4002
        assert runner.calls == []
    run_ws(tmp_path, scenario)


def test_ws_cancel_disarms(tmp_path):
    async def scenario(ws, clock, runner):
        await ws.send(json.dumps({"t": "system_arm", "action": "suspend"}))
        await ws.send(json.dumps({"t": "system_cancel"}))
        await sync(ws)
        clock.t += 3
        assert (await ask(ws, {"t": "system", "action": "suspend"}))["error"] == "not_armed"
        assert runner.calls == []
    run_ws(tmp_path, scenario)
