"""The local CA and server certificate: contents, permissions, renewal and a real handshake."""
import os
import socket
import ssl
import stat
import subprocess
import threading

import pytest

from linkONE import tls

IP = "192.168.1.20"


@pytest.fixture
def pki(tmp_path):
    p = tls.Pki(tmp_path / "tls")
    p.ensure_leaf([IP])
    return p


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_files_and_permissions(pki):
    assert mode(pki.dir) == 0o700
    assert mode(pki.ca_key) == 0o600 and mode(pki.key) == 0o600
    assert not list(pki.dir.glob("*.csr")) and not [p for p in pki.dir.iterdir() if p.is_dir()]


def test_leaf_names_and_reuse(pki):
    assert pki.current_names() == {"DNS:linkone.local", "DNS:localhost", "IP:127.0.0.1", f"IP:{IP}"}
    before = pki.crt.read_bytes()
    assert pki.ensure_leaf([IP]) is False          # unchanged names: nothing re-issued
    assert pki.crt.read_bytes() == before


def test_reissue_when_ip_changes_and_ca_stays(pki):
    ca = pki.ca_crt.read_bytes()
    assert pki.ensure_leaf(["192.168.1.99"]) is True
    assert "IP:192.168.1.99" in pki.current_names() and f"IP:{IP}" not in pki.current_names()
    assert pki.ca_crt.read_bytes() == ca            # phone keeps trusting the same CA


def test_public_ips_are_never_put_in_the_leaf(pki):
    pki.ensure_leaf([IP, "8.8.8.8", "169.254.1.1"])
    assert not any(n in pki.current_names() for n in ("IP:8.8.8.8", "IP:169.254.1.1"))


def test_corrupt_or_foreign_leaf_is_replaced(pki, tmp_path):
    other = tls.Pki(tmp_path / "other")
    other.ensure_leaf([IP])                          # same names, different CA
    pki.crt.write_bytes(other.crt.read_bytes())
    assert pki.leaf_ok([IP]) is False                # not signed by OUR CA
    assert pki.ensure_leaf([IP]) is True and pki.leaf_ok([IP])


def test_expiring_leaf_is_renewed(pki, monkeypatch):
    monkeypatch.setattr(tls, "RENEW_WITHIN_DAYS", 400)   # > LEAF_DAYS: "expires too soon"
    assert pki.leaf_ok([IP]) is False


def test_ca_is_name_constrained(pki, tmp_path):
    """A leaf for a public name signed by our CA must NOT verify (limits damage if ca.key leaks)."""
    ext = tmp_path / "e"
    ext.write_text("basicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:google.com\n")
    tls._openssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                 "-keyout", str(tmp_path / "k"), "-subj", "/CN=google.com", "-out", str(tmp_path / "c.csr"))
    tls._openssl("x509", "-req", "-in", str(tmp_path / "c.csr"), "-CA", str(pki.ca_crt), "-CAkey", str(pki.ca_key),
                 "-CAcreateserial", "-CAserial", str(tmp_path / "s"), "-extfile", str(ext), "-out", str(tmp_path / "g.crt"))
    with pytest.raises(tls.TlsError):
        tls._openssl("verify", "-CAfile", str(pki.ca_crt), str(tmp_path / "g.crt"))


def test_fingerprint_format(pki):
    fp = pki.fingerprint()
    assert len(fp.split(":")) == 32 and fp == fp.upper()


def _handshake(pki, connect_to, server_hostname):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    ctx = pki.server_context()

    def serve():
        try:
            c, _ = srv.accept()
            with ctx.wrap_socket(c, server_side=True) as s:
                s.sendall(b"hi")
        except (ssl.SSLError, OSError):
            pass

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    client = ssl.create_default_context(cafile=str(pki.ca_crt))
    try:
        with socket.create_connection((connect_to, port), timeout=3) as raw:
            with client.wrap_socket(raw, server_hostname=server_hostname) as s:
                return s.recv(2), s.version()
    finally:
        t.join(3)
        srv.close()


def test_real_handshake_by_ip_and_by_mdns_name(pki):
    for name in ("127.0.0.1", "linkone.local", "localhost"):
        data, version = _handshake(pki, "127.0.0.1", name)
        assert data == b"hi" and version in ("TLSv1.2", "TLSv1.3")


def test_handshake_rejects_wrong_name_and_untrusted_ca(pki, tmp_path):
    with pytest.raises(ssl.SSLCertVerificationError):
        _handshake(pki, "127.0.0.1", "evil.example")
    stranger = tls.Pki(tmp_path / "stranger")
    stranger.ensure_leaf([IP])
    pki.ca_crt, real = stranger.ca_crt, pki.ca_crt     # client trusts a different CA
    with pytest.raises(ssl.SSLCertVerificationError):
        _handshake(pki, "127.0.0.1", "127.0.0.1")


def test_tls_below_1_2_refused(pki):
    assert pki.server_context().minimum_version == ssl.TLSVersion.TLSv1_2
