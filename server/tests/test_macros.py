"""Macro deck: config validation, file safety, no command leaks, hold/cooldown, reload, WS flow."""
import asyncio
import json
import os
from types import SimpleNamespace

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from linkONE import cli, keymap, macros
from linkONE.auth import AuthManager
from linkONE.ws_server import Server
from test_keyboard_server import FakeEngine

CTRL, ALT, SHIFT, SUPER = keymap.MODS["ctrl"], keymap.MODS["alt"], keymap.MODS["shift"], keymap.MODS["super"]


def write(path, data, mode=0o600):
    path.write_text(json.dumps(data) if not isinstance(data, str) else data)
    os.chmod(path, mode)
    return path


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Launcher:
    def __init__(self, ok=True):
        self.calls, self.ok = [], ok

    async def __call__(self, argv):
        self.calls.append(tuple(argv))
        return self.ok


# --- parsing -----------------------------------------------------------------------------
def test_chords_use_the_keyboard_keymap():
    assert macros.parse_chord("ctrl+alt+t") == [CTRL, ALT, keymap.CHARS["t"][0]]
    assert macros.parse_chord("alt+f4") == [ALT, keymap.NAMED["f4"]]
    assert macros.parse_chord("ctrl+shift+T") == [CTRL, SHIFT, keymap.CHARS["T"][0]]
    assert macros.parse_chord("ctrl++") == [CTRL, SHIFT, keymap.CHARS["+"][0]]
    assert macros.parse_chord("super") == [SUPER]
    assert macros.parse_chord("playpause") == [keymap.MEDIA["playpause"]]


@pytest.mark.parametrize("bad", ["", "ctrl+", "hyper+x", "ctrl+nosuchkey", "ctrl+ctrl+x", 5, "x" * 70])
def test_bad_chords_are_config_errors(bad):
    with pytest.raises(macros.MacroConfigError):
        macros.parse_chord(bad)


def test_example_file_is_valid(tmp_path):
    deck = macros.load(write(tmp_path / "m.json", macros.EXAMPLE))
    assert [m.id for m in deck] == [m["id"] for m in macros.EXAMPLE["macros"]]


def test_launch_resolves_the_program_to_an_absolute_path(tmp_path):
    deck = macros.load(write(tmp_path / "m.json", {"macros": [{"id": "t", "launch": ["true", "--x"]}]}))
    assert os.path.isabs(deck[0].argv[0]) and deck[0].argv[1:] == ("--x",)


@pytest.mark.parametrize("entry", [
    {"id": "Bad", "keys": ["a"]},                       # uppercase id
    {"id": "a b", "keys": ["a"]},
    {"id": "x", "keys": ["a"], "text": "b"},            # two kinds
    {"id": "x"},                                        # no kind
    {"id": "x", "shell": "rm -rf ~"},                   # no shell type exists
    {"id": "x", "keys": ["a"], "run": "evil"},          # unknown field
    {"id": "x", "launch": "firefox"},                   # must be a list (no shell string)
    {"id": "x", "launch": ["definitely-not-a-program-xyz"]},
    {"id": "x", "launch": ["true", "a\0b"]},
    {"id": "x", "keys": []},
    {"id": "x", "text": ""},
    {"id": "x", "label": "y" * 40, "keys": ["a"]},
    {"id": "x", "keys": ["a"], "confirm": "yes"},
])
def test_invalid_entries_reject_the_whole_file(tmp_path, entry):
    with pytest.raises(macros.MacroConfigError):
        macros.load(write(tmp_path / "m.json", {"macros": [{"id": "ok", "keys": ["a"]}, entry]}))


def test_duplicate_ids_rejected(tmp_path):
    with pytest.raises(macros.MacroConfigError):
        macros.load(write(tmp_path / "m.json", {"macros": [{"id": "a", "keys": ["a"]}, {"id": "a", "keys": ["b"]}]}))


@pytest.mark.parametrize("mode", [0o620, 0o602, 0o666])
def test_file_writable_by_others_is_refused(tmp_path, mode):
    with pytest.raises(macros.MacroConfigError, match="writable by others"):
        macros.load(write(tmp_path / "m.json", macros.EXAMPLE, mode))


# --- the deck ------------------------------------------------------------------------------
def deck_with(tmp_path, data, **kw):
    clock, launcher = Clock(), Launcher()
    d = macros.MacroDeck(write(tmp_path / "m.json", data), launcher=launcher, clock=clock, **kw)
    return d, clock, launcher


def test_listing_never_exposes_commands(tmp_path):
    d, *_ = deck_with(tmp_path, {"macros": [{"id": "f", "label": "Files", "launch": ["true", "--secret-arg"]},
                                            {"id": "s", "label": "Sig", "text": "my secret text", "confirm": True}]})
    items, err = d.listing()
    assert err is None
    assert items == [{"id": "f", "label": "Files", "confirm": False},
                     {"id": "s", "label": "Sig", "confirm": True, "hold_ms": macros.DEFAULT_HOLD_MS}]
    assert "secret" not in json.dumps(items)


def test_broken_file_fails_closed_and_recovers_when_fixed(tmp_path):
    d, *_ = deck_with(tmp_path, macros.EXAMPLE)
    assert len(d.listing()[0]) == len(macros.EXAMPLE["macros"])
    write(d.path, "{not json")
    os.utime(d.path, ns=(1, 1))                         # make sure the change is visible
    items, err = d.listing()
    assert items == [] and err
    assert d.prepare({}, "terminal", "t") == (None, "unknown_macro")
    write(d.path, macros.EXAMPLE)
    os.utime(d.path, ns=(2, 2))
    assert len(d.listing()[0]) == len(macros.EXAMPLE["macros"])


def test_loosened_permissions_disable_the_deck(tmp_path):
    d, *_ = deck_with(tmp_path, macros.EXAMPLE)
    assert d.listing()[1] is None
    os.chmod(d.path, 0o666)
    assert d.listing() == ([], d.listing()[1]) and "writable" in d.listing()[1]


def test_missing_file_is_an_empty_deck(tmp_path):
    d = macros.MacroDeck(tmp_path / "none.json")
    assert d.listing() == ([], None)


def test_confirm_macro_default_hold_is_1000_ms(tmp_path):
    """Phone fills for 1.0 s; the server forgives 0.5 s of jitter, so it needs >= 0.5 s."""
    d, clock, _ = deck_with(tmp_path, {"macros": [{"id": "c", "keys": ["alt+f4"], "confirm": True}]})
    arms = {}
    assert d.prepare(arms, "c", "t") == (None, "not_armed")
    d.arm(arms, "c"); clock.t += 0.3
    assert d.prepare(arms, "c", "t") == (None, "too_soon")
    d.arm(arms, "c"); clock.t += 1.0
    m, err = d.prepare(arms, "c", "t")
    assert err is None and m.id == "c"


def test_hold_ms_is_set_per_macro_and_enforced_by_the_server(tmp_path):
    d, clock, _ = deck_with(tmp_path, {"macros": [{"id": "slow", "keys": ["a"], "confirm": True, "hold_ms": 3000}]})
    assert d.listing()[0][0]["hold_ms"] == 3000
    arms = {}
    d.arm(arms, "slow"); clock.t += 2.0                      # a phone that lies and fires after 2 s
    assert d.prepare(arms, "slow", "t") == (None, "too_soon")
    d.arm(arms, "slow"); clock.t += 2.6
    assert d.prepare(arms, "slow", "t")[1] is None


@pytest.mark.parametrize("entry", [
    {"id": "x", "keys": ["a"], "hold_ms": 1000},                       # hold without confirm
    {"id": "x", "keys": ["a"], "confirm": True, "hold_ms": 500},       # below the floor
    {"id": "x", "keys": ["a"], "confirm": True, "hold_ms": 20000},
    {"id": "x", "keys": ["a"], "confirm": True, "hold_ms": 1500.5},
    {"id": "x", "keys": ["a"], "confirm": True, "hold_ms": True},      # bool is an int in Python
    {"id": "x", "keys": ["a"], "confirm": True, "hold_ms": "1000"},
])
def test_bad_hold_ms_rejects_the_file(tmp_path, entry):
    with pytest.raises(macros.MacroConfigError):
        macros.load(write(tmp_path / "m.json", {"macros": [entry]}))


def test_power_actions_keep_their_3_second_rule():
    from linkONE import system_actions as sa
    assert sa.min_hold_for(3000) == sa.MIN_HOLD == 2.5 and sa.min_hold_for(1000) == 0.5


def test_plain_macro_runs_without_hold_but_has_a_cooldown(tmp_path):
    d, clock, _ = deck_with(tmp_path, {"macros": [{"id": "p", "keys": ["ctrl+v"]}]})
    assert d.prepare({}, "p", "t")[1] is None
    assert d.prepare({}, "p", "t") == (None, "cooldown")
    clock.t += macros.COOLDOWN + 0.01
    assert d.prepare({}, "p", "t")[1] is None


@pytest.mark.parametrize("bad", [None, 5, "", "../etc", "UPPER", "x" * 40, ["a"]])
def test_malformed_ids_are_protocol_errors(tmp_path, bad):
    d, *_ = deck_with(tmp_path, macros.EXAMPLE)
    with pytest.raises(macros.ProtocolError):
        d.prepare({}, bad, "t")


# --- over a real WebSocket -----------------------------------------------------------------
def run_ws(tmp_path, data, scenario):
    async def main():
        auth = AuthManager(tmp_path / "state")
        pin = auth.open_pairing_window()
        engine = FakeEngine()
        deck, clock, launcher = deck_with(tmp_path, data)
        server = Server(auth, engine, macros=deck)
        async with serve(server.handler, "127.0.0.1", 0, compression=None) as s:
            async with connect(f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}") as ws:
                await ws.send(json.dumps({"t": "pair", "pin": pin, "name": "t"}))
                await ws.recv(); await ws.recv()
                return await scenario(ws, engine, clock, launcher)
    return asyncio.run(main())


async def ask(ws, msg):
    await ws.send(json.dumps(msg))
    return json.loads(await ws.recv())


DECK = {"macros": [
    {"id": "term", "label": "Terminal", "keys": ["ctrl+alt+t"]},
    {"id": "hi", "text": "hi"},
    {"id": "app", "launch": ["true"]},
    {"id": "close", "keys": ["alt+f4"], "confirm": True},
]}


def test_ws_list_and_run_keys_text_launch(tmp_path):
    async def scenario(ws, engine, clock, launcher):
        r = await ask(ws, {"t": "macros"})
        assert [i["id"] for i in r["items"]] == ["term", "hi", "app", "close"] and "error" not in r
        assert (await ask(ws, {"t": "macro", "id": "term"}))["ok"] is True
        t = keymap.CHARS["t"][0]
        assert engine.keys()[:6] == [(CTRL, "down"), (ALT, "down"), (t, "down"), (t, "up"), (ALT, "up"), (CTRL, "up")]
        n = len(engine.keys())
        assert (await ask(ws, {"t": "macro", "id": "hi"}))["ok"] is True
        assert [c for c, s in engine.keys()[n:] if s == "down"] == [keymap.CHARS["h"][0], keymap.CHARS["i"][0]]
        assert (await ask(ws, {"t": "macro", "id": "app"}))["ok"] is True
        assert launcher.calls and launcher.calls[0][0].endswith("/true")
        assert (await ask(ws, {"t": "macro", "id": "nope"}))["error"] == "unknown_macro"
    run_ws(tmp_path, DECK, scenario)


def test_ws_confirm_macro_hold_and_cancel(tmp_path):
    async def scenario(ws, engine, clock, launcher):
        assert (await ask(ws, {"t": "macro", "id": "close"}))["error"] == "not_armed"
        await ws.send(json.dumps({"t": "macro_arm", "id": "close"}))
        await ws.send(json.dumps({"t": "macro_cancel"}))
        await ask(ws, {"t": "ping", "n": 1})
        clock.t += 3
        assert (await ask(ws, {"t": "macro", "id": "close"}))["error"] == "not_armed"
        await ws.send(json.dumps({"t": "macro_arm", "id": "close"}))
        await ask(ws, {"t": "ping", "n": 2})
        clock.t += 3
        assert (await ask(ws, {"t": "macro", "id": "close"}))["ok"] is True
        assert (keymap.NAMED["f4"], "down") in engine.keys()
    run_ws(tmp_path, DECK, scenario)


def test_ws_macro_arm_does_not_arm_a_system_action(tmp_path):
    """Even a macro literally named 'suspend' must not satisfy the system suspend hold."""
    async def scenario(ws, engine, clock, launcher):
        await ws.send(json.dumps({"t": "macro_arm", "id": "suspend"}))
        await ask(ws, {"t": "ping", "n": 1})
        clock.t += 3
        r = await ask(ws, {"t": "system", "action": "suspend"})
        assert r["error"] == "not_armed"
    run_ws(tmp_path, {"macros": [{"id": "suspend", "keys": ["a"], "confirm": True}]}, scenario)


def test_ws_bad_config_reports_only_a_code(tmp_path):
    async def scenario(ws, *_):
        r = await ask(ws, {"t": "macros"})
        assert r == {"t": "macros", "items": [], "error": "bad_config"}
    run_ws(tmp_path, {"macros": [{"id": "x", "launch": ["/no/such/secret-path"]}]}, scenario)


@pytest.mark.parametrize("msg", [{"t": "macro", "id": 5}, {"t": "macro"}, {"t": "macro_arm", "id": "../x"}])
def test_ws_malformed_macro_messages_close(tmp_path, msg):
    async def scenario(ws, *_):
        await ws.send(json.dumps(msg))
        with pytest.raises(ConnectionClosed) as exc:
            while True:
                await ws.recv()
        assert exc.value.rcvd.code == 4002
    run_ws(tmp_path, DECK, scenario)


# --- CLI -------------------------------------------------------------------------------------
def test_cli_init_list_check(tmp_path):
    f = tmp_path / "m.json"
    out = []
    args = lambda a: SimpleNamespace(action=a, file=f)
    assert cli.cmd_macro(args("list"), out.append) == 1
    assert cli.cmd_macro(args("init"), out.append) == 0
    assert oct(f.stat().st_mode & 0o777) == "0o600"
    assert cli.cmd_macro(args("init"), out.append) == 1            # never overwrites
    assert cli.cmd_macro(args("check"), out.append) == 0
    out.clear()
    assert cli.cmd_macro(args("list"), out.append) == 0
    assert any("terminal" in line for line in out)
    os.chmod(f, 0o666)
    out.clear()
    assert cli.cmd_macro(args("check"), out.append) == 1 and "INVALID" in out[0]
