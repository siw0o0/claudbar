#!/usr/bin/env python3
"""Open a Claude Code session's chat in the Claude desktop app.

Usage: open.py <CLI session id> [--unless-shown]
       open.py --new <folder>
       open.py --voice <folder>
       open.py --voice-resume <CLI session id>
       open.py --follow <folder>
       open.py --end [<folder>]

With --new it starts a new Code session in that folder (made if missing): the panel's voice button
uses one folder for its conversations, so the app's sidebar lists them together under its name.
With --voice it then starts a voice call in it: it finds the app's "Talk to Claude" button through
the desktop's accessibility bus (AT-SPI) and presses it, with no pointer or keys involved. That
needs the app started with --force-renderer-accessibility: without it Chromium shows no buttons
there, and the session only opens ("no-call" is printed).
With --follow it watches the call from the same bus and writes its state and latest line of text
to ~/.cache/claudbar/sessions/voice-call.json for the panel's bubble, until the call ends, and
logs what it sees to ~/.cache/claudbar/voice-debug.jsonl. --end hangs up.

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
import base64
import socket
import struct
import urllib.request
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


TALK = re.compile(r"^talk to claude$", re.I)
# The app asks to confirm a folder that comes from a link ("Trust this workspace?"); only a dialog
# naming this very folder is answered, with its affirmative button.
CONFIRM = re.compile(r"^trust workspace$", re.I)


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
    """Every node under o. The window's own panels carry no "showing" state, so nothing is
    skipped here: callers check it on what they press."""
    if o is None or depth > 80:
        return
    yield o
    for i in range(o.get_child_count()):
        try:
            child = o.get_child_at_index(i)
        except Exception:
            continue
        yield from nodes(child, depth + 1)


def text_of(n):
    try:
        return Atspi_.Text.get_text(n, 0, -1) if n.get_text_iface() is not None else ""
    except Exception:
        return ""


def texts(o):
    return " ".join((n.get_name() or "") + " " + text_of(n) for n in nodes(o))


def showing(n):
    try:
        return n.get_state_set().contains(Atspi_.StateType.SHOWING)
    except Exception:
        return False


def is_button(n):
    try:
        return n.get_role() in (Atspi_.Role.PUSH_BUTTON, Atspi_.Role.BUTTON)
    except Exception:
        return False


def press(o):
    action = o.get_action_iface()
    if action is None:
        return False
    names = [Atspi_.Action.get_action_name(o, i) for i in range(Atspi_.Action.get_n_actions(o))]
    for i, name in enumerate(names):
        if name in ("press", "click", "activate", "doDefault"):
            return Atspi_.Action.do_action(o, i)
    return False


def document_of(n):
    """The web page a node is on: its name is the session's title."""
    for _ in range(80):
        n = n.get_parent()
        if n is None:
            return ""
        if n.get_role() == Atspi_.Role.DOCUMENT_WEB:
            return n.get_name() or ""
    return ""


def buttons(app, pattern, on_screen=True):
    """Buttons named by pattern; on_screen=False also finds them in a minimized window."""
    for frame_index in range(app.get_child_count()):
        for n in nodes(app.get_child_at_index(frame_index)):
            if is_button(n) and pattern.match(n.get_name() or "") and (not on_screen or showing(n)):
                yield n


def talk_buttons(app):
    """The "Talk to Claude" buttons on screen: their place in the tree, and the session they are in."""
    return {n.path: (n, document_of(n)) for n in buttons(app, TALK)}


def confirm(app, folder):
    """Presses Trust in the dialog that names this folder; True when it did."""
    for b in buttons(app, CONFIRM):
        box = b
        for _ in range(5):
            box = box.get_parent()
            if box is None:
                break
            if folder in texts(box):
                return press(b)
    return False


def call(folder, before, wait=25.0, dry=False):
    """After the link: confirm the folder if asked, then press the new session's Talk button.
    The new session is the one whose button is new or whose page changed its title; a window that
    went on showing one session with one button gets it pressed after a few seconds."""
    start = time.monotonic()
    while time.monotonic() - start < wait:
        # A click with Claude closed starts the app: it joins the bus after a moment.
        app = claude_app(Atspi_)
        if app is None:
            time.sleep(0.5)
            continue
        if not dry and folder and confirm(app, folder):
            time.sleep(0.5)
            continue
        found = talk_buttons(app)
        new = [n for key, (n, doc) in found.items() if key not in before or before[key][1] != doc]
        pick = new[0] if new else None
        if pick is None and len(found) == 1 and time.monotonic() - start > 4:
            pick = next(iter(found.values()))[0]
        if pick is not None:
            if dry:
                print("would press Talk to Claude in", repr(document_of(pick)))
                return True
            if press(pick):
                return True
        time.sleep(0.2)
    return False


END = re.compile(r"^(end call|hang up|leave call)$", re.I)
STATE = re.compile(r"^(listening|speaking|thinking|connecting|muted|reconnecting|working)\b", re.I)
CALL_FILE = os.path.expanduser("~/.cache/claudbar/sessions/voice-call.json")
VOICE_FILE = os.path.expanduser("~/.cache/claudbar/voice.json")
DEBUG_FILE = os.path.expanduser("~/.cache/claudbar/voice-debug.jsonl")


def lines_of(doc):
    """The page's text in order: (role, text) for every node that holds words."""
    out = []
    for n in nodes(doc):
        try:
            role = n.get_role_name()
        except Exception:
            continue
        if is_button(n):
            out.append(("button", n.get_name() or ""))
            continue
        t = text_of(n).strip() if role in ("static", "paragraph", "heading", "label", "status", "log", "alert") else ""
        if t and t != "\n":
            out.append((role, t))
    return out


def transcript(folder):
    """The newest Claude Code transcript of a session in this folder: the CLI keeps it under
    ~/.claude/projects/<the folder's path with every character but a letter or digit as ->."""
    if not folder:
        return None
    where = os.path.join(os.path.expanduser("~/.claude/projects"), re.sub(r"[^A-Za-z0-9]", "-", folder))
    files = glob.glob(os.path.join(where, "*.jsonl"))
    return max(files, key=os.path.getmtime) if files else None


def plain(text):
    """Markdown to one plain line: no emphasis, code, headings or list marks."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"^\s*(#+|[-*]|\d+\.)\s+", "", text, flags=re.M)
    text = re.sub(r"[*_`]+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def last_words(path):
    """What you said last (the call passes it to the session as a prompt) and Claude's last reply."""
    you = claude = ""
    you_at = claude_at = ""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 400000))
            tail = f.read().decode("utf-8", "replace").splitlines()[1:]
    except OSError:
        return "", ""
    for line in tail:
        try:
            o = json.loads(line)
        except ValueError:
            continue
        kind = o.get("type")
        if kind == "last-prompt" and o.get("lastPrompt"):
            you = o["lastPrompt"]
        elif kind == "user" and not o.get("isMeta"):
            content = (o.get("message") or {}).get("content")
            if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "text" for b in content):
                you_at = o.get("timestamp") or you_at
        elif kind == "assistant":
            content = (o.get("message") or {}).get("content")
            parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"] if isinstance(content, list) else []
            if any(t.strip() for t in parts):
                claude = plain(" ".join(parts))
                claude_at = o.get("timestamp") or claude_at
    # A reply older than the last thing you said belongs to the question before: Claude is on it.
    if you_at and claude_at and claude_at < you_at:
        claude = ""
    return plain(you), claude


def page_words(doc):
    """What the Claude Code page shows of the conversation: your last message ("You said") and
    Claude's last reply ("Claude responded"), each a list item on the page (an article), read as
    soon as it is there. A question newer than the last reply means Claude is still on it."""
    you = claude = ""
    you_index = claude_index = -1
    index = 0
    for n in nodes(doc):
        try:
            if n.get_role_name() != "article":
                continue
        except Exception:
            continue
        index += 1
        heading = ""
        parts = []
        for part in nodes(n):
            try:
                role = part.get_role_name()
            except Exception:
                continue
            if role == "heading" and not heading:
                heading = part.get_name() or ""
            elif role in ("paragraph", "list item", "heading"):
                t = text_of(part).replace("\ufffc", " ").strip()
                if t and (not parts or t not in parts[-1]):
                    parts.append(t)
        body = re.sub(r"\s+", " ", " ".join(parts)).strip()
        if heading.startswith("You said:"):
            you, you_index = body or heading[len("You said:"):].strip(), index
        elif heading.startswith("Claude responded:"):
            claude, claude_index = body or heading[len("Claude responded:"):].strip(), index
    if you_index > claude_index:
        claude = ""
    return you, claude


def latest(text, size=320):
    """The newest part of a long text, cut at a word: the bubble follows what is being written."""
    if len(text) <= size:
        return text
    cut = text[-size:]
    return "…" + cut[cut.find(" ") + 1:] if " " in cut else "…" + cut


# The app's own page, read over Chromium's debugging port when Claude runs with
# --remote-debugging-port (on 127.0.0.1 only): the call's live caption is on the page but hidden
# from the accessibility bus.
CDP_PORT = int(os.environ.get("CLAUDBAR_CDP_PORT", "9333"))
CDP_DUMP = os.path.expanduser("~/.cache/claudbar/cdp-dump.jsonl")

CALL_PAGE = r"""
(() => {
  const label = el => (el.getAttribute('aria-label') || el.innerText || '').trim();
  const end = [...document.querySelectorAll('button')].find(b => /^end call$/i.test(label(b)));
  if (!end) return null;
  // The prompt's placeholder says who talks: Listening... (you) or Claude is speaking...
  let state = '';
  for (const el of document.querySelectorAll('[data-placeholder],[placeholder],[aria-placeholder]')) {
    const p = el.getAttribute('data-placeholder') || el.getAttribute('placeholder') || el.getAttribute('aria-placeholder') || '';
    if (/listening|speaking|thinking|connecting|working|muted|paused/i.test(p)) { state = p; break; }
  }
  // The live caption: visible text hidden from screen readers, in the voice panel or above the prompt.
  const seen = new Set(), parts = [];
  for (const el of document.querySelectorAll('[aria-hidden="true"], [aria-label="Voice mode"]')) {
    if (el.closest('nav, aside, button, [role="navigation"]')) continue;
    const t = (el.innerText || '').trim();
    if (!t || seen.has(t) || el.offsetParent === null) continue;
    if ([...seen].some(s => s.includes(t))) continue;
    seen.add(t); parts.push(t);
  }
  const out = {state, parts};
  if (DUMP) {
    const panel = document.querySelector('[aria-label="Voice mode"]');
    const box = end.closest('form') || end.parentElement.parentElement.parentElement;
    out.panel = panel ? panel.outerHTML.slice(0, 15000) : '';
    out.around = (box && box.parentElement ? box.parentElement.parentElement || box.parentElement : box).outerHTML.slice(0, 30000);
  }
  return out;
})()
"""


END_CLICK = r"""
(() => {
  const b = [...document.querySelectorAll('button')].find(b => /^end call$/i.test((b.getAttribute('aria-label') || b.innerText || '').trim()));
  if (!b) return false;
  b.click();
  return true;
})()
"""


class WebSocket:
    """A small WebSocket client (RFC 6455) for the debugging port: text frames only."""

    def __init__(self, url, timeout=2.0):
        host, _, path = url[len("ws://"):].partition("/")
        name, _, port = host.partition(":")
        self.sock = socket.create_connection((name, int(port or 80)), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(("GET /%s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, host, key)).encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise OSError("closed during handshake")
            head += chunk
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise OSError("no upgrade: %r" % head[:80])
        self.buffer = head.split(b"\r\n\r\n", 1)[1]

    def _read(self, n):
        while len(self.buffer) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise OSError("closed")
            self.buffer += chunk
        data, self.buffer = self.buffer[:n], self.buffer[n:]
        return data

    def send(self, text):
        data = text.encode()
        mask = os.urandom(4)
        n = len(data)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else
                                struct.pack("!BH", 0x80 | 126, n) if n < 65536 else struct.pack("!BQ", 0x80 | 127, n))
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self):
        message = b""
        while True:
            first, second = self._read(2)
            n = second & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._read(8))[0]
            if second & 0x80:
                mask = self._read(4)
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(self._read(n)))
            else:
                payload = self._read(n)
            opcode = first & 0x0F
            if opcode == 8:
                raise OSError("closed")
            if opcode == 9:
                continue
            message += payload
            if first & 0x80 and opcode in (0, 1, 2):
                return message.decode("utf-8", "replace")

    def close(self):
        try:
            self.sock.sendall(bytes([0x88, 0x80]) + os.urandom(4))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def cdp_pages():
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/json/list" % CDP_PORT, timeout=1) as r:
            return [t for t in json.load(r) if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
    except (OSError, ValueError):
        return None


def cdp_eval(page, expression, timeout=2.0):
    ws = WebSocket(page["webSocketDebuggerUrl"], timeout)
    try:
        ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                            "params": {"expression": expression, "returnByValue": True}}))
        while True:
            reply = json.loads(ws.recv())
            if reply.get("id") == 1:
                return ((reply.get("result") or {}).get("result") or {}).get("value")
    finally:
        ws.close()


class CallPage:
    """The page that holds the call, found once and kept while it answers."""

    def __init__(self):
        self.page = None
        self.dumped = 0

    def read(self, dump=False):
        """The call as the page shows it, {state, parts}; None when no page holds a call;
        False when the debugging port is not there."""
        expression = CALL_PAGE.replace("DUMP", "true" if dump else "false")
        if self.page is not None:
            try:
                value = cdp_eval(self.page, expression)
                if value:
                    return value
            except (OSError, ValueError):
                pass
            self.page = None
        pages = cdp_pages()
        if pages is None:
            return False
        for page in pages:
            try:
                value = cdp_eval(page, expression)
            except (OSError, ValueError):
                continue
            if value:
                self.page = page
                return value
        return None


def write_call(state):
    state["voice"] = True
    state["at"] = int(time.time() * 1000)
    tmp = CALL_FILE + ".tmp"
    os.makedirs(os.path.dirname(CALL_FILE), exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, CALL_FILE)


def claude_pids():
    pids = set()
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                with open("/proc/%s/cmdline" % d, "rb") as f:
                    if b"/claude-desktop" in f.read().split(b"\0")[0]:
                        pids.add(d)
            except OSError:
                continue
    return pids


def claude_audio():
    """What Claude's processes do with sound, as PipeWire sees it whatever the window shows:
    (recording from a microphone, playing sound). During a call the app records (RecordStream)
    while the microphone is on and plays Claude's voice (Playback)."""
    try:
        out = subprocess.run(["pw-dump"], capture_output=True, timeout=3).stdout
        nodes_ = json.loads(out or b"[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return False, False
    pids = None
    recording = playing = False
    for o in nodes_:
        info = o.get("info") or {}
        props = info.get("props") or {}
        kind = props.get("media.class")
        if o.get("type") != "PipeWire:Interface:Node" or kind not in ("Stream/Input/Audio", "Stream/Output/Audio"):
            continue
        ours = "claude" in str(props.get("application.process.binary", "")).lower()
        if not ours:
            if pids is None:
                pids = claude_pids()
            ours = str(props.get("application.process.id", "")) in pids
        if not ours:
            continue
        if kind == "Stream/Input/Audio" and info.get("state") != "suspended":
            recording = True
        if kind == "Stream/Output/Audio" and info.get("state") == "running":
            playing = True
    return recording, playing


def follow(folder="", limit=3 * 3600):
    """Writes the call's state and words until it ends. The call is on while the app shows its
    End call button or Claude records from the microphone; it is over 2 s after neither (45 s at
    the start). Every change of what it sees goes to voice-debug.jsonl."""
    start = time.monotonic()
    started_at = time.time()
    on_at = None
    last = None
    written = 0
    heard_at = -10.0
    recording = False
    seen = None
    log = open(DEBUG_FILE, "w", encoding="utf-8")
    page = CallPage()
    dumps = open(CDP_DUMP, "w", encoding="utf-8")
    dumped_at = -100.0
    heard = {"you": "", "claude": ""}

    def note(**what):
        log.write(json.dumps(dict(t=round(time.monotonic() - start, 1), **what), ensure_ascii=False) + "\n")
        log.flush()

    while time.monotonic() - start < limit:
        now = time.monotonic()
        try:
            # The page itself, when the debugging port is there: the surest sign of the call, its
            # state (who talks) and the live caption. A sample of its HTML goes to cdp-dump.jsonl
            # every 10 s, to tune the reading.
            dump = now - dumped_at > 10
            live = page.read(dump=dump)
            if live:
                if dump:
                    dumps.write(json.dumps(dict(t=round(now - start, 1), **live), ensure_ascii=False) + "\n")
                    dumps.flush()
                    dumped_at = now
                said = re.sub(r"\s+", " ", " ".join(live.get("parts") or [])).strip()
                speaking = bool(re.search(r"speaking", live.get("state") or "", re.I))
                if said:
                    heard["claude" if speaking else "you"] = said
                what = {"page": True, "state": live.get("state"), "said": said[:80]}
                if what != seen:
                    note(**what)
                    seen = what
                on_at = now
                current = {"active": True, "state": "speaking" if speaking else "live",
                           "you": latest(heard["you"], 200), "claude": latest(heard["claude"])}
                if current != last or now - written > 10:
                    write_call(dict(current))
                    last, written = current, now
                time.sleep(0.15)
                continue
            app = claude_app(Atspi_)
            end_button = next(buttons(app, END, on_screen=False), None) if app else None
            if now - heard_at >= 1:
                recording, heard_at = claude_audio()[0], now
            state = ""
            doc = None
            if end_button is not None:
                doc = end_button
                while doc is not None and doc.get_role() != Atspi_.Role.DOCUMENT_WEB:
                    doc = doc.get_parent()
                names = [t for role, t in (lines_of(doc) if doc is not None else []) if role == "button"]
                state = "muted" if any(re.match(r"^turn on microphone$", t, re.I) for t in names) else "live"
            elif recording:
                state = "live"
            what = {"app": app is not None, "end_button": end_button is not None, "recording": recording}
            if what != seen:
                note(**what)
                seen = what
            if state:
                on_at = now
            elif (on_at is not None and now - on_at > 2) or (on_at is None and now - start > 45):
                break
            else:
                time.sleep(0.25)
                continue
            # The words as the call's page shows them, as soon as they are there; with the window on
            # another session, from the session's transcript (written once a message is whole).
            you = claude = ""
            if end_button is not None and doc is not None:
                you, claude = page_words(doc)
            if not you and not claude:
                path = transcript(folder)
                you, claude = last_words(path) if path and os.path.getmtime(path) > started_at - 5 else ("", "")
            current = {"active": True, "state": state, "you": latest(you, 200), "claude": latest(claude)}
            # Rewritten at least every 10 s: the panel takes a silent file for a call that is over.
            if current != last or now - written > 10:
                write_call(dict(current))
                last, written = current, now
                note(write=current)
        except Exception as error:  # a node gone mid-read, a file mid-write: try again
            note(error=repr(error))
        time.sleep(0.25)
    note(end=True)
    write_call({"active": False, "state": "", "you": "", "claude": ""})


KWIN_SHOW = """const app = "com.anthropic.Claude";
for (const w of workspace.windowList())
    if (w.normalWindow && (w.desktopFileName === app || w.resourceClass === app) && w.minimized) w.minimized = false;
"""
KWIN_HIDE = """const app = "com.anthropic.Claude";
for (const w of workspace.windowList())
    if (w.normalWindow && (w.desktopFileName === app || w.resourceClass === app) && w !== workspace.activeWindow) w.minimized = true;
"""


def kwin(script):
    """Runs a short KWin script over D-Bus (load, run, unload)."""
    path = os.path.join(os.path.expanduser("~/.cache/claudbar"), "kwin-voice.js")
    with open(path, "w", encoding="utf-8") as f:
        f.write(script)
    call_ = ["gdbus", "call", "--session", "--dest", "org.kde.KWin"]
    try:
        subprocess.run(call_ + ["--object-path", "/Scripting", "--method", "org.kde.kwin.Scripting.unloadScript", "claudbar-voice"], capture_output=True, timeout=3)
        out = subprocess.run(call_ + ["--object-path", "/Scripting", "--method", "org.kde.kwin.Scripting.loadScript", path, "claudbar-voice"], capture_output=True, timeout=3, text=True).stdout
        number = re.search(r"-?\d+", out or "")
        if number and int(number.group()) >= 0:
            subprocess.run(call_ + ["--object-path", "/Scripting/Script%s" % number.group(), "--method", "org.kde.kwin.Script.run"], capture_output=True, timeout=3)
        subprocess.run(call_ + ["--object-path", "/Scripting", "--method", "org.kde.kwin.Scripting.unloadScript", "claudbar-voice"], capture_output=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        pass


def end_call(folder=""):
    """Presses End call. With the window minimized the app may not show the button: the window
    comes back unfocused for the moment it takes, then goes back down."""
    # Over the debugging port: a click on the page's End call button.
    pages = cdp_pages() or []
    for page_ in pages:
        try:
            if cdp_eval(page_, END_CLICK):
                return True
        except (OSError, ValueError):
            continue
    app = claude_app(Atspi_)
    b = next(buttons(app, END, on_screen=False), None) if app else None
    if b is not None and press(b):
        return True
    # The window may show another session: the call's own session comes back first.
    path = transcript(folder)
    session = local_id(os.path.basename(path)[:-len(".jsonl")]) if path else None
    if session:
        open_url("claude://code/continue?session=%s&source=claudbar" % session)
    kwin(KWIN_SHOW)
    end = time.monotonic() + 4
    done = False
    while time.monotonic() < end and not done:
        app = claude_app(Atspi_)
        b = next(buttons(app, END, on_screen=False), None) if app else None
        done = b is not None and press(b)
        if not done:
            time.sleep(0.2)
    kwin(KWIN_HIDE)
    return done


Atspi_ = None


def main():
    global Atspi_
    if sys.argv[1:2] == ["--follow"]:
        Atspi_ = atspi()
        rest = [a for a in sys.argv[2:] if a != "--debug"]
        if Atspi_:
            follow(os.path.abspath(os.path.expanduser(rest[0])) if rest else "")
        return
    if sys.argv[1:2] == ["--end"]:
        Atspi_ = atspi()
        rest = sys.argv[2:]
        print("ended" if Atspi_ and end_call(os.path.abspath(os.path.expanduser(rest[0])) if rest else "") else "")
        return
    if sys.argv[1:2] in (["--new"], ["--voice"]):
        folder = os.path.abspath(os.path.expanduser(sys.argv[2])) if len(sys.argv) > 2 else ""
        if not folder:
            return
        os.makedirs(folder, exist_ok=True)
        voice = sys.argv[1] == "--voice"
        if voice:
            # For the Claudbar mod: sessions in this folder file themselves under this sidebar section.
            os.makedirs(os.path.dirname(VOICE_FILE), exist_ok=True)
            with open(VOICE_FILE, "w", encoding="utf-8") as f:
                json.dump({"folder": folder, "section": os.path.basename(folder)}, f, ensure_ascii=False)
        Atspi_ = atspi() if voice else None
        app = claude_app(Atspi_) if Atspi_ else None
        before = talk_buttons(app) if app else {}
        if "--dry" in sys.argv[3:]:
            print("before:", {k: doc for k, (n, doc) in before.items()})
            call(folder, {}, wait=2, dry=True)
            return
        # A call gets a window of its own: the widget minimizes it, and the call's page stays put
        # whatever the main window shows.
        open_url("claude://code/new?%sfolder=%s&source=claudbar" % ("window=new&" if voice else "", urllib.parse.quote(folder, safe="")))
        if voice:
            sys.stdout.flush()
            print("called" if Atspi_ and call(folder, before) else "no-call")
        return
    if sys.argv[1:2] == ["--voice-resume"]:
        # Back to a voice conversation: its chat opens and a new call starts in it.
        cli_id = sys.argv[2] if len(sys.argv) > 2 else ""
        session = local_id(cli_id) if re.fullmatch(r"[0-9a-f-]{36}", cli_id) else None
        if session is None:
            return
        Atspi_ = atspi()
        app = claude_app(Atspi_) if Atspi_ else None
        before = talk_buttons(app) if app else {}
        open_url("claude://code/continue?session=%s&window=new&source=claudbar" % session)
        sys.stdout.flush()
        print("called" if Atspi_ and call("", before) else "no-call")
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
