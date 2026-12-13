"""Local certificate authority and server certificate, built with the `openssl` CLI.

Why this exists: the phone page and the WebSocket carry the pairing token, so they must be
encrypted (HTTPS/WSS). TLS is only worth anything if the phone trusts whoever signed the
server's certificate, so linkONE makes its own tiny CA:

    ca.key / ca.crt        the CA. ca.crt is the ONLY file that goes to the phone.
    server.key / server.crt  signed by the CA, lists the names the phone types
                             (linkone.local and the PC's LAN IPs). Re-issued automatically
                             when the PC's IP changes or the certificate nears expiry.

The CA carries a *name constraint*: it may only vouch for linkone.local, localhost and
private-range IPs. If ca.crt is installed on a phone and the CA key ever leaks, it still
cannot mint a valid certificate for google.com or a bank.

The CA key stays on the PC (dir 0700, files 0600) because the server needs it to re-issue
the leaf. It never leaves; only ca.crt is copied out.
"""
from __future__ import annotations

import ipaddress
import os
import re
import shutil
import ssl
import subprocess
import tempfile
from pathlib import Path

MDNS_NAME = "linkone.local"
LEAF_DAYS = 365          # browsers cap leaf lifetime at ~398 days
CA_DAYS = 3650
RENEW_WITHIN_DAYS = 30
# The CA may only sign names inside these. Private (RFC 1918) + loopback.
PRIVATE_NETS = ["10.0.0.0/255.0.0.0", "172.16.0.0/255.240.0.0", "192.168.0.0/255.255.0.0",
                "127.0.0.0/255.0.0.0"]


class TlsError(RuntimeError):
    pass


def _openssl(*args: str, input_: bytes | None = None) -> str:
    exe = shutil.which("openssl")
    if not exe:
        raise TlsError("the `openssl` command is not installed (sudo apt install openssl)")
    try:
        r = subprocess.run([exe, *args], input=input_, capture_output=True, check=True)
    except subprocess.CalledProcessError as exc:
        raise TlsError(f"openssl {args[0]} failed: {exc.stderr.decode(errors='replace').strip()}") from None
    return r.stdout.decode()


def is_lan_ip(ip: str) -> bool:
    """IPs the CA's name constraint permits (so a leaf containing them will verify)."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.version == 4 and (a.is_private or a.is_loopback) and not (a.is_link_local or a.is_unspecified)


def wanted_names(ips: list[str]) -> set[str]:
    """Subject alternative names the leaf must carry, as 'DNS:x' / 'IP:y' strings."""
    names = {f"DNS:{MDNS_NAME}", "DNS:localhost", "IP:127.0.0.1"}
    names |= {f"IP:{ip}" for ip in ips if is_lan_ip(ip)}
    return names


class Pki:
    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.ca_key = self.dir / "ca.key"
        self.ca_crt = self.dir / "ca.crt"
        self.key = self.dir / "server.key"
        self.crt = self.dir / "server.crt"

    # -- CA ---------------------------------------------------------------------------
    def ensure_ca(self) -> bool:
        """Create the CA if missing. Returns True when it was just created."""
        if self.ca_key.is_file() and self.ca_crt.is_file():
            return False
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        old = os.umask(0o077)  # keys are created 0600 from the first byte
        try:
            _openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256",
                     "-out", str(self.ca_key))
            nc = ",".join(f"permitted;IP:{n}" for n in PRIVATE_NETS)
            nc += f",permitted;DNS:{MDNS_NAME},permitted;DNS:localhost"
            _openssl("req", "-x509", "-new", "-key", str(self.ca_key), "-sha256",
                     "-days", str(CA_DAYS), "-subj", "/O=linkONE/CN=linkONE local CA",
                     "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                     "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                     "-addext", f"nameConstraints=critical,{nc}",
                     "-out", str(self.ca_crt))
        finally:
            os.umask(old)
        os.chmod(self.ca_key, 0o600)
        return True

    # -- leaf -------------------------------------------------------------------------
    def current_names(self) -> set[str]:
        out = _openssl("x509", "-in", str(self.crt), "-noout", "-ext", "subjectAltName")
        names = set()
        for part in out.splitlines()[1:]:
            for item in part.split(","):
                item = item.strip().replace("IP Address:", "IP:")
                if item.startswith(("DNS:", "IP:")):
                    names.add(item)
        return names

    def leaf_ok(self, ips: list[str]) -> bool:
        """Is the existing leaf usable as-is: present, signed by this CA, not expiring, right names."""
        if not (self.key.is_file() and self.crt.is_file()):
            return False
        try:
            _openssl("verify", "-CAfile", str(self.ca_crt), str(self.crt))
            _openssl("x509", "-in", str(self.crt), "-noout", "-checkend", str(RENEW_WITHIN_DAYS * 86400))
            return self.current_names() == wanted_names(ips)
        except TlsError:
            return False

    def ensure_leaf(self, ips: list[str]) -> bool:
        """(Re)issue the server certificate if needed. Returns True when it was re-issued."""
        self.ensure_ca()
        if self.leaf_ok(ips):
            return False
        names = sorted(wanted_names(ips))
        old = os.umask(0o077)
        try:
            with tempfile.TemporaryDirectory(dir=self.dir) as tmp:
                csr = os.path.join(tmp, "s.csr")
                ext = os.path.join(tmp, "s.ext")
                new_key = os.path.join(tmp, "s.key")
                new_crt = os.path.join(tmp, "s.crt")
                _openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", new_key)
                _openssl("req", "-new", "-key", new_key, "-subj", "/O=linkONE/CN=linkONE server", "-out", csr)
                Path(ext).write_text(
                    "basicConstraints=critical,CA:FALSE\n"
                    "keyUsage=critical,digitalSignature\n"
                    "extendedKeyUsage=serverAuth\n"
                    f"subjectAltName={','.join(names)}\n")
                _openssl("x509", "-req", "-in", csr, "-CA", str(self.ca_crt), "-CAkey", str(self.ca_key),
                         "-CAcreateserial", "-CAserial", os.path.join(tmp, "serial"),
                         "-sha256", "-days", str(LEAF_DAYS), "-extfile", ext, "-out", new_crt)
                os.chmod(new_key, 0o600)
                os.replace(new_key, self.key)   # atomic: a crash never leaves a key/cert mismatch window
                os.replace(new_crt, self.crt)
        finally:
            os.umask(old)
        return True

    # -- use --------------------------------------------------------------------------
    def fingerprint(self) -> str:
        """SHA-256 of ca.crt, the value you compare on the phone before trusting it."""
        out = _openssl("x509", "-in", str(self.ca_crt), "-noout", "-fingerprint", "-sha256")
        m = re.search(r"=([0-9A-Fa-f:]+)", out)
        if not m:
            raise TlsError("could not read the CA fingerprint")
        return m.group(1).upper()

    def server_context(self) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(self.crt, self.key)
        return ctx
