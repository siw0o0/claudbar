#!/usr/bin/env python3
"""Open a Claude Code session's chat in the Claude desktop app.

Usage: open.py <CLI session id> [--unless-shown]
       open.py --new <folder>
       open.py --voice <folder>

With --new it starts a new Code session in that folder (made if missing): the panel's voice button
uses one folder for its conversations, so the app's sidebar lists them together under its name.
With --voice it then starts a voice call in it: it finds the app's "Talk to Claude" button through
the desktop's accessibility bus (AT-SPI) and presses it, with no pointer or keys involved. That
needs the app started with --force-renderer-accessibility: without it Chromium shows no buttons
there, and the session only opens ("no-call" is printed).

With --unless-shown (Claude's window is in front) it prints "shown" and opens nothing when the
app already shows that chat: the one it focused last.

The app's deep link takes its own session id (local_...), found by the session file that holds
the CLI session id. The link goes straight to the running app over Chromium's singleton socket,
the way a second app instance hands over its command line, which skips starting that instance
(over a second). Without the socket it falls back to xdg-open.
"""
import glob
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse

CONFIG = os.path.expanduser("~/.config/Claude")


FOCUSED = re.compile(r'"lastFocusedAt"\s*:\s*(\d+)')


def sessions():
    """Each app session file's text, newest first."""
    files = glob.glob(os.path.join(CONFIG, "claude-code-sessions", "*", "*", "local_*.json"))
    for path in sorted(files, key=os.path.getmtime, reverse=True):
        try:
            with open(path, encoding="utf-8") as f:
                yield os.path.basename(path)[:-len(".json")], f.read()
        except OSError:
            continue


def local_id(cli_id):
    pattern = re.compile(r'"cliSessionId"\s*:\s*"%s"' % re.escape(cli_id))
    return next((name for name, text in sessions() if pattern.search(text)), None)


def shown():
    """The chat the app shows: the session it focused last."""
    best, at = None, -1
    for name, text in sessions():
        m = FOCUSED.search(text)
        if m and int(m.group(1)) > at:
            best, at = name, int(m.group(1))
    return best


def hand_over(url):
    # START \0 cwd \0 argc \0 argv... : what Electron's second instance sends; the app answers ACK.
    argv = [b"claudbar", url.encode()]
    message = b"\0".join([b"START", os.getcwd().encode(), str(len(argv)).encode()] + argv)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(2)
        s.connect(os.path.join(CONFIG, "SingletonSocket"))
        s.sendall(message)
        s.shutdown(socket.SHUT_WR)
        return s.recv(16).startswith(b"ACK")


def open_url(url):
    try:
        handed = hand_over(url)
    except OSError:
        handed = False
    if not handed:
        subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # Tells the widget a chat was opened, so it brings the app's window forward.
    print("opened")


TALK = re.compile(r"talk to claude", re.I)
# The app asks to confirm a folder that comes from a link; only a dialog naming this very folder is
# answered, with its affirmative button.
CONFIRM = re.compile(r"^(open|continue|trust|allow|yes|ok|otwórz|kontynuuj|zaufaj|zezwól|tak)\b", re.I)


def atspi():
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        return Atspi
    except (ImportError, ValueError):
        return None


def claude_app(Atspi):
    desktop = Atspi.get_desktop(0)
    for i in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(i)
        if app is not None and app.get_name() == "claude-desktop":
            return app
    return None


def nodes(o, depth=0):
    """Every node under o that is on screen; hidden subtrees (other tabs, closed menus) are skipped."""
    if o is None or depth > 80:
        return
    yield o
    for i in range(o.get_child_count()):
        try:
            child = o.get_child_at_index(i)
        except Exception:
            continue
        if child is not None and child.get_state_set().contains(Atspi_.StateType.SHOWING):
            yield from nodes(child, depth + 1)


def texts(o):
    out = []
    for n in nodes(o):
        try:
            out.append(n.get_name() or "")
            if n.get_role() in (Atspi_.Role.LABEL, Atspi_.Role.STATIC, Atspi_.Role.PARAGRAPH, Atspi_.Role.TEXT):
                t = n.get_text_iface()
                if t is not None:
                    out.append(t.get_text(0, -1))
        except Exception:
            continue
    return " ".join(out)


def press(o):
    action = o.get_action_iface()
    if action is None:
        return False
    for i in range(action.get_n_actions()):
        if action.get_action_name(i) in ("press", "click", "activate", "doDefault"):
            return action.do_action(i)
    return action.get_n_actions() > 0 and action.do_action(0)


def talk_buttons(app):
    """The "Talk to Claude" buttons on screen, keyed by where they are in the tree."""
    found = {}
    for frame_index in range(app.get_child_count()):
        frame = app.get_child_at_index(frame_index)
        for n in nodes(frame):
            try:
                if n.get_role() == Atspi_.Role.PUSH_BUTTON and TALK.search(n.get_name() or ""):
                    found[n.path if hasattr(n, "path") else id(n)] = (n, frame)
            except Exception:
                continue
    return found


def call(folder, before, wait=20.0):
    """After the link: confirm the folder if asked, then press the new session's Talk button."""
    end = time.monotonic() + wait
    while time.monotonic() < end:
        # A click with Claude closed starts the app: it joins the bus after a moment.
        app = claude_app(Atspi_)
        if app is None:
            time.sleep(0.5)
            continue
        for frame_index in range(app.get_child_count()):
            frame = app.get_child_at_index(frame_index)
            for n in nodes(frame):
                try:
                    role = n.get_role()
                except Exception:
                    continue
                if role in (Atspi_.Role.DIALOG, Atspi_.Role.ALERT) and folder in texts(n):
                    for b in nodes(n):
                        if b.get_role() == Atspi_.Role.PUSH_BUTTON and CONFIRM.match(b.get_name() or ""):
                            press(b)
                            break
        buttons = talk_buttons(app)
        new = [b for key, b in buttons.items() if key not in before]
        # The new session's button; with none new after a while, the one in the active window.
        pick = new[0][0] if new else None
        if pick is None and time.monotonic() > end - wait / 2:
            active = [b for b, frame in buttons.values() if frame.get_state_set().contains(Atspi_.StateType.ACTIVE)]
            pick = active[0] if active else None
        if pick is not None and press(pick):
            return True
        time.sleep(0.25)
    return False


Atspi_ = None


def main():
    global Atspi_
    if sys.argv[1:2] in (["--new"], ["--voice"]):
        folder = os.path.abspath(os.path.expanduser(sys.argv[2])) if len(sys.argv) > 2 else ""
        if not folder:
            return
        os.makedirs(folder, exist_ok=True)
        voice = sys.argv[1] == "--voice"
        Atspi_ = atspi() if voice else None
        app = claude_app(Atspi_) if Atspi_ else None
        before = talk_buttons(app) if app else {}
        open_url("claude://code/new?folder=%s&source=claudbar" % urllib.parse.quote(folder, safe=""))
        if voice:
            sys.stdout.flush()
            print("called" if Atspi_ and call(folder, before) else "no-call")
        return
    cli_id = sys.argv[1] if len(sys.argv) > 1 else ""
    if not re.fullmatch(r"[0-9a-f-]{36}", cli_id):
        return
    session = local_id(cli_id)
    if session is None:
        return  # a terminal session: no chat in the app
    if "--unless-shown" in sys.argv[2:] and shown() == session:
        print("shown")
        return
    open_url("claude://code/continue?session=%s&source=claudbar" % session)


if __name__ == "__main__":
    main()
