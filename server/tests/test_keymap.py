import re
from pathlib import Path

import pytest

from linkONE import keymap as k
from linkONE.protocol import ProtocolError

HEADER = Path("/usr/include/linux/input-event-codes.h")


def kernel_codes():
    pairs = re.findall(r"#define\s+(KEY_\w+)\s+(\d+)\s*$", HEADER.read_text(), re.M)
    return {name: int(num) for name, num in pairs}


needs_header = pytest.mark.skipif(not HEADER.exists(), reason="kernel input header not installed")

PUNCT_NAMES = {
    "-": "KEY_MINUS", "=": "KEY_EQUAL", "[": "KEY_LEFTBRACE", "]": "KEY_RIGHTBRACE",
    ";": "KEY_SEMICOLON", "'": "KEY_APOSTROPHE", "`": "KEY_GRAVE", "\\": "KEY_BACKSLASH",
    ",": "KEY_COMMA", ".": "KEY_DOT", "/": "KEY_SLASH",
}


def kernel_name_for(ch):
    if ch.isalpha():
        return "KEY_" + ch.upper()
    if ch.isdigit():
        return "KEY_" + ch
    return PUNCT_NAMES[ch]


# --- every number is checked against the real kernel header ---------------------------

@needs_header
def test_unshifted_characters_match_kernel_header():
    codes = kernel_codes()
    for ch, code in k._UNSHIFTED.items():
        assert codes[kernel_name_for(ch)] == code, ch


@needs_header
def test_shifted_characters_share_the_key_with_their_base_character():
    base_of = dict(zip('!@#$%^&*()_+{}:"~|<>?', "1234567890-=[];'`\\,./"))
    base_of.update({c.upper(): c for c in "abcdefghijklmnopqrstuvwxyz"})
    codes = kernel_codes()
    for ch, code in k._SHIFTED.items():
        assert codes[kernel_name_for(base_of[ch])] == code, ch


@needs_header
def test_media_keys_match_kernel_header():
    codes = kernel_codes()
    expected = {"mute": "KEY_MUTE", "volumedown": "KEY_VOLUMEDOWN", "volumeup": "KEY_VOLUMEUP",
                "next": "KEY_NEXTSONG", "playpause": "KEY_PLAYPAUSE", "previous": "KEY_PREVIOUSSONG"}
    assert set(expected) == set(k.MEDIA)
    for name, kernel in expected.items():
        assert codes[kernel] == k.MEDIA[name], name
        assert k.resolve_key(name) == [k.MEDIA[name]]
        assert k.resolve_key(name.upper()) == [k.MEDIA[name]]   # case-insensitive like the others


@pytest.mark.parametrize("mods", [["ctrl"], ["shift", "alt"]])
def test_media_keys_reject_modifiers(mods):
    with pytest.raises(ProtocolError):
        k.resolve_key("playpause", mods)


def test_media_codes_fit_the_engine_range():
    assert all(1 <= c <= 255 for c in k.MEDIA.values())      # engine enables keycodes 1..255
    assert not set(k.MEDIA.values()) & set(k.NAMED.values())


@needs_header
def test_named_keys_and_modifiers_match_kernel_header():
    codes = kernel_codes()
    expected = {
        "esc": "KEY_ESC", "backspace": "KEY_BACKSPACE", "tab": "KEY_TAB", "enter": "KEY_ENTER",
        "space": "KEY_SPACE", "capslock": "KEY_CAPSLOCK", "home": "KEY_HOME", "up": "KEY_UP",
        "pageup": "KEY_PAGEUP", "left": "KEY_LEFT", "right": "KEY_RIGHT", "end": "KEY_END",
        "down": "KEY_DOWN", "pagedown": "KEY_PAGEDOWN", "insert": "KEY_INSERT", "delete": "KEY_DELETE",
        **{f"f{i}": f"KEY_F{i}" for i in range(1, 13)},
    }
    assert set(expected) == set(k.NAMED)
    for name, kernel in expected.items():
        assert codes[kernel] == k.NAMED[name], name
    assert codes["KEY_LEFTCTRL"] == k.MODS["ctrl"]
    assert codes["KEY_LEFTALT"] == k.MODS["alt"]
    assert codes["KEY_LEFTSHIFT"] == k.MODS["shift"]
    assert codes["KEY_LEFTMETA"] == k.MODS["super"]
    assert (k.KEY_U, k.KEY_SPACE, k.KEY_ENTER, k.KEY_TAB) == (
        codes["KEY_U"], codes["KEY_SPACE"], codes["KEY_ENTER"], codes["KEY_TAB"])


def test_every_us_ascii_printable_is_typeable():
    for cp in range(32, 127):
        assert chr(cp) in k.CHARS, repr(chr(cp))


def test_all_codes_fit_what_the_engine_declares():
    every = [c for c, _ in k.CHARS.values()] + list(k.NAMED.values()) + list(k.MODS.values())
    assert all(1 <= c <= 255 for c in every)


# --- resolve_key -----------------------------------------------------------------------

def test_plain_key_and_named_key():
    assert k.resolve_key("c") == [46]
    assert k.resolve_key("enter") == [28]
    assert k.resolve_key("Enter") == [28]  # names are case-insensitive


def test_modifiers_come_first_in_a_fixed_order():
    assert k.resolve_key("c", ["shift", "ctrl"]) == [29, 42, 46]
    assert k.resolve_key("delete", ["alt", "ctrl"]) == [29, 56, 111]
    assert k.resolve_key("e", ["super"]) == [125, 18]


def test_shifted_character_adds_shift_automatically():
    assert k.resolve_key("A") == [42, 30]
    assert k.resolve_key("!") == [42, 2]
    assert k.resolve_key("A", ["shift"]) == [42, 30]  # no duplicate shift
    assert k.resolve_key("A", ["ctrl"]) == [29, 42, 30]


@pytest.mark.parametrize("name,mods", [
    (None, None), ("", None), (5, None), ("nonsense", None), ("é", None),
    ("c", "ctrl"), ("c", ["ctrl", "ctrl"]), ("c", ["hyper"]), ("c", [1]),
    ("c", ["ctrl", "alt", "shift", "super", "ctrl"]),
])
def test_invalid_keys_raise(name, mods):
    with pytest.raises(ProtocolError):
        k.resolve_key(name, mods)


# --- text ------------------------------------------------------------------------------

def codes_of(text, **kw):
    return [chord for chord, _ in k.text_chords(text, **kw)]


def test_ascii_text():
    assert codes_of("Hi!") == [[42, 35], [23], [42, 2]]


def test_newline_tab_space():
    assert codes_of("a b\n\t") == [[30], [57], [48], [28], [15]]


def test_crlf_is_one_enter():
    assert codes_of("a\r\nb") == [[30], [28], [48]]


def test_control_characters_are_skipped():
    assert codes_of("a\x00\x07\x1b\x7fb") == [[30], [48]]


def test_unicode_uses_ctrl_shift_u_hex_space():
    # U+00E9 (e with acute) -> Ctrl+Shift+U, e, 9, Space
    assert codes_of("é") == [[29, 42, 22], [18], [10], [57]]


def test_unicode_beyond_bmp():
    # U+1F600 -> hex 1f600
    chords = codes_of("\U0001F600")
    assert chords[0] == [29, 42, 22] and chords[-1] == [57]
    assert len(chords) == 1 + len("1f600") + 1


def test_unicode_can_be_disabled():
    assert codes_of("aéb", unicode_ok=False) == [[30], [48]]


def test_lone_surrogates_are_skipped():
    assert codes_of("a\ud800b") == [[30], [48]]


def test_text_limit():
    k.validate_text("x" * k.MAX_TEXT_CHARS)
    with pytest.raises(ProtocolError):
        k.validate_text("x" * (k.MAX_TEXT_CHARS + 1))
    with pytest.raises(ProtocolError):
        k.validate_text(123)
