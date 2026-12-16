"""The voice call's live caption, read off Claude's window.

While you talk the app shows your words on the call's page as they are recognized, just above the
prompt box; the session's transcript gets them only once you stop. The page hides that caption from
the accessibility bus, so it is read off the window's image: the desktop portal shares that one
window (KDE asks once which window; the choice is kept with a restore token), GStreamer takes its
frames from PipeWire, and Tesseract reads the strip above the prompt box (and the prompt box's
"Listening..." / "Claude is speaking..." line), only when that strip changed.

Light by design: it runs only during a call, keeps at most one frame, reads at most ~6 times a
second and not at all while nothing changes. Needs the Polish model for Tesseract (pol.traineddata
in ~/.local/share/tessdata or the system's tessdata).
"""
import hashlib
import json
import os
import re
import subprocess
import threading
import time

TOKEN_FILE = os.path.expanduser("~/.cache/claudbar/screencast-token")
TESSDATA = os.path.expanduser("~/.local/share/tessdata")


class Portal:
    """A ScreenCast session of the desktop portal for one window; frames over PipeWire."""

    def __init__(self):
        from gi.repository import Gio, GLib
        self.Gio, self.GLib = Gio, GLib
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self.count = 0
        self.session = None

    def _request(self, method, args, options, timeout=90):
        GLib = self.GLib
        self.count += 1
        token = "claudbar%d_%d" % (os.getpid(), self.count)
        options = dict(options)
        options["handle_token"] = GLib.Variant("s", token)
        path = "/org/freedesktop/portal/desktop/request/%s/%s" % (self.sender, token)
        loop = GLib.MainLoop()
        answer = {}

        def on_response(_bus, _sender, _path, _iface, _signal, params):
            code, results = params.unpack()
            answer["code"], answer["results"] = code, results
            loop.quit()

        sub = self.bus.signal_subscribe("org.freedesktop.portal.Desktop", "org.freedesktop.portal.Request",
                                        "Response", path, None, self.Gio.DBusSignalFlags.NO_MATCH_RULE, on_response)
        try:
            self.bus.call_sync("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                               "org.freedesktop.portal.ScreenCast", method,
                               GLib.Variant("(%sa{sv})" % args[0], args[1] + (options,)), None, 0, -1, None)
            GLib.timeout_add_seconds(timeout, loop.quit)
            loop.run()
        finally:
            self.bus.signal_unsubscribe(sub)
        if answer.get("code") != 0:
            raise RuntimeError("portal %s: %s" % (method, answer.get("code")))
        return answer["results"]

    def open(self):
        """(PipeWire fd, node id) of the shared window."""
        GLib = self.GLib
        results = self._request("CreateSession", ("", ()),
                                {"session_handle_token": GLib.Variant("s", "claudbar%d" % os.getpid())})
        self.session = results["session_handle"]
        options = {"types": GLib.Variant("u", 2), "multiple": GLib.Variant("b", False),
                   "cursor_mode": GLib.Variant("u", 1), "persist_mode": GLib.Variant("u", 2)}
        try:
            with open(TOKEN_FILE, encoding="utf-8") as f:
                options["restore_token"] = GLib.Variant("s", f.read().strip())
        except OSError:
            pass
        self._request("SelectSources", ("o", (self.session,)), options)
        results = self._request("Start", ("os", (self.session, "")), {}, timeout=120)
        if results.get("restore_token"):
            with open(TOKEN_FILE, "w", encoding="utf-8") as f:
                f.write(results["restore_token"])
        node = results["streams"][0][0]
        reply, fds = self.bus.call_with_unix_fd_list_sync(
            "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.ScreenCast", "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (self.session, {})), None, 0, -1, None, None)
        fd = fds.get(reply.unpack()[0])
        return fd, node

    def close(self):
        if self.session:
            try:
                self.bus.call_sync("org.freedesktop.portal.Desktop", self.session,
                                   "org.freedesktop.portal.Session", "Close", None, None, 0, 2000, None)
            except Exception:
                pass
            self.session = None


class Frames:
    """The newest frame of the shared window, gray, from GStreamer (older ones are dropped)."""

    def __init__(self, fd, node):
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        Gst.init(None)
        self.Gst = Gst
        self.pipeline = Gst.parse_launch(
            "pipewiresrc fd=%d path=%d always-copy=true ! videoconvert ! video/x-raw,format=GRAY8 "
            "! appsink name=sink max-buffers=1 drop=true sync=false" % (fd, node))
        self.sink = self.pipeline.get_by_name("sink")
        self.pipeline.set_state(Gst.State.PLAYING)

    def grab(self, wait=0.2):
        """(width, height, bytes) of the newest frame, or None."""
        sample = self.sink.emit("try-pull-sample", int(wait * 1e9))
        if sample is None:
            return None
        caps = sample.get_caps().get_structure(0)
        width, height = caps.get_value("width"), caps.get_value("height")
        buffer = sample.get_buffer()
        ok, info = buffer.map(self.Gst.MapFlags.READ)
        if not ok:
            return None
        try:
            data = bytes(info.data)
        finally:
            buffer.unmap(info)
        stride = len(data) // height if height else width
        if stride != width:
            data = b"".join(data[r * stride:r * stride + width] for r in range(height))
        return width, height, data

    def stop(self):
        self.pipeline.set_state(self.Gst.State.NULL)


def crop(frame, box):
    """The part of a gray frame inside box (x, y, w, h in frame pixels), as a PGM image."""
    width, height, data = frame
    x, y, w, h = (max(0, int(v)) for v in box)
    w, h = min(w, width - x), min(h, height - y)
    if w <= 0 or h <= 0:
        return None
    rows = b"".join(data[(y + r) * width + x:(y + r) * width + x + w] for r in range(h))
    return b"P5\n%d %d\n255\n" % (w, h) + rows


def read_text(pgm, line=True):
    """Tesseract on a PGM image: light text on a dark window is inverted, and the image is doubled
    in size (the prompt's small type loses Polish letters otherwise)."""
    header, _, pixels = pgm.partition(b"255\n")
    w, h = (int(v) for v in header.split()[1:3])
    if pixels and sum(pixels[::97]) / max(1, len(pixels[::97])) < 110:
        pixels = bytes(255 - p for p in pixels)
    rows = []
    for r in range(h):
        row = pixels[r * w:(r + 1) * w]
        wide = bytes(b for p in row for b in (p, p))
        rows.append(wide)
        rows.append(wide)
    pgm = b"P5\n%d %d\n255\n" % (w * 2, h * 2) + b"".join(rows)
    env = dict(os.environ)
    if os.path.exists(os.path.join(TESSDATA, "pol.traineddata")):
        env["TESSDATA_PREFIX"] = TESSDATA
    try:
        out = subprocess.run(["tesseract", "stdin", "stdout", "-l", "pol", "--psm", "7" if line else "6"],
                             input=pgm, capture_output=True, timeout=3, env=env).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    return " ".join(out.decode("utf-8", "replace").split())


STATES = {"listening": "listening", "processing": "processing", "thinking": "thinking",
          "claude is speaking": "speaking", "connecting": "connecting", "muted": "muted"}


def split(text):
    """(phase, your words) from the prompt box: it shows the call's phase, or your words while
    they are being recognized. A phase may come with a stray mark read off its icon."""
    plain = re.sub(r"[^a-ząćęłńóśźż ]", "", text.lower()).strip()
    for key, phase in STATES.items():
        if key in plain and len(plain) <= len(key) + 4:
            return phase, ""
    return ("words", text) if text else ("", "")


class Caption:
    """Reads the prompt box of the call's page in a thread; .live is (phase, your words) as last
    read. places() gives the box's text area in page coordinates and the page's size there
    (frames hold the page only, and are scaled to it)."""

    def __init__(self, places):
        self.places = places
        self.live = ("", "")
        self.read_at = 0.0
        self.error = ""
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        portal = frames = None
        try:
            portal = Portal()
            fd, node = portal.open()
            frames = Frames(fd, node)
            seen = {}
            while not self.stopping.is_set():
                started = time.monotonic()
                frame = frames.grab()
                spots = self.places() if frame else None
                if frame and spots:
                    window_w = spots["window"][0] or frame[0]
                    scale = frame[0] / window_w
                    x, y, w, h = spots["prompt"]
                    image = crop(frame, (x * scale, y * scale, w * scale, h * scale))
                    if image is not None:
                        digest = hashlib.blake2b(image, digest_size=8).digest()
                        if seen.get("prompt", (None,))[0] != digest:
                            seen["prompt"] = (digest, read_text(image))
                            self.live = split(seen["prompt"][1])
                            self.read_at = time.time()
                # At most ~6 reads a second.
                time.sleep(max(0.0, 0.16 - (time.monotonic() - started)))
        except Exception as error:
            self.error = repr(error)
        finally:
            if frames:
                frames.stop()
            if portal:
                portal.close()

    def stop(self):
        self.stopping.set()
