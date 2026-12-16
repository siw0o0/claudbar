#!/usr/bin/env python3
"""Open a Claude Code session's chat in the Claude desktop app.

Usage: open.py <CLI session id> [--unless-shown]
       open.py --new <folder>
       open.py --voice <folder> [--prompt <first message>] [--fresh]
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
import datetime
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


def nodes_from_end(o, depth=0):
    """Every node under o, last first: the prompt box and its buttons are at the end of the page,
    so a search for them stops after a small part of the tree (~12 ms instead of ~140 ms)."""
    if o is None or depth > 80:
        return
    for i in range(o.get_child_count() - 1, -1, -1):
        try:
            child = o.get_child_at_index(i)
        except Exception:
            continue
        yield from nodes_from_end(child, depth + 1)
    yield o


def first_button(app, pattern, on_screen=True):
    for frame_index in range(app.get_child_count()):
        for n in nodes_from_end(app.get_child_at_index(frame_index)):
            if is_button(n) and pattern.match(n.get_name() or "") and (not on_screen or showing(n)):
                return n
    return None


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


START_LOG = os.path.expanduser("~/.cache/claudbar/voice-start.jsonl")
# The transcript of the session the last call() made.
MADE = [None]


SEND = re.compile(r"^(send|send message)$", re.I)


def document_node(n):
    for _ in range(80):
        n = n.get_parent()
        if n is None or n.get_role() == Atspi_.Role.DOCUMENT_WEB:
            return n
    return None


def session_made(folder, marker, since):
    """The transcript in the folder, written since the click, that holds the first message and
    Claude's reply to it (the call then starts on a quiet session, with nothing for it to report);
    None until there is one. Not just the newest file: another session's may have been written
    later."""
    where = os.path.dirname(transcript(folder) or "")
    files = sorted(glob.glob(os.path.join(where, "*.jsonl")), key=os.path.getmtime, reverse=True) if where else []
    for path in files[:6]:
        try:
            if os.path.getmtime(path) < since - 2:
                break
            if made_in(path, marker):
                return path
        except OSError:
            continue
    return None


def made_in(path, marker):
    try:
        asked_ = False
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if not asked_:
                    asked_ = marker in line and '"type":"user"' in line.replace(" ", "")
                    continue
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if o.get("type") == "system" and o.get("subtype") in ("stop_hook_summary", "turn_duration"):
                    return True
                if o.get("type") == "assistant":
                    content = (o.get("message") or {}).get("content")
                    if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "text" for b in content) \
                            and (o.get("message") or {}).get("stop_reason") in ("end_turn", None):
                        return True
        return False
    except OSError:
        return False


def call(folder, before, wait=25.0, dry=False, prompt="", talk=True, title="", focus=""):
    """After the link: confirm the folder if asked, then start the call in the new session: one
    whose Talk button was not there before, or whose page changed its title (the window went on to
    the new session). A button of the session shown before the click is never pressed.
    With a prompt (the link put it in the prompt box), it is sent first and the call starts once
    the page shows it: the app makes the session, and so its transcript, only with a first
    message, and the call's words are written there. What it sees goes to voice-start.jsonl."""
    start = time.monotonic()
    log = open(START_LOG, "w", encoding="utf-8")

    def note(**what):
        log.write(json.dumps(dict(t=round(time.monotonic() - start, 2), **what), ensure_ascii=False) + "\n")
        log.flush()

    note(before=[doc for n, doc in before.values()], prompt=prompt)
    marker = prompt[:40]
    wall = time.time()
    made = False
    sent_in = None  # the page the first message went out on
    seen = None
    while time.monotonic() - start < wait:
        try:
            # A click with Claude closed starts the app: it joins the bus after a moment.
            app = claude_app(Atspi_)
            if app is None:
                time.sleep(0.5)
                continue
            if not dry and folder and confirm(app, folder):
                note(confirmed=folder)
                time.sleep(0.5)
                continue
            if focus and shown() != focus:
                # The link is on its way: the window still shows the session before (voice
                # sessions share their titles, so the page alone cannot tell them apart).
                time.sleep(0.03)
                continue
            if focus or title:
                # The session's page (the app shows it now, or it is known by its title): its
                # button is the first from the end, no need to tell it from the one before.
                talk = first_button(app, TALK)
                doc = document_of(talk) if talk is not None else ""
                found = {talk.path: (talk, doc)} if talk is not None else {}
                new = [talk] if talk is not None and (not title or doc.startswith(title)) else []
            else:
                found = talk_buttons(app)
            if not (focus or title):
                new = [n for key, (n, doc) in found.items() if key not in before or before[key][1] != doc]
            what = {"talk": [doc for n, doc in found.values()], "new": len(new), "sent": sent_in is not None}
            if what != seen:
                note(**what)
                seen = what
            if new and dry:
                print("would press Talk to Claude in", repr(document_of(new[0])))
                return True
            if new and prompt and sent_in is None and time.monotonic() - start > 8:
                # The link did not put the message in (or it would not send): the call starts
                # anyway, its words then show once Claude Code gets the first request.
                note(unsent=True)
                prompt = ""
            if new and prompt and sent_in is None:
                doc = document_node(new[0])
                entry = next((n for n in nodes(doc) if n.get_role() == Atspi_.Role.ENTRY), None) if doc else None
                # The box holds its text in a paragraph inside it: the box's own text is one
                # object character.
                typed = texts(entry).replace("\ufffc", " ") if entry is not None else ""
                if marker not in typed and entry is not None and entry.get_editable_text_iface() is not None:
                    Atspi_.EditableText.set_text_contents(entry, prompt)
                    typed = texts(entry).replace("\ufffc", " ")
                send = next((n for n in nodes(doc) if is_button(n) and SEND.match(n.get_name() or "") and showing(n)), None) if doc else None
                note(typed=re.sub(r"\s+", " ", typed).strip()[:80], send=send is not None)
                if marker in typed and send is not None and press(send):
                    sent_in = doc
                    note(sent=True)
                time.sleep(0.3)
                continue
            if sent_in is not None:
                # The call starts once the session's transcript holds the first message: from
                # then on the app writes the call's words there. Its button is the new session's
                # (a page other than the one shown before the click).
                if not made:
                    made_path = session_made(folder, marker, wall)
                    if made_path:
                        made = True
                        MADE[0] = made_path
                        note(session=os.path.basename(made_path))
                        if not talk:
                            return True
                if made:
                    for n, doc in found.values():
                        if not any(doc == d for k, (m_, d) in before.items()):
                            pressed = press(n)
                            note(pressed=pressed, doc=doc)
                            if pressed:
                                return True
                time.sleep(0.25)
                continue
            if new:
                pressed = press(new[0])
                note(pressed=pressed, doc=document_of(new[0]))
                if pressed:
                    return True
        except Exception as error:
            note(error=repr(error))
        time.sleep(0.03)
    note(gave_up=True)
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


VOICE_LINE = re.compile(r"^(User|Claude) \(voice\):\s*", re.M)


class Talk:
    """What you and Claude said in the call, line by line from the session's transcript. The app
    writes every utterance of a call there as it is said (system entries, subtype voice_call_talk:
    "User (voice): ..." and "Claude (voice): ..."). Without those (an older app), the last prompt
    the call passed on and Claude's last reply in the session. Only what was said from `since` on
    (an ISO time in UTC) counts: a call that goes back to an older conversation starts empty."""

    def __init__(self, since="", skip=""):
        self.since, self.skip = since, skip
        self.you = self.claude = self.you_at = self.claude_at = ""
        self.said = {"User": ("", ""), "Claude": ("", "")}
        self.talk = []
        self.on_you = None  # called with (text, saidAt) for each new thing you say

    def feed(self, line):
        try:
            o = json.loads(line)
        except ValueError:
            return
        kind = o.get("type")
        if kind == "system" and o.get("subtype") == "voice_call_talk":
            m = VOICE_LINE.search(o.get("content") or "")
            if m:
                at = (o.get("origin") or {}).get("saidAt") or o.get("timestamp") or ""
                if at >= self.since:
                    text = o["content"][m.end():].strip()
                    # In a silent call Claude's spoken lines are not shown (the voice is muted and only
                    # fills time: "on it", "done"): its model's written answers are, below.
                    if m.group(1) == "User":
                        self.starter = False  # what follows answers you
                    if m.group(1) == "User" or not SILENT:
                        self.talk.append(("you" if m.group(1) == "User" else "claude", plain(text), at))
                        del self.talk[:-400]
                    if m.group(1) == "User" and self.on_you:
                        self.on_you(text, at)
                    if at >= self.said[m.group(1)][1]:
                        self.said[m.group(1)] = (text, at)
            return
        if kind == "last-prompt" and o.get("lastPrompt"):
            self.you = o["lastPrompt"]
        elif kind == "user" and not o.get("isMeta"):
            content = (o.get("message") or {}).get("content")
            if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "text" for b in content):
                self.you_at = o.get("timestamp") or self.you_at
                typed = " ".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
                # The widget's message that made the session: its reply ("ready") is no answer.
                self.starter = bool(self.skip) and self.skip in typed
        elif kind == "assistant":
            content = (o.get("message") or {}).get("content")
            parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"] if isinstance(content, list) else []
            if any(t.strip() for t in parts):
                self.claude = plain(" ".join(parts))
                self.claude_at = o.get("timestamp") or self.claude_at
                if SILENT and self.claude_at >= self.since and not getattr(self, "starter", False):
                    self.talk.append(("claude", self.claude, self.claude_at))
                    del self.talk[:-400]
                    self.said["Claude"] = (self.claude, self.claude_at)

    def result(self):
        you, claude, you_at, claude_at = self.you, self.claude, self.you_at, self.claude_at
        if self.said["User"][0] or self.said["Claude"][0]:
            (you, you_at), (claude, claude_at) = self.said["User"], self.said["Claude"]
        else:
            # The message the widget sent to make the session, and the reply to it, are no talk.
            if self.skip and you.startswith(self.skip):
                you = claude = ""
            if you_at < self.since:
                you = ""
            if claude_at < self.since:
                claude = ""
        # A reply older than the last thing you said belongs to the question before: Claude is on it.
        if you_at and claude_at and claude_at < you_at:
            claude = claude_at = ""
        talk = sorted(self.talk, key=lambda t: t[2])
        return plain(you), plain(claude), claude_at, talk[-80:]


def last_words(path, since="", skip=""):
    """Talk over a whole transcript file at once."""
    talk = Talk(since, skip)
    try:
        with open(path, "rb") as f:
            for line in f:
                talk.feed(line.decode("utf-8", "replace"))
    except OSError:
        return "", "", "", []
    return talk.result()


def latest(text, size=320):
    """The newest part of a long text, cut at a word: the bubble follows what is being written."""
    if len(text) <= size:
        return text
    cut = text[-size:]
    return "…" + cut[cut.find(" ") + 1:] if " " in cut else "…" + cut


class Words:
    """The call's talk, read from its transcript as it grows: the whole file once, then only what
    was added (a long session's file holds far more than the call; nothing of the call is lost)."""

    def __init__(self, skip="", session="", on_you=None):
        self.skip = skip
        self.session = session
        self.on_you = on_you
        self.path = None
        self.offset = 0
        self.rest = b""
        self.talk = None
        self.value = ("", "", "", [])

    def read(self, folder, since):
        newest = transcript(folder)
        # The call's own session when the starter named it.
        path = os.path.join(os.path.dirname(newest), self.session + ".jsonl") if newest and self.session else newest
        try:
            size = os.path.getsize(path) if path else -1
        except OSError:
            size = -1
        if size < 0:
            return "", "", "", []
        if path != self.path or size < self.offset or self.talk is None:
            began = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(since - 5))
            self.path, self.offset, self.rest, self.talk = path, 0, b"", Talk(began, self.skip)
            self.talk.on_you = self.on_you
        if size > self.offset:
            try:
                with open(path, "rb") as f:
                    f.seek(self.offset)
                    data = self.rest + f.read(size - self.offset)
            except OSError:
                return self.value
            self.offset = size
            lines = data.split(b"\n")
            self.rest = lines.pop()  # a line still being written
            for line in lines:
                if line:
                    self.talk.feed(line.decode("utf-8", "replace"))
            self.value = self.talk.result()
        return self.value

    @property
    def key(self):
        return (self.path,) if self.path else None


def quick_command(text, said_at):
    """A short command you just said (pause, louder, open Tidal...), done at once: see fastpath.py.
    Only what was said in the last few seconds: a follower that reads the call again from its start
    does not do old commands a second time."""
    try:
        import calendar
        said = calendar.timegm(time.strptime(said_at[:19], "%Y-%m-%dT%H:%M:%S"))  # saidAt is in UTC
    except (ValueError, TypeError):
        return
    if time.time() - said > 8:
        return
    import fastpath
    action = fastpath.match(text)
    if not action:
        return
    started = time.monotonic()
    try:
        fastpath.run(action, kwin=lambda script: kwin(script, "claudbar-quick"))
        outcome = "done"
    except Exception as error:
        outcome = repr(error)
    with open(os.path.expanduser("~/.cache/claudbar/voice-quick.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": time.strftime("%H:%M:%S"), "said": text, "action": list(action), "outcome": outcome,
                            "ms": round((time.monotonic() - started) * 1000)}, ensure_ascii=False) + "\n")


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
    outputs = []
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
        if kind == "Stream/Output/Audio":
            outputs.append(o.get("id"))
            if info.get("state") == "running":
                playing = True
    return recording, playing, outputs


# Silent calls, as Skydive works: Claude's voice is muted for the call (its sound streams in
# PipeWire; your microphone stays on) and its answers show as text in the bubble. CLAUDBAR_VOICE_SILENT=0
# keeps the voice.
SILENT = os.environ.get("CLAUDBAR_VOICE_SILENT", "1") != "0"


def mute_streams(ids, on):
    for node in ids:
        subprocess.run(["wpctl", "set-mute", str(node), "1" if on else "0"], capture_output=True, timeout=2)


def prompt_place(end_button):
    """Where the call's prompt box shows its text, in page coordinates: while you talk your words
    show there as they are recognized (read off the window's image by caption.py)."""
    doc = end_button
    while doc is not None and doc.get_role() != Atspi_.Role.DOCUMENT_WEB:
        doc = doc.get_parent()
    box = end_button
    for _ in range(12):
        box = box.get_parent() if box is not None else None
        if box is None or doc is None:
            return None
        entry = next((n for n in nodes(box) if n.get_role() == Atspi_.Role.ENTRY), None)
        if entry is not None:
            break
    ext = lambda n: Atspi_.Component.get_extents(n, Atspi_.CoordType.WINDOW)
    d, e = ext(doc), ext(entry)
    # The text ends where the buttons inside the box begin (microphone, End call, send).
    right = e.x + e.width
    for n in nodes(box):
        if is_button(n) and showing(n):
            b = ext(n)
            if b.x > e.x + 60 and b.y < e.y + e.height and b.y + b.height > e.y:
                right = min(right, b.x)
    return {"window": (d.width, d.height), "prompt": (e.x - d.x, e.y - d.y - 3, max(10, right - e.x - 4), e.height + 6),
            "entry": entry}


def placeholder(entry):
    """The call's phase as the prompt box states it (its placeholder, read straight off the box):
    Listening..., Thinking…, Claude is speaking... Your words are drawn over the box, hidden from
    this bus, so only they are read off the window's image, and only while you are being heard."""
    try:
        text = (entry.get_attributes() or {}).get("placeholder", "")
    except Exception:
        return ""
    low = text.lower()
    for key, phase in (("listening", "listening"), ("thinking", "thinking"), ("processing", "processing"),
                       ("speaking", "speaking"), ("connecting", "connecting"), ("muted", "muted")):
        if key in low:
            return phase
    return ""


def millis(stamp):
    try:
        return int(datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() * 1000)
    except (ValueError, AttributeError):
        return 0


def follow(folder="", limit=3 * 3600):
    """Writes the call's state and words until it ends. The words come from the session's
    transcript, checked every 20 ms (the app writes each utterance there ~0.1 s after it is said).
    The call is on while Claude records from the microphone (PipeWire, checked every 0.2 s) or has
    it switched off (the window's button, read once a second); it is over ~1 s after the microphone
    stops otherwise, without waiting for the End call button, which the app leaves up to ~10 s.
    Every change of what it sees goes to voice-debug.jsonl."""
    start = time.monotonic()
    started_at = time.time()
    on_at = None
    last = None
    written = 0
    checked_at = -10.0
    heard_at = -10.0
    recording = muted = False
    silenced = set()
    recorded_at = None
    end_button = None
    seen_end = False
    state = ""
    seen = None
    log = open(DEBUG_FILE, "w", encoding="utf-8")
    try:
        with open(VOICE_FILE, encoding="utf-8") as f:
            voice = json.load(f)
    except (OSError, ValueError):
        voice = {}
    first = (voice.get("prompt") or "")[:40]
    words = Words(first, voice.get("session") or "", on_you=quick_command)
    # The call began when its start was asked for (a follower started again mid-call keeps it all).
    if 0 < time.time() - float(voice.get("started") or 0) < 6 * 3600:
        started_at = float(voice["started"])
    caption = None
    place = {"spot": None, "phase": ""}
    phase = ""
    phase_at = -10.0

    def note(**what):
        log.write(json.dumps(dict(t=round(time.monotonic() - start, 2), **what), ensure_ascii=False) + "\n")
        log.flush()

    while time.monotonic() - start < limit:
        now = time.monotonic()
        try:
            # The sound every 0.2 s (cheap); the window once a second, or at once when the
            # microphone stops (reading it takes ~0.1-0.2 s).
            if now - heard_at >= 0.2:
                heard_at = now
                was = recording
                recording, _playing, outputs = claude_audio()
                if SILENT and state:
                    fresh = [n for n in outputs if n not in silenced]
                    if fresh:
                        mute_streams(fresh, True)
                        silenced.update(fresh)
                        note(silenced=fresh)
                if recording:
                    recorded_at = now
                if was and not recording:
                    checked_at = -10.0
            if now - checked_at >= 0.5:
                checked_at = now
                app = claude_app(Atspi_)
                # Only a button on screen: the window keeps the page of a call that ended (its
                # page went out of view) with the button hidden in it.
                end_button = first_button(app, END) if app else None
                muted = False
                if end_button is not None:
                    doc = end_button
                    while doc is not None and doc.get_role() != Atspi_.Role.DOCUMENT_WEB:
                        doc = doc.get_parent()
                    names = [t for role, t in (lines_of(doc) if doc is not None else []) if role == "button"]
                    muted = any(re.match(r"^turn on microphone$", t, re.I) for t in names)
                    try:
                        place["spot"] = prompt_place(end_button)
                    except Exception:
                        place["spot"] = None
                    # Your words as you say them: read off the window's image while the call's
                    # page shows and you are heard (the page hides them from this bus).
                    if caption is None and place["spot"] and not os.environ.get("CLAUDBAR_NO_CAPTION"):
                        try:
                            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                            import caption as caption_module
                            caption = caption_module.Caption(
                                lambda: place["spot"] if place["spot"] and place.get("phase") == "listening" else None)
                            note(caption="started")
                        except Exception as error:
                            note(caption=repr(error))
                else:
                    place["spot"] = None
                seen_end = seen_end or end_button is not None
                what = {"app": app is not None, "end_button": end_button is not None, "recording": recording, "muted": muted}
                if what != seen:
                    note(**what)
                    seen = what
            # The call is on while Claude records from the microphone, or while the microphone is
            # switched off in it. A microphone that stopped without being switched off means the
            # call is over: the app takes its End call button away up to ~10 s later, so that
            # button alone does not keep the call on once the microphone was heard.
            # The call is over once its End call button is off screen (the app ends a call whose
            # page goes out of view, and leaves its microphone stream open a while).
            if end_button is None and seen_end:
                state = ""
            elif recording:
                state = "live"
            elif end_button is not None and muted:
                state = "muted"
            elif end_button is not None and recorded_at is None:
                state = "live"  # the call is starting
            elif recorded_at is not None and (now - recorded_at < 0.9 or checked_at < recorded_at + 0.9):
                # A short gap in the stream, or the window not looked at since it stopped (switching
                # the microphone off shows in the window a moment later): look once more first.
                if now - recorded_at >= 0.9:
                    checked_at = -10.0
            else:
                state = ""
            if state:
                on_at = now
            elif (on_at is not None and (recorded_at is not None or seen_end or now - on_at > 2)) or (on_at is None and now - start > 45):
                note(over={"recording": recording, "end_button": end_button is not None})
                break
            if not state:
                time.sleep(0.01)
                continue
            you, claude, claude_at, talk = words.read(folder, started_at)
            path = words.key[0] if words.key else None
            session = os.path.basename(path)[:-len(".jsonl")] if path else ""
            # The whole conversation of this call for the bubble (it scrolls), and when Claude began
            # its last reply: the widget reveals it at the pace of speech (it is written at once).
            # The phase straight from the prompt box, a few times a second (cheap).
            if place["spot"] and now - phase_at >= 0.1:
                phase_at = now
                place["phase"] = placeholder(place["spot"]["entry"])
            phase = place.get("phase", "") if place["spot"] else ""
            live = ""
            if caption is not None and phase == "listening":
                heard_phase, heard = caption.live
                if heard_phase == "words" and time.time() - caption.read_at < 4:
                    live = heard
            current = {"active": True, "silent": SILENT, "state": state, "you": latest(you, 200), "claude": claude[:4000],
                       "claude_at": millis(claude_at), "session": session, "live": latest(live, 200), "phase": phase,
                       "talk": [[who, text[:4000], millis(at)] for who, text, at in talk]}
            # Rewritten at least every 10 s: the panel takes a silent file for a call that is over.
            if current != last or now - written > 10:
                write_call(dict(current))
                if current != last:
                    note(write={k: current[k] for k in ("state", "you", "claude")}, lines=len(current["talk"]))
                last, written = current, now
        except Exception as error:  # a node gone mid-read, a file mid-write: try again
            note(error=repr(error))
        time.sleep(0.01)
    note(end=True)
    if silenced:
        mute_streams(sorted(silenced), False)  # Claude's sound back once the call is over
    if caption is not None:
        caption.stop()
        if caption.error:
            note(caption_error=caption.error)
    write_call({"active": False, "state": "", "you": "", "claude": "", "talk": []})



END_LOG = os.path.expanduser("~/.cache/claudbar/voice-end.jsonl")


def end_call(folder=""):
    """Presses End call. A press the bus reports as failed counts once the button is gone. Only
    when no window shows the button does the call's session come back into view (which itself
    ends the call: the app ends a call whose page goes out of view)."""
    start = time.monotonic()
    log = open(END_LOG, "w", encoding="utf-8")

    def note(**what):
        log.write(json.dumps(dict(t=round(time.monotonic() - start, 2), **what), ensure_ascii=False) + "\n")
        log.flush()

    def gone():
        app_ = claude_app(Atspi_)
        return app_ is not None and first_button(app_, END, on_screen=False) is None

    app = claude_app(Atspi_)
    b = first_button(app, END, on_screen=False) if app else None
    note(found=b is not None)
    if b is not None:
        pressed = press(b)
        note(pressed=pressed)
        # The app takes the button away only once the call is torn down, 2-3 s later.
        if pressed:
            return True
        for _ in range(10):
            if gone():
                note(gone=True)
                return True
            time.sleep(0.1)
    # The call's own session, as the follower wrote it down (the newest transcript in the folder
    # may be the next call's, made ahead).
    try:
        with open(CALL_FILE, encoding="utf-8") as f:
            cli = json.load(f).get("session") or ""
    except (OSError, ValueError):
        cli = ""
    session = local_id(cli) if cli else None
    note(fallback=session)
    if session:
        open_url("claude://code/continue?session=%s&source=claudbar" % session)
    end = time.monotonic() + 4
    while time.monotonic() < end:
        app = claude_app(Atspi_)
        b = first_button(app, END, on_screen=False) if app else None
        if b is not None:
            press(b)
        time.sleep(0.3)
        if gone():
            note(gone=True)
            return True
    note(gave_up=True)
    return False


Atspi_ = None


CLAUDE_WINDOW = 'w.normalWindow && (w.desktopFileName === "com.anthropic.Claude" || w.resourceClass === "com.anthropic.Claude")'
# Before a call or making its session: Claude's window goes below the other windows (unless it is
# the one in use), so the app showing it for a link stays unseen, and a minimized one comes back
# there (a minimized window renders no page, so a call could neither start nor last in it).
SHOW_CLAUDE = """const prev = workspace.activeWindow;
const claude = w => %s;
for (const w of workspace.windowList())
    if (claude(w)) {
        if (w !== prev) w.keepBelow = true;
        if (w.minimized) w.minimized = false;
    }
// While this script stays loaded (the call starting), the app taking the focus for its window
// gives it straight back to the window in use.
if (prev && !claude(prev))
    workspace.windowActivated.connect(w => { if (w && claude(w) && w.keepBelow) workspace.activeWindow = prev; });
""" % CLAUDE_WINDOW.replace("w.normalWindow", "w && w.normalWindow")
# During a call: the window stays below the others until you bring it up yourself (a click on it,
# or in the task manager), which takes it out of keep-below.
RELEASE_CLAUDE = """const claude = w => %s;
workspace.windowActivated.connect(w => { if (claude(w) && w.keepBelow) { w.keepBelow = false; workspace.activeWindow = w; } });
""" % CLAUDE_WINDOW.replace("w.normalWindow", "w && w.normalWindow")
# Ready for the next call: a minimized Claude window renders nothing and takes ~1 s to wake, so
# it waits below the other windows instead (unseen while they cover it), unless it is in use or
# the desktop is being shown.
READY_CLAUDE = """if (!workspace.showingDesktop)
    for (const w of workspace.windowList())
        if (%s && w !== workspace.activeWindow) {
            w.keepBelow = true;
            if (w.minimized) w.minimized = false;
        }
""" % CLAUDE_WINDOW
# After it: back among the other windows, and minimized again when it was (MINIMIZE).
HIDE_CLAUDE = """for (const w of workspace.windowList())
    if (%s) {
        w.keepBelow = false;
        if (MINIMIZE && w !== workspace.activeWindow) w.minimized = true;
    }
""" % CLAUDE_WINDOW


def kwin_call(path, iface, method, signature=None, args=None):
    """KWin over D-Bus in this process (a gdbus process per call took ~10 ms each)."""
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = bus.call_sync("org.kde.KWin", path, iface, method,
                              GLib.Variant(signature, args) if signature else None, None, 0, 2000, None)
        return reply.unpack() if reply is not None else ()
    except Exception:
        return ()


def kwin_unload(name):
    kwin_call("/Scripting", "org.kde.kwin.Scripting", "unloadScript", "(s)", (name,))


def kwin(script, name="claudbar-window", keep=False):
    """Runs a short KWin script; unloaded at once unless keep (then kwin_unload(name))."""
    path = os.path.expanduser("~/.cache/claudbar/%s.js" % name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(script)
    kwin_unload(name)
    number = (kwin_call("/Scripting", "org.kde.kwin.Scripting", "loadScript", "(ss)", (path, name)) or (-1,))[0]
    if isinstance(number, int) and number >= 0:
        kwin_call("/Scripting/Script%d" % number, "org.kde.kwin.Script", "run")
    if not keep:
        kwin_unload(name)


def show_claude():
    """Claude's window below the others, back from minimized; the focus guard stays loaded until
    kwin_unload("claudbar-guard")."""
    kwin(SHOW_CLAUDE, "claudbar-guard", keep=True)


def ready_claude():
    """Claude's window below the others and not minimized; bringing it up yourself still works."""
    kwin_unload("claudbar-guard")
    kwin(READY_CLAUDE)
    kwin(RELEASE_CLAUDE, "claudbar-release", keep=True)


def hide_claude(minimize):
    kwin_unload("claudbar-guard")
    kwin_unload("claudbar-release")
    kwin(HIDE_CLAUDE.replace("MINIMIZE", "true" if minimize else "false"))


def remember(folder, prompt, session="", back=""):
    """For the Claudbar mod (sessions in this folder file themselves under this sidebar section)
    and the follower (the call's session, whose transcript it reads; the starting message is no
    talk)."""
    os.makedirs(os.path.dirname(VOICE_FILE), exist_ok=True)
    with open(VOICE_FILE, "w", encoding="utf-8") as f:
        json.dump({"folder": folder, "section": os.path.basename(folder), "prompt": prompt, "session": session,
                   "back": back, "started": time.time()}, f, ensure_ascii=False)


def fresh(prompt):
    """The starting message with the time of now (the widget writes it as dd.MM HH:mm)."""
    return re.sub(r"\d\d\.\d\d \d\d:\d\d", time.strftime("%d.%m %H:%M"), prompt, count=1)


def session_file(local):
    for name, text in sessions():
        if name == local:
            try:
                return json.loads(text)
            except ValueError:
                return None
    return None


CURRENT_FILE = os.path.expanduser("~/.cache/claudbar/voice-current.json")


# Past this much context a voice conversation starts anew: the model reads the whole context at every
# step, so a long one makes every answer slower (285k tokens took seconds even for "ok").
# A new session already carries ~65k (instructions and tools), so the limit leaves room above that.
CONTEXT_LIMIT = int(os.environ.get("CLAUDBAR_VOICE_CONTEXT", "130000"))


def context_size(folder, cli):
    """Tokens the session's last request carried (its transcript's last usage), or 0."""
    where = os.path.join(os.path.expanduser("~/.claude/projects"), re.sub(r"[^A-Za-z0-9]", "-", folder))
    path = os.path.join(where, cli + ".jsonl")
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 400_000))
            tail = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return 0
    for line in reversed(tail):
        if '"usage"' not in line:
            continue
        try:
            usage = json.loads(line)["message"]["usage"]
        except (ValueError, KeyError, TypeError):
            continue
        return sum(usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    return 0


def current_session(folder):
    """The one voice conversation every call goes back to: the session the last call was in,
    while the app still has it (not archived or deleted) and its context is still short (a long one
    starts anew, see CONTEXT_LIMIT). (cli id, app id, title) or None."""
    try:
        with open(CURRENT_FILE, encoding="utf-8") as f:
            current = json.load(f)
    except (OSError, ValueError):
        return None
    cli, local = current.get("cli", ""), current.get("local", "")
    record = session_file(local) if current.get("folder") == folder and local else None
    if not record or record.get("isArchived") or record.get("cliSessionId") != cli:
        return None
    if context_size(folder, cli) > CONTEXT_LIMIT:
        return None
    return cli, local, (record.get("title") or "").strip()


def keep_current(folder, cli):
    local = local_id(cli) if cli else None
    if local:
        with open(CURRENT_FILE, "w", encoding="utf-8") as f:
            json.dump({"folder": folder, "cli": cli, "local": local}, f)


def open_in_window(local, title):
    """The Talk button of a window that shows this session: a pop-out window with its title, or
    the main one when the app shows it there."""
    if not title:
        return None
    app = claude_app(Atspi_)
    if app is None:
        return None
    main_shows = shown() == local
    for index in range(app.get_child_count()):
        frame = app.get_child_at_index(index)
        for n in nodes_from_end(frame):
            if is_button(n) and TALK.match(n.get_name() or "") and showing(n):
                if document_of(n).startswith(title) and (index > 0 or main_shows):
                    return n
                break
    return None


WARM_FILE = os.path.expanduser("~/.cache/claudbar/voice-warm.json")


def warm(folder):
    """The pointer is on the tile: the call's page gets ready before the click. Claude's window
    comes back below the others (with the focus guard) and shows the voice conversation, so a
    click only has to press Talk to Claude. cool() undoes it when no click comes."""
    back = shown()
    show_claude()
    current = current_session(folder)
    with open(WARM_FILE, "w", encoding="utf-8") as f:
        json.dump({"back": back, "local": current[1] if current else ""}, f)
    if current and back != current[1]:
        open_url("claude://code/continue?session=%s&source=claudbar" % current[1])
        # The app takes the focus for its window a moment after the link: the guard stays that long.
        time.sleep(0.8)
    # Then you bringing Claude up yourself (in Claudbar or the task manager) works as usual.
    kwin_unload("claudbar-guard")
    kwin(RELEASE_CLAUDE, "claudbar-release", keep=True)


def cool(minimize):
    """No click after warm(): the window shows again the session it showed, and goes back."""
    try:
        with open(WARM_FILE, encoding="utf-8") as f:
            state = json.load(f)
        os.remove(WARM_FILE)
    except (OSError, ValueError):
        state = {}
    back, local = state.get("back"), state.get("local")
    if back and local and back != local and shown() == local:
        open_url("claude://code/continue?session=%s&source=claudbar" % back)
        time.sleep(0.3)
    kwin_unload("claudbar-guard")
    if minimize:
        hide_claude(True)
    else:
        ready_claude()


def start_voice(folder, prompt, new=False):
    try:
        os.remove(WARM_FILE)  # a warm-up the click now uses
    except OSError:
        pass
    called = False
    back = shown()
    try:
        called = start_voice_(folder, prompt, new, back)
        if called:
            go_back(back)
        return called
    finally:
        kwin_unload("claudbar-guard")
        if called:
            kwin(RELEASE_CLAUDE, "claudbar-release", keep=True)


def go_back(back):
    """The call is on: the main window shows again the session it showed before (the app keeps the
    call going in its call bar), so starting a call never takes you away from where you were."""
    try:
        with open(VOICE_FILE, encoding="utf-8") as f:
            session = json.load(f).get("session") or ""
    except (OSError, ValueError):
        session = ""
    voice_local = local_id(session) if session else ""
    if not back or back == voice_local:
        return
    time.sleep(0.6)  # the call connects first
    if shown() == back:
        return
    open_url("claude://code/continue?session=%s&source=claudbar" % back)
    time.sleep(0.8)  # the app takes the focus a moment after a link: the guard is still on
    # Should the app end the call when its page goes (older versions did), the call comes back.
    app = claude_app(Atspi_)
    if app is not None and first_button(app, END, on_screen=False) is None:
        with open(os.path.expanduser("~/.cache/claudbar/voice-start.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"back": back, "ended_the_call": True}) + "\n")
        open_url("claude://code/continue?session=%s&source=claudbar" % voice_local)
        call("", {}, wait=8.0, focus=voice_local)


def start_voice_(folder, prompt, new=False, back=""):
    """The call: back in the one voice conversation (it opens and Talk to Claude is pressed), or
    in a new one (with new, or when there is none yet), which becomes the one. A new session is
    made with a starting message first: the app writes a call's words to the session's transcript
    only once it exists."""
    show_claude()
    current = None if new else current_session(folder)
    if current:
        cli, local, title = current
        remember(folder, "", cli, back=back)
        # The conversation open in a window already (its own pop-out window, or the main one
        # showing it): its button straight away, no link, so the main window stays as it is.
        talk = open_in_window(local, title)
        if talk is not None and press(talk):
            return True
        open_url("claude://code/continue?session=%s&source=claudbar" % local)
        if call("", {}, wait=8.0, title=title, focus=local):
            return True
    app = claude_app(Atspi_)
    before = talk_buttons(app) if app else {}
    if not prompt:
        remember(folder, "", back=back)
        open_url("claude://code/new?folder=%s&source=claudbar" % urllib.parse.quote(folder, safe=""))
        return call(folder, before)
    prompt = fresh(prompt)
    remember(folder, prompt, back=back)
    open_url("claude://code/new?folder=%s&q=%s&source=claudbar" % (urllib.parse.quote(folder, safe=""), urllib.parse.quote(prompt, safe="")))
    MADE[0] = None
    called = call(folder, before, wait=30.0, prompt=prompt)
    if MADE[0]:
        cli = os.path.basename(MADE[0])[:-len(".jsonl")]
        remember(folder, prompt, cli, back=back)
        keep_current(folder, cli)
    return called


def main():
    global Atspi_
    if sys.argv[1:2] == ["--follow"]:
        Atspi_ = atspi()
        rest = [a for a in sys.argv[2:] if a != "--debug"]
        if Atspi_:
            follow(os.path.abspath(os.path.expanduser(rest[0])) if rest else "")
        return
    if sys.argv[1:2] == ["--wait"]:
        # For the widget during a call: waits (up to 20 s) until the call file changes from the
        # version it has, then prints it; the widget starts the next wait at once. No polling of
        # the folder by Plasma, and a line is on screen as soon as the follower writes it.
        have = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 0
        end = time.monotonic() + 20
        while time.monotonic() < end:
            try:
                stamp = os.stat(CALL_FILE).st_mtime_ns
            except OSError:
                stamp = 0
            if stamp and stamp != have:
                try:
                    with open(CALL_FILE, encoding="utf-8") as f:
                        text = f.read()
                    json.loads(text)
                    print(stamp)
                    print(text)
                    return
                except (OSError, ValueError):
                    pass
            time.sleep(0.01)
        print(have)
        return
    if sys.argv[1:2] == ["--warm"]:
        folder = os.path.abspath(os.path.expanduser(sys.argv[2])) if len(sys.argv) > 2 else ""
        if folder:
            warm(folder)
        return
    if sys.argv[1:2] == ["--cool"]:
        cool("--minimize" in sys.argv[2:])
        return
    if sys.argv[1:2] == ["--back"]:
        # You came to Claude during a call: its window shows again the session it showed before
        # the call (the call goes on in the app's call bar).
        try:
            with open(VOICE_FILE, encoding="utf-8") as f:
                back = json.load(f).get("back") or ""
        except (OSError, ValueError):
            back = ""
        if back and shown() != back:
            open_url("claude://code/continue?session=%s&source=claudbar" % back)
        return
    if sys.argv[1:2] == ["--ready"]:
        ready_claude()
        return
    if sys.argv[1:2] == ["--hide-claude"]:
        hide_claude("--minimize" in sys.argv[2:])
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
        prompt = sys.argv[sys.argv.index("--prompt") + 1] if "--prompt" in sys.argv[3:-1] else ""
        if sys.argv[1] == "--new":
            open_url("claude://code/new?folder=%s&source=claudbar" % urllib.parse.quote(folder, safe=""))
            return
        Atspi_ = atspi()
        if Atspi_ is None:
            print("no-call")
            return
        if "--dry" in sys.argv[3:]:
            app = claude_app(Atspi_)
            before = talk_buttons(app) if app else {}
            print("before:", {k: doc for k, (n, doc) in before.items()}, "current:", current_session(folder))
            call(folder, {}, wait=2, dry=True)
            return
        sys.stdout.flush()
        print("called" if start_voice(folder, prompt, new="--fresh" in sys.argv[3:]) else "no-call")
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
