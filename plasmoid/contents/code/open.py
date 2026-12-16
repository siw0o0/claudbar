#!/usr/bin/env python3
"""Open a Claude Code session's chat in the Claude desktop app.

Usage: open.py <CLI session id> [--unless-shown]
       open.py --new <folder>
       open.py --voice <folder> [--prompt <first message>]
       open.py --prepare <folder> --prompt <first message>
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


def call(folder, before, wait=25.0, dry=False, prompt="", talk=True, title=""):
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
            found = talk_buttons(app)
            if title:
                # The session's page, known by its title: no need to tell it from the one before.
                new = [n for n, doc in found.values() if doc.startswith(title)]
            else:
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


def last_words(path, since="", skip=""):
    """What you and Claude said last in the call. The app writes every utterance of a call to the
    session's transcript as it is said (system entries, subtype voice_call_talk: "User (voice): ..."
    and "Claude (voice): ..."). Without those (an older app), the last prompt the call passed on
    and Claude's last reply in the session. Only what was said from `since` on (an ISO time in UTC)
    counts: a call that goes back to an older conversation starts with an empty bubble."""
    you = claude = ""
    you_at = claude_at = ""
    said = {"User": ("", ""), "Claude": ("", "")}
    talk = []
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            start = max(0, f.tell() - 400000)
            f.seek(start)
            # Read from the middle of the file, the first line is cut: it is left out.
            tail = f.read().decode("utf-8", "replace").splitlines()[1 if start else 0:]
    except OSError:
        return "", "", "", []
    for line in tail:
        try:
            o = json.loads(line)
        except ValueError:
            continue
        kind = o.get("type")
        if kind == "system" and o.get("subtype") == "voice_call_talk":
            m = VOICE_LINE.search(o.get("content") or "")
            if m:
                at = (o.get("origin") or {}).get("saidAt") or o.get("timestamp") or ""
                if at >= since:
                    text = o["content"][m.end():].strip()
                    talk.append(("you" if m.group(1) == "User" else "claude", plain(text), at))
                    if at >= said[m.group(1)][1]:
                        said[m.group(1)] = (text, at)
            continue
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
    if said["User"][0] or said["Claude"][0]:
        (you, you_at), (claude, claude_at) = said["User"], said["Claude"]
    else:
        # The message the widget sent to make the session, and the reply to it, are no talk.
        if skip and you.startswith(skip):
            you = claude = ""
        if you_at < since:
            you = ""
        if claude_at < since:
            claude = ""
    # A reply older than the last thing you said belongs to the question before: Claude is on it.
    if you_at and claude_at and claude_at < you_at:
        claude = claude_at = ""
    talk.sort(key=lambda t: t[2])
    return plain(you), plain(claude), claude_at, talk[-80:]


def latest(text, size=320):
    """The newest part of a long text, cut at a word: the bubble follows what is being written."""
    if len(text) <= size:
        return text
    cut = text[-size:]
    return "…" + cut[cut.find(" ") + 1:] if " " in cut else "…" + cut


class Words:
    """last_words of the call's transcript, read again only when the file changed."""

    def __init__(self, skip="", session=""):
        self.key = None
        self.value = ("", "", "", [])
        self.skip = skip
        self.session = session

    def read(self, folder, since):
        newest = transcript(folder)
        # The call's own session when the starter named it (another may be newer: one made ahead).
        path = os.path.join(os.path.dirname(newest), self.session + ".jsonl") if newest and self.session else newest
        try:
            stat = os.stat(path) if path else None
        except OSError:
            stat = None
        if stat is None or stat.st_mtime < since - 5:
            return "", "", "", []
        key = (path, stat.st_mtime_ns, stat.st_size)
        if key != self.key:
            began = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(since - 5))
            self.key, self.value = key, last_words(path, began, self.skip)
        return self.value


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
    words = Words(first, voice.get("session") or "")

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
                recording = claude_audio()[0]
                if recording:
                    recorded_at = now
                if was and not recording:
                    checked_at = -10.0
            if now - checked_at >= 0.5:
                checked_at = now
                app = claude_app(Atspi_)
                # Only a button on screen: the window keeps the page of a call that ended (its
                # page went out of view) with the button hidden in it.
                end_button = next(buttons(app, END), None) if app else None
                muted = False
                if end_button is not None:
                    doc = end_button
                    while doc is not None and doc.get_role() != Atspi_.Role.DOCUMENT_WEB:
                        doc = doc.get_parent()
                    names = [t for role, t in (lines_of(doc) if doc is not None else []) if role == "button"]
                    muted = any(re.match(r"^turn on microphone$", t, re.I) for t in names)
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
                time.sleep(0.02)
                continue
            you, claude, claude_at, talk = words.read(folder, started_at)
            path = words.key[0] if words.key else None
            session = os.path.basename(path)[:-len(".jsonl")] if path else ""
            # The whole conversation of this call for the bubble (it scrolls), and when Claude began
            # its last reply: the widget reveals it at the pace of speech (it is written at once).
            current = {"active": True, "state": state, "you": latest(you, 200), "claude": claude[:4000],
                       "claude_at": millis(claude_at), "session": session,
                       "talk": [[who, text[:4000], millis(at)] for who, text, at in talk]}
            # Rewritten at least every 10 s: the panel takes a silent file for a call that is over.
            if current != last or now - written > 10:
                write_call(dict(current))
                if current != last:
                    note(write={k: current[k] for k in ("state", "you", "claude")}, lines=len(current["talk"]))
                last, written = current, now
        except Exception as error:  # a node gone mid-read, a file mid-write: try again
            note(error=repr(error))
        time.sleep(0.02)
    note(end=True)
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
        return app_ is not None and next(buttons(app_, END, on_screen=False), None) is None

    app = claude_app(Atspi_)
    b = next(buttons(app, END, on_screen=False), None) if app else None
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
        b = next(buttons(app, END, on_screen=False), None) if app else None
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
SHOW_CLAUDE = """for (const w of workspace.windowList())
    if (%s) {
        if (w !== workspace.activeWindow) w.keepBelow = true;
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


def kwin(script):
    """Runs a short KWin script over D-Bus (load, run, unload)."""
    path = os.path.expanduser("~/.cache/claudbar/kwin-claude.js")
    with open(path, "w", encoding="utf-8") as f:
        f.write(script)
    bus = ["gdbus", "call", "--session", "--dest", "org.kde.KWin"]
    try:
        subprocess.run(bus + ["--object-path", "/Scripting", "--method", "org.kde.kwin.Scripting.unloadScript", "claudbar-window"], capture_output=True, timeout=3)
        out = subprocess.run(bus + ["--object-path", "/Scripting", "--method", "org.kde.kwin.Scripting.loadScript", path, "claudbar-window"],
                             capture_output=True, timeout=3, text=True).stdout
        number = re.search(r"-?\d+", out or "")
        if number and int(number.group()) >= 0:
            subprocess.run(bus + ["--object-path", "/Scripting/Script%s" % number.group(), "--method", "org.kde.kwin.Script.run"], capture_output=True, timeout=3)
        subprocess.run(bus + ["--object-path", "/Scripting", "--method", "org.kde.kwin.Scripting.unloadScript", "claudbar-window"], capture_output=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        pass


def show_claude():
    kwin(SHOW_CLAUDE)


def hide_claude(minimize):
    kwin(HIDE_CLAUDE.replace("MINIMIZE", "true" if minimize else "false"))


READY_FILE = os.path.expanduser("~/.cache/claudbar/voice-ready.json")
# For the widget: which session waits as the next call's, so its list leaves it out.
READY_MARK = os.path.expanduser("~/.cache/claudbar/sessions/voice-ready.json")


def remember(folder, prompt, session=""):
    """For the Claudbar mod (sessions in this folder file themselves under this sidebar section)
    and the follower (the call's session, whose transcript it reads; the starting message is no
    talk)."""
    os.makedirs(os.path.dirname(VOICE_FILE), exist_ok=True)
    with open(VOICE_FILE, "w", encoding="utf-8") as f:
        json.dump({"folder": folder, "section": os.path.basename(folder), "prompt": prompt, "session": session}, f, ensure_ascii=False)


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


def ready_session(folder):
    """The session made ahead for the next call, while it is still unused: (cli id, app id, its
    starting message); None without one."""
    try:
        with open(READY_FILE, encoding="utf-8") as f:
            ready = json.load(f)
    except (OSError, ValueError):
        return None
    cli, local = ready.get("cli", ""), ready.get("local", "")
    record = session_file(local) if ready.get("folder") == folder and local else None
    if not record or record.get("isArchived") or record.get("cliSessionId") != cli:
        return None
    path = os.path.join(os.path.dirname(transcript(folder) or ""), cli + ".jsonl")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            if "voice_call_talk" in f.read():
                return None  # a call has used it
    except OSError:
        return None
    return cli, local, ready.get("prompt", "")


def forget_ready():
    for path in (READY_FILE, READY_MARK):
        try:
            os.remove(path)
        except OSError:
            pass


def prepare(folder, prompt):
    """Makes the next call's session ahead (the starting message sent and answered), then shows
    again the session the window showed before. The window shows the new one for the ~2 s it
    takes."""
    if not prompt or ready_session(folder):
        return bool(ready_session(folder))
    show_claude()
    back = shown()
    app = claude_app(Atspi_)
    if app is None:
        return False
    before = talk_buttons(app)
    prompt = fresh(prompt)
    open_url("claude://code/new?folder=%s&q=%s&source=claudbar" % (urllib.parse.quote(folder, safe=""), urllib.parse.quote(prompt, safe="")))
    MADE[0] = None
    made = call(folder, before, wait=30.0, prompt=prompt, talk=False)
    path = MADE[0] if made else None
    cli = os.path.basename(path)[:-len(".jsonl")] if path else ""
    local = local_id(cli) if cli else None
    if local:
        with open(READY_FILE, "w", encoding="utf-8") as f:
            json.dump({"folder": folder, "cli": cli, "local": local, "prompt": prompt, "at": int(time.time())}, f, ensure_ascii=False)
        with open(READY_MARK, "w", encoding="utf-8") as f:
            json.dump({"voice_ready": True, "id": cli}, f)
    if back and back != local:
        open_url("claude://code/continue?session=%s&source=claudbar" % back)
    return bool(local)


def start_voice(folder, prompt):
    """The call: in the session made ahead when there is one (it opens and Talk to Claude is
    pressed), else in a new one made now (the starting message first)."""
    show_claude()
    ready = ready_session(folder)
    if ready:
        cli, local, first = ready
        remember(folder, first, cli)
        record = session_file(local) or {}
        title = (record.get("title") or "").strip()
        open_url("claude://code/continue?session=%s&source=claudbar" % local)
        if title and call("", {}, wait=8.0, title=title):
            forget_ready()
            return True
    app = claude_app(Atspi_)
    before = talk_buttons(app) if app else {}
    if not prompt:
        remember(folder, "")
        open_url("claude://code/new?folder=%s&source=claudbar" % urllib.parse.quote(folder, safe=""))
        return call(folder, before)
    prompt = fresh(prompt)
    remember(folder, prompt)
    open_url("claude://code/new?folder=%s&q=%s&source=claudbar" % (urllib.parse.quote(folder, safe=""), urllib.parse.quote(prompt, safe="")))
    MADE[0] = None
    called = call(folder, before, wait=30.0, prompt=prompt)
    if MADE[0]:
        remember(folder, prompt, os.path.basename(MADE[0])[:-len(".jsonl")])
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
    if sys.argv[1:2] == ["--hide-claude"]:
        hide_claude("--minimize" in sys.argv[2:])
        return
    if sys.argv[1:2] == ["--end"]:
        Atspi_ = atspi()
        rest = sys.argv[2:]
        print("ended" if Atspi_ and end_call(os.path.abspath(os.path.expanduser(rest[0])) if rest else "") else "")
        return
    if sys.argv[1:2] in (["--new"], ["--voice"], ["--prepare"]):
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
        if sys.argv[1] == "--prepare":
            print("ready" if prepare(folder, prompt) else "")
            return
        if "--dry" in sys.argv[3:]:
            app = claude_app(Atspi_)
            before = talk_buttons(app) if app else {}
            print("before:", {k: doc for k, (n, doc) in before.items()}, "ready:", ready_session(folder))
            call(folder, {}, wait=2, dry=True)
            return
        sys.stdout.flush()
        print("called" if start_voice(folder, prompt) else "no-call")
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
