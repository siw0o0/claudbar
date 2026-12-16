"""The voice call's live caption, read off Claude's window.

While you talk the app shows your words in the call's prompt box as they are recognized; the
session's transcript gets them only once you stop, and the page hides them from the accessibility
bus. So they are read off the window's image: KWin renders Claude's window itself through
claudbar-capture (a small root-owned program allowed to take shots of Claude's windows only; see
capture/install.sh), and Tesseract reads the prompt box's text area, only when it changed. It never
asks anything: without that program nothing is read.

Light by design: it runs only during a call while the box says Listening..., reads at most ~6
times a second, and not at all while nothing changes. Needs the Polish model for Tesseract
(pol.traineddata in ~/.local/share/tessdata or the system's tessdata).
"""
import hashlib
import json
import os
import re
import subprocess
import threading
import time

TESSDATA = os.path.expanduser("~/.local/share/tessdata")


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


CAPTURE = "/usr/local/lib/claudbar/claudbar-capture"


def claude_window():
    """The internal id of Claude's window, from a short KWin script (it prints it to the journal)."""
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    path = os.path.expanduser("~/.cache/claudbar/claude-window.js")
    marker = "CLAUDBARWIN%d" % os.getpid()
    with open(path, "w", encoding="utf-8") as f:
        f.write('for (const w of workspace.windowList()) if (w.normalWindow && (w.resourceClass === "com.anthropic.Claude"'
                ' || w.desktopFileName === "com.anthropic.Claude")) print("%s " + w.internalId);' % marker)
    since = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 1))

    def call(obj, iface, method, sig=None, args=None):
        return bus.call_sync("org.kde.KWin", obj, iface, method, GLib.Variant(sig, args) if sig else None,
                             None, 0, 2000, None).unpack()
    call("/Scripting", "org.kde.kwin.Scripting", "unloadScript", "(s)", ("claudbar-window-id",))
    number = call("/Scripting", "org.kde.kwin.Scripting", "loadScript", "(ss)", (path, "claudbar-window-id"))[0]
    if number >= 0:
        call("/Scripting/Script%d" % number, "org.kde.kwin.Script", "run")
    time.sleep(0.15)
    call("/Scripting", "org.kde.kwin.Scripting", "unloadScript", "(s)", ("claudbar-window-id",))
    out = subprocess.run(["journalctl", "--user", "--since", since, "--no-pager", "-o", "cat"],
                         capture_output=True, text=True, timeout=5).stdout
    lines = [line[4:] if line.startswith("js: ") else line for line in out.splitlines()]
    ids = [line.split()[1] for line in lines if line.startswith(marker + " ")]
    return ids[-1] if ids else None


def shot(window, box):
    """A strip of Claude's window (window pixels) as a PGM image, or None."""
    x, y, w, h = (int(v) for v in box)
    try:
        out = subprocess.run([CAPTURE, window, str(x), str(y), str(w), str(h)], capture_output=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 and out.stdout.startswith(b"P5") else None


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
        if not os.access(CAPTURE, os.X_OK):
            self.error = "claudbar-capture is not installed"
            return
        window = None
        seen = None
        try:
            while not self.stopping.is_set():
                started = time.monotonic()
                spot = self.places()
                if spot:
                    if window is None:
                        window = claude_window()
                    image = shot(window, spot["prompt"]) if window else None
                    if image is None:
                        window = None  # the window may have been made anew: looked up again
                    else:
                        digest = hashlib.blake2b(image, digest_size=8).digest()
                        if digest != seen:
                            seen = digest
                            self.live = split(read_text(image))
                            self.read_at = time.time()
                # At most ~6 reads a second, and none while the box is not listening.
                time.sleep(max(0.0, 0.16 - (time.monotonic() - started)))
        except Exception as error:
            self.error = repr(error)

    def stop(self):
        self.stopping.set()
