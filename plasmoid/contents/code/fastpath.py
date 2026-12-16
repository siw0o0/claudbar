"""Quick commands of a voice call, done at once by the widget instead of by the model.

The model takes a few seconds for anything; "pause", "louder" or "open Tidal" need none of its
thinking. The widget reads each thing you say from the session's transcript ~0.1 s after you
stop, and when the WHOLE sentence is one of these short commands it does it right away:

  media     pauza / graj / następna / poprzednia     (MPRIS: Tidal first, else any player)
  volume    głośniej / ciszej / wycisz / włącz dźwięk (PipeWire's default output, 10% steps)
  apps      otwórz|odpal|uruchom <app>               (its desktop file, started outside any sandbox)
  windows   pokaż|przełącz na <window>               (KWin: un-minimized and brought forward)

Longer sentences are left to the model. The voice folder's instructions tell the model that these
are done already, so it answers "Zrobione." and does not do them a second time.
"""
import os
import re
import subprocess

APP_DIRS = ["~/.local/share/applications", "/usr/local/share/applications", "/usr/share/applications",
            "/var/lib/flatpak/exports/share/applications", "~/.local/share/flatpak/exports/share/applications",
            "/var/lib/snapd/desktop/applications"]

# Polish names that differ from the app's own (forms in the accusative, as said after "otwórz").
ALIASES = {"terminal": "konsole", "konsolę": "konsole", "konsola": "konsole", "pliki": "dolphin",
           "menedżer plików": "dolphin", "przeglądarkę": "firefox", "przeglądarka": "firefox",
           "ustawienia": "systemsettings", "kalkulator": "kcalc"}
LINKS = {"messengera": "https://www.messenger.com/", "messenger": "https://www.messenger.com/",
         "youtube": "https://www.youtube.com/", "youtube'a": "https://www.youtube.com/",
         "gmaila": "https://mail.google.com/", "gmail": "https://mail.google.com/"}

MEDIA = [
    (re.compile(r"^(pauza|zatrzymaj|wstrzymaj|stop|zastopuj)( (muzykę|piosenkę|utwór|to|granie))?$"), ("media", "Pause")),
    (re.compile(r"^(graj|wznów|odtwarzaj|play|puść muzykę|włącz muzykę|graj dalej)$"), ("media", "Play")),
    (re.compile(r"^((puść |włącz )?(następn[aąy]|kolejn[aąy])( (piosenk[aęą]|utwór|kawałek))?|pomiń|skip|next)$"), ("media", "Next")),
    (re.compile(r"^((puść |włącz )?(poprzedni[aąe]?)( (piosenk[aęą]|utwór|kawałek))?|cofnij piosenkę)$"), ("media", "Previous")),
    (re.compile(r"^(głośniej|podgłoś|pogłośnij|zrób głośniej)$"), ("volume", "10%+")),
    (re.compile(r"^(ciszej|przycisz|ścisz|zrób ciszej)$"), ("volume", "10%-")),
    (re.compile(r"^(wycisz|wycisz dźwięk|wycisz muzykę)$"), ("mute", "1")),
    (re.compile(r"^(włącz dźwięk|odcisz|przywróć dźwięk)$"), ("mute", "0")),
]
OPEN = re.compile(r"^(otwórz|odpal|uruchom|włącz) (.{2,30})$")
FOCUS = re.compile(r"^(pokaż|przełącz na|przejdź do) (.{2,30})$")


def words(text):
    """The sentence as matched: lower case, no punctuation, single spaces."""
    text = re.sub(r"[.,!?;:„”\"]", " ", text.lower())
    return re.sub(r"\s+", " ", text).strip()


def apps():
    """{desktop id: name} of the apps one can start."""
    found = {}
    for folder in APP_DIRS:
        folder = os.path.expanduser(folder)
        if not os.path.isdir(folder):
            continue
        for entry in sorted(os.listdir(folder)):
            if not entry.endswith(".desktop") or entry[:-8] in found:
                continue
            name, hidden = entry[:-8], False
            try:
                with open(os.path.join(folder, entry), encoding="utf-8", errors="replace") as f:
                    main = False
                    for line in f:
                        line = line.strip()
                        if line.startswith("["):
                            main = line == "[Desktop Entry]"
                        elif main and line.startswith("Name="):
                            name = line[5:]
                        elif main and line in ("NoDisplay=true", "Hidden=true"):
                            hidden = True
            except OSError:
                continue
            if not hidden:
                found[entry[:-8]] = name
    return found


def stems(word):
    """The word and its likely base forms: Polish accusative endings off (Tidala -> tidal)."""
    out = [word]
    for ending in ("a", "u", "ę", "e", "y"):
        if word.endswith(ending) and len(word) > 3:
            out.append(word[: -len(ending)])
    # Polish spelling of foreign names: firefoks -> firefox.
    out += [w.replace("ks", "x") for w in out if "ks" in w]
    return out


def find_app(name):
    name = ALIASES.get(name, name)
    known = apps()
    for stem in stems(name):
        hits = [i for i in known if stem in i.lower() or stem in known[i].lower()]
        if hits:
            return min(hits, key=lambda i: (len(known[i]), i))
    return None


def match(text):
    """(kind, what) for a sentence that is wholly a quick command, else None."""
    said = words(text)
    if not said or len(said.split()) > 5:
        return None
    for pattern, action in MEDIA:
        if pattern.match(said):
            return action
    m = OPEN.match(said)
    if m:
        target = m.group(2)
        if target in LINKS:
            return ("link", LINKS[target])
        app = find_app(target)
        return ("app", app) if app else None
    m = FOCUS.match(said)
    if m:
        return ("focus", stems(m.group(2)))
    return None


def players():
    """MPRIS players on the session bus, Tidal first."""
    from gi.repository import Gio
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    names = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames",
                          None, None, 0, 1000, None).unpack()[0]
    mpris = [n for n in names if n.startswith("org.mpris.MediaPlayer2.")]
    return bus, sorted(mpris, key=lambda n: (0 if "tidal" in n.lower() else 1, n))


def outside(*command):
    """Started as a user service: out of this process's tree (and of any sandbox around it)."""
    subprocess.Popen(["systemd-run", "--user", "--collect", "--quiet", "--"] + list(command),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def run(action, kwin=None):
    """Does it; kwin(script) runs a KWin script (for focus)."""
    kind, what = action
    if kind == "media":
        bus, found = players()
        if found:
            bus.call_sync(found[0], "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player", what,
                          None, None, 0, 1000, None)
    elif kind == "volume":
        subprocess.run(["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", what], timeout=3)
    elif kind == "mute":
        subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", what], timeout=3)
    elif kind == "app":
        outside("gtk-launch", what)
    elif kind == "link":
        outside("xdg-open", what)
    elif kind == "focus" and kwin:
        import json
        kwin(FOCUS_SCRIPT % json.dumps(what))


FOCUS_SCRIPT = """
const words = %s;
let best = null;
for (const w of workspace.windowList()) if (w.normalWindow && !w.skipTaskbar) {
    const where = ((w.caption || "") + " " + (w.resourceClass || "")).toLowerCase();
    if (words.some(word => where.includes(word))) best = w;
}
if (best) { best.minimized = false; workspace.activeWindow = best; }
"""
