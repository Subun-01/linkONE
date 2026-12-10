import json
import stat

import pytest

from linkONE import auth as a


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def mgr(tmp_path, clock):
    return a.AuthManager(tmp_path / "state", clock)


def test_pair_then_token_works(mgr):
    pin = mgr.open_pairing_window()
    token = mgr.pair(pin, "Pixel 7", "10.0.0.5")
    assert mgr.verify_token(token, "10.0.0.5")["name"] == "Pixel 7"


def test_pin_is_single_use(mgr):
    pin = mgr.open_pairing_window()
    mgr.pair(pin, "a", "ip")
    with pytest.raises(a.PairingError) as exc:
        mgr.pair(pin, "b", "ip")
    assert exc.value.code == "no_pairing_window"


def test_pairing_without_window_fails(mgr):
    with pytest.raises(a.PairingError) as exc:
        mgr.pair("123456", "x", "ip")
    assert exc.value.code == "no_pairing_window"


def test_wrong_pin_burns_after_five_attempts(mgr):
    pin = mgr.open_pairing_window()
    wrong = "000000" if pin != "000000" else "111111"
    for _ in range(a.PIN_ATTEMPTS):
        with pytest.raises(a.PairingError) as exc:
            mgr.pair(wrong, "x", "ip")
        assert exc.value.code == "bad_pin"
    with pytest.raises(a.PairingError):
        mgr.pair(pin, "x", "ip")  # even the right PIN no longer works


def test_pin_expires(mgr, clock):
    pin = mgr.open_pairing_window()
    clock.now += a.PIN_TTL + 1
    with pytest.raises(a.PairingError) as exc:
        mgr.pair(pin, "x", "ip")
    assert exc.value.code == "no_pairing_window"


def test_only_hash_is_stored_and_file_is_private(mgr, tmp_path):
    token = mgr.pair(mgr.open_pairing_window(), "x", "ip")
    f = tmp_path / "state" / "devices.json"
    assert token not in f.read_text()
    assert json.loads(f.read_text())[0]["hash"]
    assert stat.S_IMODE(f.stat().st_mode) == 0o600


def test_tokens_survive_restart(tmp_path, clock):
    m1 = a.AuthManager(tmp_path / "s", clock)
    token = m1.pair(m1.open_pairing_window(), "x", "ip")
    m2 = a.AuthManager(tmp_path / "s", clock)
    assert m2.has_devices and m2.verify_token(token, "ip")


@pytest.mark.parametrize("bad", [None, "", "nope", 123, "x" * 500])
def test_bad_tokens_rejected(mgr, bad):
    assert mgr.verify_token(bad, "ip") is None


def test_ip_lockout_and_recovery(mgr, clock):
    for _ in range(a.IP_FAIL_LIMIT):
        assert mgr.verify_token("wrong", "1.2.3.4") is None
    assert mgr.is_locked("1.2.3.4")
    assert not mgr.is_locked("5.6.7.8")        # other IPs unaffected
    clock.now += a.IP_FAIL_WINDOW + 1
    assert not mgr.is_locked("1.2.3.4")
