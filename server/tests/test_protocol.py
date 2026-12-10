import struct

import pytest

from linkONE import protocol as p


def test_move_is_five_bytes_and_roundtrips():
    cmd = p.parse_input_frame(struct.pack("<Bhh", p.MOVE, 12, -7))
    assert cmd.wire == struct.pack("<Bhh", p.MOVE, 12, -7)
    assert len(cmd.wire) == 5
    assert cmd.droppable and cmd.hold is None


def test_move_is_clamped_not_rejected():
    cmd = p.parse_input_frame(struct.pack("<Bhh", p.MOVE, 30000, -30000))
    assert struct.unpack("<Bhh", cmd.wire) == (p.MOVE, p.MAX_DELTA, -p.MAX_DELTA)


def test_scroll_is_clamped():
    cmd = p.parse_input_frame(struct.pack("<Bhh", p.SCROLL, 500, -500))
    assert struct.unpack("<Bhh", cmd.wire) == (p.SCROLL, p.MAX_SCROLL, -p.MAX_SCROLL)


def test_button_down_tracks_hold():
    cmd = p.parse_input_frame(struct.pack("<BBB", p.BUTTON, 0, 1))
    assert cmd.hold == ("b", 0) and cmd.down and not cmd.droppable


def test_key_up_clears_hold():
    cmd = p.parse_input_frame(struct.pack("<BHB", p.KEY, 30, 0))
    assert cmd.hold == ("k", 30) and not cmd.down


@pytest.mark.parametrize(
    "frame",
    [
        b"",
        b"\x01\x02\x03",                      # MOVE too short
        struct.pack("<Bhhb", p.MOVE, 1, 1, 0),  # MOVE too long
        struct.pack("<BBB", p.BUTTON, 3, 1),  # no such button
        struct.pack("<BBB", p.BUTTON, 0, 2),  # down must be 0/1
        struct.pack("<BHB", p.KEY, 0, 1),     # keycode 0 is invalid
        struct.pack("<BHB", p.KEY, 256, 1),   # outside the declared range
        b"\x63",                              # unknown type
        b"\x05\x00",                          # RELEASE_ALL must be 1 byte
    ],
)
def test_malformed_frames_raise(frame):
    with pytest.raises(p.ProtocolError):
        p.parse_input_frame(frame)


def test_release_messages():
    assert p.release_message(("b", 1)) == struct.pack("<BBB", p.BUTTON, 1, 0)
    assert p.release_message(("k", 42)) == struct.pack("<BHB", p.KEY, 42, 0)
