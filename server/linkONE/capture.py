#!/usr/bin/python3
"""linkONE screen capture: a SEPARATE, on-demand process (Unit 12).

Run with the SYSTEM python3, which has GStreamer's Python bindings (python3-gi); the server's venv
does not, on purpose: the network-facing server never loads a media framework. It imports only
the standard library and gi, never the linkONE package.

How the screen is obtained on GNOME Wayland (no screen-scraping is possible there):
  1. xdg-desktop-portal ScreenCast over D-Bus: CreateSession -> SelectSources -> Start.
     Each call answers asynchronously with a Response signal on a Request object.
     Start makes GNOME show ITS OWN permission dialog; while capturing, GNOME shows a
     screen-sharing indicator in the top bar. We never bypass either.
  2. persist_mode=2 + restore_token: after you allow it once, GNOME remembers; the token is kept
     in a 0600 file. `linkone mirror forget` deletes it and the dialog comes back.
  3. OpenPipeWireRemote gives a file descriptor to a PipeWire stream with the screen.
  4. GStreamer: pipewiresrc -> scale to WIDTH x matching height -> at most FPS -> JPEG -> appsink.
     (Measured on a text-heavy desktop: 1280/q60/20fps ~ 24-55 Mbit/s, 1024/q45/15fps ~ 13 Mbit/s.)
     appsink keeps ONE buffer and drops older ones: if the consumer is slow, frames are skipped,
     latency never builds up.

Output on stdout, a stream of records:   1 byte kind | 4 bytes length (little-endian) | payload
    kind b"S": status JSON  {"state": "waiting" | "streaming" | "error", ...}
    kind b"J": one JPEG frame
It stops on SIGTERM/SIGINT, when stdin closes (the server went away), or on a pipeline error.

    /usr/bin/python3 capture.py --source test    # moving test pattern, no portal (for tests)
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import signal
import struct
import sys
import threading

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib, Gst  # noqa: E402

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST = "org.freedesktop.portal.ScreenCast"
SOURCE_MONITOR = 1
CURSOR_HIDDEN, CURSOR_EMBEDDED = 1, 2
PERSIST_UNTIL_REVOKED = 2
PERMISSION_TIMEOUT_S = 120

_out_lock = threading.Lock()


def emit(kind: bytes, payload: bytes) -> None:
    with _out_lock:
        out = sys.stdout.buffer
        out.write(kind + struct.pack("<I", len(payload)) + payload)
        out.flush()


def status(state: str, **extra) -> None:
    emit(b"S", json.dumps({"state": state, **extra}).encode())


class PortalError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code


class Portal:
    """Minimal synchronous ScreenCast client on top of Gio's D-Bus."""

    def __init__(self) -> None:
        try:
            self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error as exc:
            raise PortalError("no_session_bus", exc.message) from None
        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self.session: str | None = None

    def prop(self, name: str):
        try:
            v = self.bus.call_sync(PORTAL, PORTAL_PATH, "org.freedesktop.DBus.Properties", "Get",
                                   GLib.Variant("(ss)", (SCREENCAST, name)), GLib.VariantType("(v)"),
                                   Gio.DBusCallFlags.NONE, 5000, None)
        except GLib.Error as exc:
            raise PortalError("no_portal", exc.message) from None
        return v.unpack()[0]

    def request(self, method: str, fmt: str, args: tuple, options: dict) -> dict:
        """Call a portal method that answers with a Response signal, and wait for it."""
        token = "linkone_" + secrets.token_hex(6)
        path = f"{PORTAL_PATH}/request/{self.sender}/{token}"
        options = {**options, "handle_token": GLib.Variant("s", token)}
        result: dict = {}
        loop = GLib.MainLoop()

        def on_response(_conn, _sender, _path, _iface, _signal, params):
            code, res = params.unpack()
            result.update(code=code, res=res)
            loop.quit()

        # Subscribe BEFORE calling, or a fast answer could arrive before we listen.
        sub = self.bus.signal_subscribe(PORTAL, "org.freedesktop.portal.Request", "Response", path,
                                        None, Gio.DBusSignalFlags.NONE, on_response)
        timer = GLib.timeout_add_seconds(PERMISSION_TIMEOUT_S, loop.quit)
        try:
            self.bus.call_sync(PORTAL, PORTAL_PATH, SCREENCAST, method,
                               GLib.Variant(fmt, (*args, options)), None, Gio.DBusCallFlags.NONE, -1, None)
            loop.run()
        except GLib.Error as exc:
            raise PortalError("portal_failed", exc.message) from None
        finally:
            GLib.source_remove(timer) if result else None
            self.bus.signal_unsubscribe(sub)
        if not result:
            raise PortalError("timeout", "no answer to the permission dialog")
        if result["code"] == 1:
            raise PortalError("denied", "you declined screen sharing on the PC")
        if result["code"] != 0:
            raise PortalError("portal_failed", f"{method} failed")
        return result["res"]

    def start(self, token_file: str | None) -> tuple[int, int, tuple[int, int] | None]:
        """Returns (pipewire fd, node id, (width, height) of the shared screen if the portal says)."""
        version = self.prop("version")
        cursor_modes = self.prop("AvailableCursorModes")
        res = self.request("CreateSession", "(a{sv})", (),
                           {"session_handle_token": GLib.Variant("s", "linkone_" + secrets.token_hex(6))})
        self.session = res["session_handle"]
        opts = {
            "types": GLib.Variant("u", SOURCE_MONITOR),
            "multiple": GLib.Variant("b", False),
            "cursor_mode": GLib.Variant("u", CURSOR_EMBEDDED if cursor_modes & CURSOR_EMBEDDED else CURSOR_HIDDEN),
        }
        if version >= 4:
            opts["persist_mode"] = GLib.Variant("u", PERSIST_UNTIL_REVOKED)
            saved = _read_token(token_file)
            if saved:
                opts["restore_token"] = GLib.Variant("s", saved)
        self.request("SelectSources", "(oa{sv})", (self.session,), opts)
        status("waiting")   # GNOME may now show its dialog (skipped if a saved token is accepted)
        res = self.request("Start", "(osa{sv})", (self.session, ""), {})
        if res.get("restore_token"):
            _write_token(token_file, res["restore_token"])
        streams = res.get("streams") or []
        if not streams:
            raise PortalError("no_stream", "the portal returned no stream")
        node = streams[0][0]
        size = streams[0][1].get("size") if isinstance(streams[0][1], dict) else None
        size = (int(size[0]), int(size[1])) if size and size[0] > 0 and size[1] > 0 else None
        reply, fds = self.bus.call_with_unix_fd_list_sync(
            PORTAL, PORTAL_PATH, SCREENCAST, "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (self.session, {})), GLib.VariantType("(h)"),
            Gio.DBusCallFlags.NONE, -1, None, None)
        return fds.get(reply.unpack()[0]), node, size

    def close(self) -> None:
        if self.session:
            try:
                self.bus.call_sync(PORTAL, self.session, "org.freedesktop.portal.Session", "Close",
                                   None, None, Gio.DBusCallFlags.NONE, 2000, None)
            except GLib.Error:
                pass
            self.session = None


def _read_token(path: str | None) -> str | None:
    try:
        return open(path).read().strip() or None if path else None
    except OSError:
        return None


def _write_token(path: str | None, token: str) -> None:
    if not path:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(token)
    os.replace(tmp, path)


def scaled_height(width: int, src: tuple[int, int] | None) -> int | None:
    """Height that keeps the screen's shape at the given width (even, as JPEG/YUV prefer)."""
    if not src:
        return None
    return max(2, round(width * src[1] / src[0] / 2) * 2)


def pipeline_description(source: str, width: int, fps: int, quality: int, fd: int = -1, node: int = 0,
                         src_size: tuple[int, int] | None = None) -> str:
    if source == "test":
        head = "videotestsrc is-live=true pattern=ball ! video/x-raw,width=1920,height=1080,framerate=30/1"
    else:
        head = f"pipewiresrc fd={fd} path={node} do-timestamp=true keepalive-time=1000 always-copy=true"
    # Say BOTH sides: with only a width, videoscale keeps the source height and the picture is
    # stretched. (Forcing pixel-aspect-ratio=1/1 instead made videoscale fail with an integer
    # overflow on the screen stream: that was the first real-PC bug.)
    height = scaled_height(width, (1920, 1080) if source == "test" else src_size)
    size = f"width={width},height={height}" if height else f"width={width}"
    return (f"{head} ! videoconvert ! videoscale ! video/x-raw,{size} "
            f"! videorate drop-only=true max-rate={fps} ! jpegenc quality={quality} "
            f"! appsink name=sink emit-signals=true sync=false max-buffers=1 drop=true")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["portal", "test"], default="portal")
    ap.add_argument("--width", type=int, default=1024)
    ap.add_argument("--fps", type=int, default=15)
    ap.add_argument("--quality", type=int, default=45)
    ap.add_argument("--token-file")
    a = ap.parse_args()
    if not (320 <= a.width <= 3840 and 1 <= a.fps <= 60 and 10 <= a.quality <= 95):
        status("error", error="bad_args")
        return 2

    Gst.init(None)
    for element in ("videoconvert", "videoscale", "videorate", "jpegenc", "appsink"):
        if Gst.ElementFactory.find(element) is None:
            status("error", error="missing_gstreamer", detail=element)
            return 1

    portal = None
    fd, node, src_size = -1, 0, None
    try:
        if a.source == "portal":
            if Gst.ElementFactory.find("pipewiresrc") is None:
                status("error", error="missing_gstreamer", detail="pipewiresrc (gstreamer1.0-pipewire)")
                return 1
            portal = Portal()
            fd, node, src_size = portal.start(a.token_file)
    except PortalError as exc:
        status("error", error=exc.code, detail=str(exc))
        if portal:
            portal.close()
        return 1

    pipe = Gst.parse_launch(pipeline_description(a.source, a.width, a.fps, a.quality, fd, node, src_size))
    sink = pipe.get_by_name("sink")
    loop = GLib.MainLoop()
    announced = []

    def on_sample(appsink):
        sample = appsink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.EOS
        if not announced:
            s = sample.get_caps().get_structure(0)
            status("streaming", width=s.get_value("width"), height=s.get_value("height"))
            announced.append(True)
        buf = sample.get_buffer()
        ok, info = buf.map(Gst.MapFlags.READ)
        if ok:
            try:
                emit(b"J", bytes(info.data))
            except (BrokenPipeError, OSError):
                GLib.idle_add(loop.quit)       # the server is gone
                return Gst.FlowReturn.EOS
            finally:
                buf.unmap(info)
        return Gst.FlowReturn.OK

    def on_bus(_bus, msg):
        if msg.type == Gst.MessageType.ERROR:
            err, _dbg = msg.parse_error()
            status("error", error="capture_failed", detail=err.message)
            loop.quit()
        elif msg.type == Gst.MessageType.EOS:
            loop.quit()
        return True

    sink.connect("new-sample", on_sample)
    bus = pipe.get_bus()
    bus.add_signal_watch()
    bus.connect("message", on_bus)
    try:                                     # PyGObject >= 3.52 moved it to GLibUnix
        from gi.repository import GLibUnix
        add_signal = GLibUnix.signal_add
    except ImportError:
        add_signal = GLib.unix_signal_add
    for sig in (signal.SIGTERM, signal.SIGINT):
        add_signal(GLib.PRIORITY_HIGH, sig, lambda *_: (loop.quit(), False)[1])
    # stdin closing means the server process went away: stop capturing immediately.
    GLib.io_add_watch(GLib.IOChannel.unix_new(sys.stdin.fileno()), GLib.PRIORITY_DEFAULT,
                      GLib.IOCondition.HUP | GLib.IOCondition.IN | GLib.IOCondition.ERR,
                      lambda ch, cond: (loop.quit(), False)[1])

    pipe.set_state(Gst.State.PLAYING)
    try:
        loop.run()
    finally:
        pipe.set_state(Gst.State.NULL)
        if portal:
            portal.close()
        if fd >= 0:
            os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
