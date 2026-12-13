"""The real C++ engine in --dry-run, driven over its socket; and the C++/Python wire contract."""
import os
import re
import socket
import struct
import subprocess
import time
from pathlib import Path

import pytest

from linkONE import protocol as p

ENGINE = Path(__file__).resolve().parents[2] / "engine"
BIN = ENGINE / "engined"


def test_protocol_h_and_protocol_py_agree_on_types_and_sizes():
    h = (ENGINE / "protocol.h").read_text()
    types = {m[0]: int(m[1], 16) for m in re.findall(r"k(\w+) = (0x[0-9a-fA-F]+),", h)}
    assert types == {"Move": p.MOVE, "Button": p.BUTTON, "Scroll": p.SCROLL, "Key": p.KEY,
                     "ReleaseAll": p.RELEASE_ALL, "Abs": p.ABS}
    sizes = dict(re.findall(r"sizeof\((\w+)\) == (\d+)", h))
    assert int(sizes["Move"]) == p._MOVE.size and int(sizes["Abs"]) == p._ABS.size
    assert int(sizes["ButtonMsg"]) == p._BUTTON.size and int(sizes["Key"]) == p._KEY.size
    assert int(sizes["Scroll"]) == p._SCROLL.size and int(sizes["ReleaseAll"]) == 1
    assert "kAbsMax = 65535" in h


@pytest.fixture
def engine(tmp_path):
    if not BIN.exists():
        pytest.skip("engine not built (make -C engine)")
    sock = tmp_path / "e.sock"
    log = tmp_path / "out.log"
    proc = subprocess.Popen([str(BIN), "--dry-run", "--socket", str(sock)], stdout=open(log, "w"),
                            stderr=subprocess.DEVNULL)
    for _ in range(100):
        if sock.exists():
            break
        time.sleep(0.02)

    def connect():
        s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        s.connect(str(sock))
        return s

    def lines(wait=0.15):
        time.sleep(wait)
        return [ln for ln in log.read_text().splitlines() if ln.startswith("EV ")]

    yield connect, lines
    proc.terminate()
    proc.wait(5)


def test_abs_goes_to_the_absolute_device(engine):
    connect, lines = engine
    s = connect()
    s.send(struct.pack("<BHH", p.ABS, 0, 65535))
    s.send(struct.pack("<BHH", p.ABS, 32768, 16384))
    out = lines()
    assert out[:3] == ["EV type=3 code=0 value=0 dev=abs", "EV type=3 code=1 value=65535 dev=abs",
                       "EV type=0 code=0 value=0 dev=abs"]
    assert "EV type=3 code=0 value=32768 dev=abs" in out and "EV type=3 code=1 value=16384 dev=abs" in out
    s.close()


def test_relative_move_still_goes_to_the_main_device(engine):
    connect, lines = engine
    s = connect()
    s.send(struct.pack("<Bhh", p.MOVE, 5, -3))
    assert lines()[:2] == ["EV type=2 code=0 value=5", "EV type=2 code=1 value=-3"]
    s.close()


@pytest.mark.parametrize("bad", [bytes([p.ABS]), bytes([p.ABS, 1, 2, 3]), bytes([p.ABS, 1, 2, 3, 4, 5]), bytes([7])])
def test_malformed_messages_drop_the_client_and_release_held_keys(engine, bad):
    connect, lines = engine
    s = connect()
    s.send(struct.pack("<BHB", p.KEY, 30, 1))            # hold 'a'
    s.send(bad)
    out = lines()
    assert "EV type=1 code=30 value=1" in out and "EV type=1 code=30 value=0" in out   # released
    assert not any("dev=abs" in x for x in out)
    s.close()


def test_server_validator_accepts_abs_and_rejects_bad_lengths():
    cmd = p.parse_input_frame(struct.pack("<BHH", p.ABS, 65535, 0))
    assert cmd.wire == struct.pack("<BHH", p.ABS, 65535, 0) and cmd.droppable and cmd.hold is None
    for bad in (bytes([p.ABS]), bytes([p.ABS, 0, 0, 0]), bytes([p.ABS]) + bytes(5)):
        with pytest.raises(p.ProtocolError):
            p.parse_input_frame(bad)
