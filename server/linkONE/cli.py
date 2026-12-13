"""The `linkone` command: pair, devices, revoke, status, qr, doctor."""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Callable

from . import control, macros, net, paths, tls

SUBCOMMANDS = {"pair", "devices", "revoke", "status", "qr", "doctor", "cert", "macro"}
NOT_RUNNING = "linkONE server is not running.  Start it with:  systemctl --user start linkone-server"


_INVERT = str.maketrans({"█": " ", " ": "█", "▀": "▄", "▄": "▀"})


def render_qr(text: str, light_terminal: bool = False) -> str:
    """A QR code as text for the terminal (uses half-block characters to stay compact).

    The default suits dark terminals (light "paper", dark modules). On a light terminal the
    colours swap and some scanners fail, so --light inverts the picture.
    """
    import segno

    buf = io.StringIO()
    qr = segno.make(text, error="m")
    try:
        qr.terminal(out=buf, compact=True, border=2)
    except Exception:
        buf = io.StringIO()
        qr.terminal(out=buf, border=2)
    art = buf.getvalue()
    return art.translate(_INVERT) if light_terminal else art


def _call(cmd: dict, sock: str | None = None) -> dict | None:
    try:
        return control.request(sock or paths.control_socket(), cmd)
    except ConnectionError:
        print(NOT_RUNNING, file=sys.stderr)
        return None


def _fmt_time(ts: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def cmd_pair(args, out=print) -> int:
    r = _call({"cmd": "pair"}, args.sock)
    if r is None:
        return 1
    url = r["urls"][0] if r["urls"] else f"https://<this-pc-ip>:{r['port']}/"
    out("")
    out(f"  Scan with your phone camera (same Wi-Fi), or open:  {url}")
    if r["urls"]:
        out(render_qr(url, args.light))
    out(f"  PIN:  {r['pin']}     (valid {r['ttl'] // 60} minutes, single use)")
    for other in r["urls"][1:]:
        out(f"  (other address: {other})")
    out("")
    return 0


def cmd_devices(args, out=print) -> int:
    r = _call({"cmd": "devices"}, args.sock)
    if r is None:
        return 1
    if not r["devices"]:
        out("No paired phones.  Run:  linkone pair")
        return 0
    out(f"{'ID':<10}{'NAME':<24}{'PAIRED':<18}ONLINE")
    for d in r["devices"]:
        out(f"{d['id']:<10}{d['name']:<24}{_fmt_time(d['created']):<18}{'yes' if d['connected'] else 'no'}")
    return 0


def cmd_revoke(args, out=print) -> int:
    r = _call({"cmd": "revoke", "id": args.id}, args.sock)
    if r is None:
        return 1
    if not r["ok"]:
        out(f"Could not revoke: {r['error']}.  See ids with:  linkone devices")
        return 1
    out(f"Revoked {r['revoked']['name']!r} ({r['revoked']['id']}); disconnected {r['disconnected']} live session(s).")
    return 0


def cmd_status(args, out=print) -> int:
    r = _call({"cmd": "status"}, args.sock)
    if r is None:
        return 1
    out(f"linkONE {r['version']} running (pid {r['pid']}) on port {r['port']}")
    out(f"  engine:         {'connected' if r['engine'] else 'NOT connected (is linkone-engine running?)'}")
    out(f"  phones online:  {r['sessions']}   paired: {r['devices']}")
    out(f"  pairing window: {'open' if r['pairing_open'] else 'closed (run: linkone pair)'}")
    for u in r["urls"]:
        out(f"  url:            {u}")
    return 0 if r["engine"] else 2


def cmd_cert(args, out=print) -> int:
    """Create/refresh the CA and server certificate, and say how to trust the CA on the phone."""
    pki = tls.Pki(args.tls_dir or paths.state_dir() / "tls")
    try:
        created = pki.ensure_ca()
        reissued = pki.ensure_leaf(net.lan_ips())
        fp = pki.fingerprint()
    except tls.TlsError as exc:
        out(f"linkone: {exc}")
        return 1
    out(("Created a new local CA." if created else "Local CA already exists.")
        + (" Issued a fresh server certificate." if reissued else " Server certificate is up to date."))
    out("")
    out(f"  CA certificate (copy THIS to the phone):  {pki.ca_crt}")
    out(f"  SHA-256 fingerprint:                      {fp}")
    out("")
    out("  On the phone: copy ca.crt over (USB, adb push, or a cloud drive), then")
    out("  Settings > Security > Encryption & credentials > Install a certificate > CA certificate.")
    out("  Open the file, then check that the fingerprint shown by Android matches the one above.")
    out("  Never install it from a link on the network: anyone there could swap the file.")
    out("  Then restart the server if it is running:  systemctl --user restart linkone-server")
    return 0


def cmd_macro(args, out=print) -> int:
    """init: write an example deck (never overwrites). list / check: validate the file."""
    path = args.file or paths.state_dir() / "macros.json"
    if args.action == "init":
        if path.exists():
            out(f"{path} already exists; not touching it.")
            return 1
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(macros.EXAMPLE, fh, indent=2)
            fh.write("\n")
        out(f"Wrote an example deck to {path} (mode 0600). Edit it; the server picks up changes by itself.")
        return 0
    if not path.exists():
        out(f"No macro file yet. Create an example with:  linkone macro init")
        return 1
    try:
        deck = macros.load(path)
    except macros.MacroConfigError as exc:
        out(f"INVALID: {exc}")
        out("The phone shows no macros until this is fixed.")
        return 1
    if args.action == "check":
        out(f"OK: {len(deck)} macro(s) in {path}")
        return 0
    for m in deck:
        what = {"keys": lambda: f"keys {len(m.chords)} chord(s)", "text": lambda: f"text ({len(m.text)} chars)",
                "launch": lambda: "launch " + " ".join(m.argv)}[m.kind]()
        out(f"{m.id:<16}{m.label:<{macros.MAX_LABEL + 2}}{'hold ' if m.confirm else ''}{what}")
    return 0


def cmd_qr(args, out=print) -> int:
    r = None if args.port else _try_status(args.sock)
    port = args.port or (r["port"] if r else paths.DEFAULT_PORT)
    urls = net.urls(port)
    if not urls:
        out("Could not find this PC's LAN address. Are you connected to Wi-Fi?")
        return 1
    out(render_qr(urls[0], args.light))
    out(f"  {urls[0]}")
    return 0


def _try_status(sock: str | None) -> dict | None:
    try:
        return control.request(sock or paths.control_socket(), {"cmd": "status"})
    except ConnectionError:
        return None


def tls_checks(ips: list[str], tls_dir: Path | None = None) -> list[tuple[str, str, str]]:
    pki = tls.Pki(tls_dir or paths.state_dir() / "tls")
    if not (pki.ca_crt.is_file() and pki.crt.is_file()):
        return [("fail", "no TLS certificate yet (the phone page needs HTTPS)", "linkone cert")]
    try:
        if not pki.leaf_ok(ips):
            return [("warn", "server certificate is expiring, foreign, or does not match this PC's addresses",
                     "restart linkone-server (it re-issues automatically) or run: linkone cert")]
        return [("ok", f"TLS certificate valid for this PC; CA fingerprint {pki.fingerprint()[:23]}...", "")]
    except tls.TlsError as exc:
        return [("fail", f"TLS check failed: {exc}", "linkone cert")]


def run_doctor(sock: str | None, engine_sock: str | None, uinput: str = "/dev/uinput",
               tls_dir: Path | None = None) -> list[tuple[str, str, str]]:
    """Each check is (level, what, fix). level is ok / warn / fail."""
    checks: list[tuple[str, str, str]] = []

    if os.path.exists(uinput):
        if os.access(uinput, os.W_OK):
            checks.append(("ok", "/dev/uinput is writable by you", ""))
        else:
            checks.append(("fail", "/dev/uinput exists but you cannot write to it",
                           "run system/install-system.sh once, then log out and back in"))
    else:
        checks.append(("fail", "/dev/uinput does not exist",
                       "sudo modprobe uinput  (system/install-system.sh makes this permanent)"))

    es = engine_sock or paths.engine_socket()
    checks.append(("ok", "engine socket present", "") if os.path.exists(es)
                  else ("fail", "engine socket missing", "systemctl --user start linkone-engine"))

    st = _try_status(sock)
    if st is None:
        checks.append(("fail", "server is not running", "systemctl --user start linkone-server"))
    else:
        checks.append(("ok", f"server running (port {st['port']})", ""))
        checks.append(("ok", "server is connected to the engine", "") if st["engine"]
                      else ("fail", "server cannot reach the engine", "systemctl --user restart linkone-engine"))
        checks.append(("ok", f"{st['devices']} phone(s) paired", "") if st["devices"]
                      else ("warn", "no phone paired yet", "linkone pair"))

    ips = net.lan_ips()
    checks.append(("ok", f"LAN address: {', '.join(ips)}", "") if ips
                  else ("warn", "no LAN address found", "connect this PC to Wi-Fi"))
    checks.extend(tls_checks(ips, tls_dir))
    port = st["port"] if st else paths.DEFAULT_PORT
    checks.append(("warn", "firewall: if the phone cannot load the page, allow the port",
                   f"sudo ufw allow from <your-subnet>/24 to any port {port} proto tcp"))
    return checks


def cmd_doctor(args, out=print) -> int:
    marks = {"ok": "[ ok ]", "warn": "[warn]", "fail": "[FAIL]"}
    worst = 0
    for level, what, fix in run_doctor(args.sock, None):
        out(f"{marks[level]} {what}")
        if fix and level != "ok":
            out(f"         fix: {fix}")
        worst = max(worst, {"ok": 0, "warn": 0, "fail": 1}[level])
    return worst


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="linkone", description="Control a running linkONE server.")
    p.add_argument("--sock", help=argparse.SUPPRESS)  # test hook: control socket path
    sub = p.add_subparsers(dest="command", required=True)
    pr = sub.add_parser("pair", help="show a PIN and a QR code to pair a phone")
    pr.add_argument("--light", action="store_true", help="invert the QR code for light-background terminals")
    sub.add_parser("devices", help="list paired phones")
    r = sub.add_parser("revoke", help="unpair a phone (disconnects it immediately)")
    r.add_argument("id")
    sub.add_parser("status", help="is the server up, is the engine connected")
    q = sub.add_parser("qr", help="QR code of the phone URL (no PIN)")
    q.add_argument("--port", type=int)
    q.add_argument("--light", action="store_true", help="invert the QR code for light-background terminals")
    ce = sub.add_parser("cert", help="create the local CA / server certificate; shows how to trust it on the phone")
    ce.add_argument("--tls-dir", type=Path, default=None, help=argparse.SUPPRESS)
    mc = sub.add_parser("macro", help="macro deck: init (example file), list, check")
    mc.add_argument("action", choices=["init", "list", "check"])
    mc.add_argument("--file", type=Path, default=None, help=argparse.SUPPRESS)
    sub.add_parser("doctor", help="check the setup and say how to fix what is wrong")
    return p


COMMANDS: dict[str, Callable] = {
    "pair": cmd_pair, "devices": cmd_devices, "revoke": cmd_revoke,
    "status": cmd_status, "qr": cmd_qr, "doctor": cmd_doctor, "cert": cmd_cert, "macro": cmd_macro,
}


def main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    return COMMANDS[args.command](args)
