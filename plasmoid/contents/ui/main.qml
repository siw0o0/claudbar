import QtQuick
import QtQuick.Layouts
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.components as PlasmaComponents3
import org.kde.plasma.plasma5support as P5Support
import org.kde.kirigami as Kirigami
import org.kde.plasma.workspace.dbus as DBus
import org.kde.taskmanager as TaskManager
import org.kde.notification
import QtCore
import Qt.labs.folderlistmodel
import "tr.js" as T

PlasmoidItem {
    id: root
    // No process polling: Claude is detected by its tray icon (D-Bus), and the state files the
    // claudbar mod writes are read only when their modification times change.
    readonly property string home: StandardPaths.writableLocation(StandardPaths.HomeLocation).toString().replace("file://", "")
    readonly property string dir: home + "/.cache/claudbar"
    property string trayService: ""
    property var files: []
    property var usage: null
    property real now: Date.now()
    // The desktop app keeps a spare process ready for the next conversation, in a folder named spare-*.
    function isSpare(s) { return (s.project || "").indexOf("spare-") === 0; }
    // One that never got a prompt is not a conversation, and the app may discard it without an end event.
    function isUnused(s) { return isSpare(s) && s.state === "idle" && !s.title && !s.cost; }
    // The mod rewrites a busy session's file every minute; one that went quiet lost its process
    // without an end event (a crash, a kill). Files from before the heartbeat have no such field.
    function isGone(s) { return s.state !== "idle" && s.beat !== undefined && now - s.beat > 180000; }
    // A question at the end of a turn that was read in the app (see markRead) stops standing out:
    // it shows as finished until the session does something again. Approvals and question
    // dialogs keep waiting, since the session cannot go on without them.
    readonly property var readAt: { try { return JSON.parse(Plasmoid.configuration.readAt); } catch (e) { return {}; } }
    function isQuestion(s) { return s.state === "waiting" && !s.tool; }
    function isRead(s) { return isQuestion(s) && (readAt[s.id] || 0) >= s.since; }
    readonly property var marked: files.map(s => isRead(s) ? Object.assign({}, s, { state: "idle", read: true }) : s)
    readonly property var alive: marked.filter(s => s.state !== "ended" && now - s.at < 86400000 && !isUnused(s) && !isGone(s))
    // Terminal sessions have no tray icon: working or waiting is enough for them.
    readonly property bool running: tray.registered || alive.some(s => s.state !== "idle" && now - (s.beat || s.at) < 600000)
    readonly property var order: ({ waiting: 0, failed: 1, working: 2, pending: 3, idle: 4 })
    // Clearing the list hides the sessions finished by then. Those still going stay, and with none
    // of them the latest finished one does; a cleared session comes back when it does something.
    readonly property real clearedAt: Number(Plasmoid.configuration.clearedAt) || 0
    readonly property var sessions: {
        if (!running) return [];
        var all = alive.slice().sort((a, b) => (order[a.state] - order[b.state]) || (b.at - a.at));
        var kept = all.filter(s => s.state !== "idle" || s.since > clearedAt);
        return kept.length ? kept : all.slice(0, 1);
    }
    readonly property bool canClear: sessions.filter(s => s.state === "idle").length > (sessions.some(s => s.state !== "idle") ? 0 : 1)
    function clear() { Plasmoid.configuration.clearedAt = String(Date.now()); }
    // A session pinned in the list; otherwise the most urgent one (waiting, work, latest).
    property string picked: ""
    readonly property var lead: sessions.find(s => s.id === picked) || (sessions.length ? sessions[0] : null)
    // Dots: working and waiting always, finished ones for 5 minutes, the latest finished one stays.
    readonly property var lastDone: sessions.reduce((best, s) => s.state === "idle" && (!best || s.since > best.since) ? s : best, null)
    readonly property var shown: sessions.filter(s => s.state !== "idle" || now - s.since < 300000 || s === lastDone || s === lead)
    // Popup list: active in the last 10 minutes, but never fewer than 3 (filled with the most recent).
    readonly property var listed: {
        var recent = sessions.filter(s => now - s.at < 600000);
        if (recent.length >= 3) return recent;
        var fill = sessions.filter(s => recent.indexOf(s) < 0).sort((a, b) => b.at - a.at).slice(0, 3 - recent.length);
        return sessions.filter(s => recent.indexOf(s) >= 0 || fill.indexOf(s) >= 0);
    }
    // The bar has room for a handful of dots: the most urgent ones, and always the current session's.
    readonly property var dots: {
        var top = shown.slice(0, 6);
        if (lead && shown.indexOf(lead) >= 6) top[5] = lead;
        return top;
    }
    function pick(id) { picked = picked === id ? "" : id; }
    readonly property var limits: usage ? usage.limits : []
    readonly property bool showCost: Plasmoid.configuration.showCost
    // A laptop's screen has no room for the bars: the panel goes compact and narrower there.
    readonly property bool small: Plasmoid.configuration.autoCompact && Screen.width < 2400
    readonly property bool compactMode: Plasmoid.configuration.compact || small
    readonly property real cost: sessions.reduce((sum, s) => sum + (s.cost || 0), 0)

    // Shown name: a custom one from the popup, else the conversation title, else the project.
    // The bar has room for the title's first words only; the list shows all of it.
    readonly property var names: { try { return JSON.parse(Plasmoid.configuration.names); } catch (e) { return {}; } }
    function shortTitle(t) {
        var words = (t || "").split(/\s+/).filter(w => w);
        var kept = [];
        for (var i = 0; i < words.length && (i === 0 || kept.concat(words[i]).join(" ").length <= 22); i++)
            kept.push(words[i]);
        // A title cut after "w" or "dla" reads as unfinished.
        while (kept.length > 1 && /^\p{Ll}{1,3}$/u.test(kept[kept.length - 1])) kept.pop();
        return kept.join(" ");
    }
    function projectName(s) { return isSpare(s) ? T.tr("New conversation") : s.project; }
    function nameOf(s) { return names[s.id] || shortTitle(s.title) || projectName(s); }
    function fullNameOf(s) { return names[s.id] || s.title || projectName(s); }
    function rename(id, text) {
        var map = Object.assign({}, names);
        var t = text.trim();
        if (t) map[id] = t; else delete map[id];
        Plasmoid.configuration.names = JSON.stringify(map);
    }

    // Claude style: clay for the 5-hour limit, kraft for the week, warm grey for context.
    readonly property bool claude: Plasmoid.configuration.claudeStyle
    readonly property color sky: claude ? "#d97757" : "#5aa3e0"
    readonly property color sage: claude ? "#d4a27f" : "#6fb07a"
    readonly property color dusk: claude ? "#c4b5a2" : "#a08ad0"
    readonly property color warn: claude ? "#e8a33d" : "#e8913a"
    readonly property color alert: "#e05a4f"
    function level(p, base) { return p >= 95 ? alert : p >= 80 ? warn : base; }
    // Tiles style: one graphite island of joined segments (folder and terminal buttons, the session,
    // context, limits, cost) in the panel's own tile colour; colour only in the numbers.
    readonly property bool tiles: Plasmoid.configuration.tiles
    readonly property var pills: ({
        session: { bg: "#332d28", hover: "#3d3630", wait: "#4a3820", ink: "#efe9df", dim: "#a39b8f", accent: "#d97757", light: false },
        context: { bg: "#2b2824", ink: "#efe9df", dim: "#9a948a", accent: "#a99be0", light: false },
        five_hour: { bg: "#2b2824", ink: "#e8a184", dim: "#9a948a", accent: "#d97757", light: false },
        seven_day: { bg: "#2b2824", ink: "#dcbc84", dim: "#9a948a", accent: "#c9a46a", light: false },
        cost: { bg: "#2b2824", ink: "#efe9df", dim: "#9a948a", accent: "#b8c98a", light: false }
    })

    preferredRepresentation: compactRepresentation
    Plasmoid.backgroundHints: PlasmaCore.Types.NoBackground
    // Without Claude the widget takes no space; the spacers around it take over.
    Plasmoid.status: running ? PlasmaCore.Types.ActiveStatus : PlasmaCore.Types.HiddenStatus
    toolTipMainText: "Claude"
    toolTipSubText: lead ? nameOf(lead) + ": " + stateText(lead) : T.tr("No active session")

    // Claude's tray icon: its disappearance arrives as an event; it is searched for only while missing.
    DBus.DBusServiceWatcher {
        id: tray
        busType: DBus.BusType.Session
        watchedService: root.trayService
        onRegisteredChanged: if (!registered) root.trayService = ""
    }
    // Plasma's D-Bus module: the signature lists the arguments as a struct, "(ss)", and a call
    // resolves with its pending reply, whose value is the answer.
    function dbus(message, done) {
        DBus.SessionBus.asyncCall(message, reply => (done || (() => {}))(reply && reply.value !== undefined ? reply.value : reply), () => {});
    }
    function findTray() {
        dbus({
            service: "org.kde.StatusNotifierWatcher", path: "/StatusNotifierWatcher",
            iface: "org.freedesktop.DBus.Properties", member: "Get",
            signature: "(ss)", arguments: ["org.kde.StatusNotifierWatcher", "RegisteredStatusNotifierItems"]
        }, items => Array.from(items || []).forEach(item => {
            var cut = String(item).indexOf("/");
            var service = String(item).slice(0, cut), path = String(item).slice(cut);
            dbus({
                service: service, path: path, iface: "org.freedesktop.DBus.Properties", member: "Get",
                signature: "(ss)", arguments: ["org.kde.StatusNotifierItem", "Id"]
            }, id => { if (String(id).startsWith("Claude_")) root.trayService = service; });
        }));
    }
    Timer { interval: 5000; repeat: true; running: !tray.registered; triggeredOnStart: true; onTriggered: root.findTray() }

    // Qt reads the files' modification times inside Plasma (no new process). The mod rewrites files
    // in place, which a directory watcher does not report, so the folder is listed again.
    FolderListModel {
        id: folder
        nameFilters: ["*.json"]
        showDirs: false
        onStatusChanged: if (status === FolderListModel.Ready) root.compare()
    }
    property string stamp: ""
    function compare() {
        var parts = [];
        for (var i = 0; i < folder.count; i++)
            parts.push(folder.get(i, "fileName") + folder.get(i, "fileModified").getTime() + "/" + folder.get(i, "fileSize"));
        var next = parts.join(";");
        if (next !== stamp) { stamp = next; reread.restart(); }
    }
    Timer {
        // Often while Claude runs, rarely otherwise (only to catch a terminal session).
        interval: root.running ? 1500 : 10000
        repeat: true; running: true; triggeredOnStart: true
        onTriggered: { folder.folder = ""; folder.folder = "file://" + root.dir + "/sessions"; }
    }
    // Writes come in bursts (several per tool call): read once after a short quiet spell.
    Timer { id: reread; interval: 200; onTriggered: root.readFiles() }
    // A clock for "X min ago" and for fading dots; it reads nothing.
    Timer { interval: 15000; repeat: true; running: root.running; onTriggered: root.now = Date.now() }
    onRunningChanged: if (running) reread.restart()

    P5Support.DataSource {
        id: exec
        engine: "executable"
        onNewData: (source, data) => {
            disconnectSource(source);
            if (!source.startsWith("awk")) return;
            var files = [], usage = root.usage, torn = false;
            String(data["stdout"]).split("\n").forEach(line => {
                if (!line) return;
                try {
                    var o = JSON.parse(line);
                    if (o.limits) usage = o; else if (o.id) files.push(o);
                } catch (e) { torn = true; }
            });
            // A file caught halfway through a write: its session keeps the last reading, and the
            // files are read again in a moment.
            if (torn) {
                root.files.forEach(old => { if (!files.some(s => s.id === old.id)) files.push(old); });
                reread.restart();
            }
            root.announce(files);
            root.files = files;
            root.usage = usage;
            root.now = Date.now();
        }
    }
    // The dictation button: runs the configured command and shows the tool's state, read from
    // its state file — often while it is on, rarely while it is off.
    readonly property string dictateCommand: Plasmoid.configuration.dictateCommand
    readonly property string dictateStateFile: Plasmoid.configuration.dictateStateFile
    property string dictateState: ""
    property real dictateClickedAt: 0
    readonly property bool dictateOn: dictateState !== "" || now - dictateClickedAt < 3000
    function dictate() {
        if (!dictateCommand) return;
        dictateClickedAt = Date.now();
        now = dictateClickedAt;
        dictateRun.connectSource("setsid " + dictateCommand + " >/dev/null 2>&1 & true");
        dictatePoll.restart();
    }
    P5Support.DataSource {
        id: dictateRun
        engine: "executable"
        onNewData: (source, data) => disconnectSource(source)
    }
    P5Support.DataSource {
        id: dictateRead
        engine: "executable"
        onNewData: (source, data) => {
            disconnectSource(source);
            var s = String(data["stdout"]).trim();
            root.dictateState = s === "nagrywa" ? "recording" : s === "czeka" ? "waiting" : s;
        }
    }
    Timer {
        id: dictatePoll
        interval: root.dictateOn ? 250 : 2000
        repeat: true
        running: root.running && root.tiles && !!root.dictateCommand && !!root.dictateStateFile
        onTriggered: {
            if (root.dictateOn) root.now = Date.now();
            dictateRead.connectSource("cat \"" + root.dictateStateFile + "\" 2>/dev/null; true # " + Date.now());
        }
    }
    // Opens the session's chat in the Claude desktop app; runs only on a click. open.py hands the
    // deep link straight to the running app (no second app instance to start). Without python3
    // the shell finds the session and uses xdg-open, which is slower. Terminal sessions have no
    // chat in the app, and nothing opens.
    P5Support.DataSource {
        id: launcher
        engine: "executable"
        onNewData: (source, data) => {
            disconnectSource(source);
            var opened = String(data["stdout"]).indexOf("opened") >= 0;
            if (opened) root.raiseClaude();
            // A click on the panel that opened no chat shows the list instead: a terminal session,
            // a session the app no longer has, or the chat Claude already shows ("shown").
            else if (source === root.fromPanel) root.expanded = true;
            if (source === root.fromPanel) root.fromPanel = "";
        }
    }
    // Read without answering: while Claude's window is in front, the chat it shows is the session
    // the app focused last (lastFocusedAt in its session files; only the newest few files are
    // looked at). A question stays in view there for two checks in a row, so a glance while
    // switching chats does not count. Runs only while such a question waits.
    readonly property bool unread: files.some(s => isQuestion(s) && !isRead(s))
    property string viewing: ""
    readonly property string focusCommand: "for f in $(ls -t \"$HOME\"/.config/Claude/claude-code-sessions/*/*/local_*.json 2>/dev/null | head -5); do "
        + "grep -oE '\"(cliSessionId|lastFocusedAt)\": *(\"[^\"]*\"|[0-9]+)' \"$f\" | tr '\\n' ' '; echo; done; true"
    Timer {
        interval: 2000; repeat: true
        running: root.unread && root.running
        onTriggered: {
            if (root.claudeInFront()) focusReader.connectSource(root.focusCommand);
            else root.viewing = "";
        }
    }
    P5Support.DataSource {
        id: focusReader
        engine: "executable"
        onNewData: (source, data) => {
            disconnectSource(source);
            var best = null;
            String(data["stdout"]).split("\n").forEach(line => {
                var id = /"cliSessionId": *"([^"]*)"/.exec(line), at = /"lastFocusedAt": *([0-9]+)/.exec(line);
                if (id && at && (!best || Number(at[1]) > best.at)) best = { id: id[1], at: Number(at[1]) };
            });
            var shown = best ? best.id : "";
            if (shown && shown === root.viewing) root.markRead(shown);
            root.viewing = shown;
        }
    }
    function markRead(id) {
        var s = files.find(f => f.id === id);
        if (!s || !isQuestion(s) || isRead(s)) return;
        var map = {};
        // Only sessions still on the list are kept: the setting stays small.
        files.forEach(f => { if (readAt[f.id] && f.state !== "ended") map[f.id] = readAt[f.id]; });
        map[id] = Date.now();
        Plasmoid.configuration.readAt = JSON.stringify(map);
    }

    // A notification when a session starts waiting for the user or fails, unless Claude's window
    // is in front. The first read only records the states: nothing is new then.
    property var seen: null
    Component { id: note; Notification { componentName: "plasma_workspace"; eventId: "notification"; iconName: "dialog-information"; autoDelete: true } }
    function announce(files) {
        var before = seen, next = {};
        files.forEach(s => next[s.id] = s.state);
        seen = next;
        if (!before || !Plasmoid.configuration.notify || claudeInFront()) return;
        files.forEach(s => {
            if (before[s.id] === s.state || (s.state !== "waiting" && s.state !== "failed")) return;
            var approval = s.state === "waiting" && s.tool && s.tool !== "AskUserQuestion" && s.tool !== "ExitPlanMode";
            note.createObject(root, {
                title: fullNameOf(s),
                text: s.state === "failed" ? T.tr("The turn ended with an error")
                    : approval ? T.tr("Claude needs your approval") + " · " + shortTool(s.tool) + (s.detail ? ": " + s.detail : "")
                    : T.tr("Claude is waiting for you")
            }).sendEvent();
        });
    }

    property string fromPanel: ""
    // If the opener never answers, the panel is not left waiting for it.
    Timer { interval: 5000; running: root.fromPanel !== ""; onTriggered: root.fromPanel = "" }
    readonly property string openScript: Qt.resolvedUrl("../code/open.py").toString().replace("file://", "")
    // The tiles' folder and terminal buttons: the session's folder in the file manager, or a
    // Konsole there.
    function openPlace(s, what) {
        if (!s || !s.cwd || s.cwd.indexOf("'") >= 0) return;
        if (what === "folder") { Qt.openUrlExternally("file://" + s.cwd); return; }
        launcher.connectSource("setsid konsole --workdir '" + s.cwd + "' >/dev/null 2>&1 & true");
    }
    function openChat(id, panel) {
        if (!/^[0-9a-f-]{36}$/.test(id || "")) return false;
        var unless = panel && claudeInFront() ? " --unless-shown" : "";
        var command = "if command -v python3 >/dev/null; then python3 -I '" + openScript + "' " + id + unless + "; else "
            + "f=$(grep -rlE --include='local_*.json' '\"cliSessionId\": *\"" + id + "\"' \"$HOME/.config/Claude/claude-code-sessions\" 2>/dev/null | head -1); "
            + "[ -n \"$f\" ] && xdg-open \"claude://code/continue?session=$(basename \"$f\" .json)&source=claudbar\" && echo opened; fi; true";
        if (panel) fromPanel = command;
        launcher.connectSource(command);
        root.expanded = false;
        return true;
    }

    // The window in front, without asking KWin: the task manager's model knows it.
    TaskManager.TasksModel { id: tasks; groupMode: TaskManager.TasksModel.GroupDisabled }
    function claudeInFront() {
        var app = String(tasks.data(tasks.activeTask, TaskManager.AbstractTasksModel.AppId) || "");
        return app.indexOf("com.anthropic.Claude") === 0 || app.toLowerCase() === "claude";
    }

    // A click on the panel: while a session waits for the user it opens that chat straight away
    // (the pinned one if it waits, else the latest waiting one); otherwise it toggles the list.
    // When Claude is in front and already shows that chat, the list opens instead.
    function activate() {
        if (expanded || fromPanel !== "") { expanded = false; return; }
        var waiting = lead && lead.state === "waiting" ? lead : sessions.find(s => s.state === "waiting");
        if (!waiting || !openChat(waiting.id, true)) expanded = true;
    }

    // On Wayland an app cannot raise its own window, so KWin does it: raise.js un-minimizes and
    // focuses Claude's window. Loaded, run and unloaded over D-Bus, without starting a process.
    readonly property string raiseScript: Qt.resolvedUrl("../code/raise.js").toString().replace("file://", "")
    function kwin(path, iface, member, signature, args, done) {
        var message = { service: "org.kde.KWin", path: path, iface: iface, member: member };
        if (signature) { message.signature = "(" + signature + ")"; message.arguments = args; }
        dbus(message, done);
    }
    function raiseClaude() {
        var name = "claudbar-raise";
        kwin("/Scripting", "org.kde.kwin.Scripting", "unloadScript", "s", [name], () =>
            kwin("/Scripting", "org.kde.kwin.Scripting", "loadScript", "ss", [raiseScript, name], id => {
                if (id < 0) return;
                kwin("/Scripting/Script" + id, "org.kde.kwin.Script", "run", "", [], () =>
                    kwin("/Scripting", "org.kde.kwin.Scripting", "unloadScript", "s", [name]));
            }));
    }

    // One awk process per read: each file as one JSON line.
    function readFiles() { exec.connectSource("awk 1 '" + dir + "'/sessions/*.json '" + dir + "/usage.json' 2>/dev/null"); }
    // Once at start: remove session files older than a week.
    Component.onCompleted: exec.connectSource("find '" + dir + "/sessions' -name '*.json' -mtime +7 -delete 2>/dev/null; true")

    function span(ms) {
        var m = Math.max(0, Math.round(ms / 60000));
        if (m < 1) return T.tr("now");
        if (m < 60) return m + " min";
        if (m < 1440) return Math.floor(m / 60) + " h " + (m % 60) + " min";
        return Math.floor(m / 1440) + " d " + Math.floor((m % 1440) / 60) + " h";
    }
    function ago(ms) { return ms < 60000 ? span(ms) : T.tr("%1 ago", span(ms)); }
    function stateText(s) {
        // A permission prompt names its tool; a question at the end of a turn names none.
        // The tool's description comes last: on a narrow bar it is the part that gets shortened.
        var doing = s.tool ? " · " + shortTool(s.tool) + (s.detail ? ": " + s.detail : "") : "";
        if (s.state === "waiting") return s.tool && s.tool !== "AskUserQuestion" && s.tool !== "ExitPlanMode"
            ? T.tr("waiting for approval") + doing : T.tr("waiting for you");
        var team = (s.agents > 0 ? " · " + T.tr("%1 agents", s.agents) : "")
            + (s.wfAgents > 0 ? " · " + T.tr("workflow: %1", T.count(s.wfAgents, "agent")) : "");
        if (s.state === "working") return T.tr("working") + " · " + span(now - s.since) + team + doing;
        // The turn is over and a background task or a scheduled wake-up will start the next one.
        if (s.state === "pending") return (backgroundText(s) || T.tr("waiting for a task")) + " · " + span(now - s.since)
            + (s.detail ? " · " + s.detail : "") + (s.tasks > 1 && !s.bg ? " +" + (s.tasks - 1) : "");
        if (s.state === "failed") return T.tr("failed") + " · " + ago(now - s.since);
        if (s.read) return T.tr("question read") + " · " + ago(now - s.since);
        return T.tr("done") + " · " + ago(now - s.since);
    }
    // What a pending session waits for, by kind: "in the background: 2 agents, 1 workflow".
    function backgroundText(s) {
        var b = s.bg;
        if (!b) return "";
        var parts = [["agents", "agent"], ["workflows", "workflow"], ["shells", "command"], ["monitors", "monitor"],
                     ["other", "task"], ["wakes", "wake"]].filter(p => b[p[0]] > 0).map(p => T.count(b[p[0]], p[1])
                     + (p[0] === "workflows" && s.wfAgents > 0 ? " (" + T.count(s.wfAgents, "agent") + ")" : ""));
        return parts.length ? T.tr("in the background: %1", parts.join(", ")) : "";
    }
    // mcp__server__tool → tool
    function shortTool(name) { return name.startsWith("mcp__") ? name.split("__").pop() : name; }
    function limitName(kind) { return ({ five_hour: T.tr("5 h"), seven_day: T.tr("Week") })[kind] || kind.replace(/_/g, " "); }
    function resetIn(l) { return l.resetsAt ? "↻ " + span(Date.parse(l.resetsAt) - now) : ""; }
    // claude-opus-5-5[1m] → Opus 5.5
    function modelName(m) {
        var parts = (m || "").replace(/^claude-/, "").replace(/\[.*\]$/, "").split("-");
        if (!parts[0]) return "";
        return parts[0].charAt(0).toUpperCase() + parts[0].slice(1) + (parts.length > 1 ? " " + parts.slice(1).join(".") : "");
    }
    function usd(v) { return "$" + v.toFixed(2); }

    component Label: PlasmaComponents3.Label {
        color: Kirigami.Theme.textColor
        font: Kirigami.Theme.smallFont
    }
    component Dim: Label { opacity: 0.65 }
    // The bar on the panel: in the Claude style it has its own warm dark background, so its text
    // colours are fixed instead of following the Plasma theme.
    readonly property color ink: tiles ? pills.session.ink : claude ? "#f0eee6" : Kirigami.Theme.textColor
    readonly property color dim: tiles ? pills.session.dim : claude ? "#a39e93" : Kirigami.Theme.textColor
    // Tiles use the normal font size: the small one is hard to read from a distance.
    component PanelLabel: Label { color: root.ink; font.pointSize: root.tiles ? Kirigami.Theme.defaultFont.pointSize : Kirigami.Theme.smallFont.pointSize }
    component PanelDim: Label { color: root.dim; opacity: root.claude || root.tiles ? 1 : 0.65; font.pointSize: root.tiles ? Kirigami.Theme.defaultFont.pointSize : Kirigami.Theme.smallFont.pointSize }
    component Divider: Rectangle { visible: !root.tiles; width: 1; Layout.preferredHeight: 18; color: root.claude ? "#4a4740" : Kirigami.Theme.textColor; opacity: root.claude ? 1 : 0.18 }
    // A segment of the tiles island behind a part of the bar, inset from the panel's edges: the
    // island's two ends are round, the joins between segments nearly square.
    component Tile: Item {
        id: seg
        property color color
        property bool roundLeft: false
        property bool roundRight: false
        anchors.fill: parent; anchors.topMargin: 6; anchors.bottomMargin: 6
        Rectangle { anchors.fill: parent; radius: 11; color: seg.color }
        Rectangle { visible: !seg.roundLeft; anchors { left: parent.left; top: parent.top; bottom: parent.bottom } width: parent.width / 2; radius: 3; color: seg.color }
        Rectangle { visible: !seg.roundRight; anchors { right: parent.right; top: parent.top; bottom: parent.bottom } width: parent.width / 2; radius: 3; color: seg.color }
    }
    component Meter: Item {
        id: meter
        property string name
        property real value: 0
        property string extra: ""
        property color tint: root.sky
        // Which tile colours it takes in the tiles style.
        property string pill: "context"
        property bool last: false
        readonly property var pc: root.pills[pill] || root.pills.context
        readonly property color hot: pc.light ? "#b45f00" : "#ffb454"
        implicitWidth: inner.implicitWidth + (root.tiles ? 26 : 0)
        implicitHeight: inner.implicitHeight
        Layout.fillHeight: root.tiles
        Tile { visible: root.tiles; color: meter.pc.bg; roundRight: meter.last }
        RowLayout {
            id: inner
            anchors.centerIn: parent
            spacing: Kirigami.Units.smallSpacing
            PanelDim { text: meter.name; color: root.tiles ? meter.pc.dim : root.dim }
            Bar {
                visible: !root.compactMode; Layout.preferredWidth: Kirigami.Units.gridUnit * 4
                value: meter.value
                color: root.tiles ? (meter.value >= 80 ? meter.hot : meter.pc.accent) : root.level(meter.value, meter.tint)
                track: root.tiles ? Qt.rgba(meter.pc.ink.r, meter.pc.ink.g, meter.pc.ink.b, 0.2) : root.claude ? "#3d3b36" : Qt.rgba(1, 1, 1, 0.14)
            }
            // In compact mode the percentage takes the bar's colour, so a high value still stands out;
            // the Claude style always colours it.
            PanelLabel {
                text: Math.round(meter.value) + "%"; font.bold: true; Layout.minimumWidth: Kirigami.Units.gridUnit * 1.6
                color: root.tiles ? (meter.value >= 80 ? meter.hot : meter.pc.ink)
                    : root.claude ? root.level(meter.value, meter.tint)
                    : root.compactMode && meter.value >= 80 ? root.level(meter.value, Kirigami.Theme.textColor) : Kirigami.Theme.textColor
            }
            // Fixed width, so a reset time getting shorter does not move what follows.
            PanelDim {
                text: meter.extra; visible: text !== ""; Layout.preferredWidth: Kirigami.Units.gridUnit * (root.tiles ? 4.6 : 4); elide: Text.ElideRight
                color: root.tiles ? meter.pc.dim : root.claude ? "#7d786d" : Kirigami.Theme.textColor
            }
        }
    }

    // The bar's fixed width; the popup follows it within sensible bounds. It never drops below what
    // the meters need plus room for a session's dots, name and a few words of its state (minBar),
    // so nothing overlaps; a wider bar shows more of what the session is doing.
    property real minBar: 0
    readonly property real barWidth: Math.max(Math.min(Kirigami.Units.gridUnit * Plasmoid.configuration.width, small ? Screen.width * 0.4 : Infinity), minBar)

    // Repeaters below count by index, so a read updates rows in place instead of rebuilding them.
    compactRepresentation: MouseArea {
        id: compact
        readonly property int pad: Kirigami.Units.largeSpacing
        // A fixed width: the panel does not shift when names, states or times change.
        Layout.minimumWidth: root.running ? root.barWidth : 0
        Layout.preferredWidth: Layout.minimumWidth
        Layout.maximumWidth: Layout.minimumWidth
        Layout.fillWidth: false
        hoverEnabled: true
        onClicked: root.activate()
        // Tiles: the menu continues the bar, so the panel's accent line under an open applet goes,
        function hideFeedback() {
            for (var p = compact.parent; p; p = p.parent)
                if (p.expandedFeedback !== undefined && p.expandedFeedback) {
                    p.expandedFeedback.visible = Qt.binding(() => !root.tiles && p.expandedFeedback.opacity > 0);
                    // and the menu comes down over the floating panel's clear band to sit right on the bar.
                    for (var i = 0; i < p.data.length; i++)
                        if (p.data[i] && p.data[i].objectName === "popupWindow" && root.tiles) p.data[i].margin = -10;
                    return true;
                }
            return false;
        }
        onParentChanged: feedbackTimer.restart()
        Timer { id: feedbackTimer; interval: 500; repeat: true; triggeredOnStart: true; property int tries: 0
            onTriggered: if (compact.hideFeedback() || ++tries > 10) stop() }
        Binding { target: root; property: "minBar"; value: gauges.implicitWidth + marks.implicitWidth + Kirigami.Units.gridUnit * 11 + compact.pad * 2 + Kirigami.Units.largeSpacing }

        // Tiles: the session's segment of the island, amber while it waits for you; the buttons
        // and meters draw their own.
        Item {
            visible: root.tiles && root.running
            x: row.x + sessionPart.x - 12
            width: sessionPart.width + 24
            anchors.top: parent.top; anchors.bottom: parent.bottom
            Tile {
                roundLeft: !tools.visible
                color: root.lead && root.lead.state === "waiting" ? root.pills.session.wait
                    : compact.containsMouse ? root.pills.session.hover : root.pills.session.bg
            }
        }
        Rectangle {
            visible: !root.tiles
            anchors.fill: parent
            anchors.topMargin: 6; anchors.bottomMargin: 6
            radius: root.claude ? 10 : 8
            color: root.claude ? (compact.containsMouse ? "#34322e" : "#2b2a27") : Kirigami.Theme.textColor
            opacity: root.claude ? 1 : compact.containsMouse ? 0.12 : 0.06
            // Waiting for you: an amber outline around the bar.
            border.width: root.lead && root.lead.state === "waiting" ? 1 : 0
            border.color: root.warn
        }

        RowLayout {
            id: row
            anchors.fill: parent
            anchors.leftMargin: root.tiles ? 0 : compact.pad; anchors.rightMargin: root.tiles ? 0 : compact.pad
            spacing: root.tiles ? 2 : Kirigami.Units.largeSpacing
            visible: root.running
            clip: true

            // Tiles: a dictation button first, when a command is set. A click on the panel is a
            // Wayland event that an X11 dictation tool never sees, so it does not interrupt it.
            MouseArea {
                id: mic
                visible: root.tiles && !!root.dictateCommand
                Layout.fillHeight: true
                Layout.preferredWidth: height - 12
                hoverEnabled: true
                onClicked: root.dictate()
                readonly property bool rec: root.dictateState === "recording"
                readonly property bool busy: !rec && root.dictateOn
                Tile {
                    roundLeft: true
                    color: mic.rec ? "#5a2a24" : mic.busy ? root.pills.session.wait
                        : mic.containsMouse ? root.pills.session.hover : root.pills.context.bg
                }
                Kirigami.Icon {
                    anchors.centerIn: parent
                    width: Kirigami.Units.iconSizes.smallMedium; height: width
                    source: mic.rec ? "media-playback-stop-symbolic" : "audio-input-microphone-symbolic"
                    color: mic.rec ? root.alert : mic.busy ? root.warn : root.pills.session.dim
                    isMask: true
                }
                PlasmaComponents3.ToolTip {
                    text: mic.rec ? T.tr("Dictating: click to finish") : mic.busy ? T.tr("Writing down…") : T.tr("Dictate a note")
                }
            }

            // Tiles: the island starts with two square buttons for the current session's folder,
            // one opening it in the file manager, the other a terminal there.
            RowLayout {
                id: tools
                visible: root.tiles && !!root.lead && !!root.lead.cwd
                Layout.fillHeight: true
                spacing: 2
                Repeater {
                    model: [{ icon: "folder-open-symbolic", tip: T.tr("Open the folder"), act: "folder" }, { icon: "utilities-terminal-symbolic", tip: T.tr("Open a terminal here"), act: "terminal" }]
                    delegate: MouseArea {
                        id: tool
                        required property var modelData
                        required property int index
                        Layout.fillHeight: true
                        Layout.preferredWidth: height - 12
                        hoverEnabled: true
                        onClicked: root.openPlace(root.lead, modelData.act)
                        Tile { roundLeft: tool.index === 0 && !mic.visible; color: tool.containsMouse ? root.pills.session.hover : root.pills.context.bg }
                        Kirigami.Icon {
                            anchors.centerIn: parent
                            width: Kirigami.Units.iconSizes.smallMedium; height: width
                            source: tool.modelData.icon
                            color: root.pills.session.dim
                            isMask: true
                        }
                        PlasmaComponents3.ToolTip { text: tool.modelData.tip + (root.lead ? "\n" + root.lead.cwd : "") }
                    }
                }
            }

            // The session part takes what is left and shortens its text; the meters keep their place on the right.
            RowLayout {
                id: sessionPart
                Layout.leftMargin: root.tiles ? 12 : 0
                Layout.rightMargin: root.tiles ? 12 : 0
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                spacing: Kirigami.Units.smallSpacing
                // Whatever does not fit is cut here and never drawn over the meters.
                clip: true
                Row {
                    id: marks
                    spacing: 1
                    Layout.minimumWidth: implicitWidth
                    Repeater {
                        model: root.dots.length
                        delegate: Item {
                            id: chip
                            required property int index
                            readonly property var item: root.dots[index] || ({})
                            readonly property bool current: !!root.lead && item.id === root.lead.id
                            width: root.claude ? 18 : 15; height: width
                            // The Claude style marks the current session with a bigger spark instead of a ring.
                            Rectangle {
                                anchors.fill: parent; radius: width / 2
                                color: "transparent"
                                border.width: chip.current && !root.claude ? 1.5 : 0
                                border.color: Kirigami.Theme.textColor
                                opacity: 0.7
                            }
                            Dot {
                                anchors.centerIn: parent; mode: chip.item.state || "idle"
                                spark: root.claude; spin: chip.current
                                size: root.claude ? (chip.current ? 17 : 11) : 9
                            }
                            // Hover only: a click goes to the panel (pinning is in the list).
                            MouseArea {
                                anchors.fill: parent
                                hoverEnabled: true
                                acceptedButtons: Qt.NoButton
                                PlasmaComponents3.ToolTip { text: chip.item.state ? root.nameOf(chip.item) + ": " + root.stateText(chip.item) : "" }
                            }
                        }
                    }
                }
                Kirigami.Icon {
                    visible: root.picked !== "" && !!root.lead && root.lead.id === root.picked
                    source: "window-pin"
                    Layout.preferredWidth: Kirigami.Units.iconSizes.small; Layout.preferredHeight: Layout.preferredWidth
                    opacity: 0.7
                }
                // Tiles: the tile is mostly the chat's whole title; the state is one short word after it.
                PanelLabel {
                    text: root.lead ? (root.tiles ? root.fullNameOf(root.lead) : root.nameOf(root.lead)) : "Claude"
                    font.bold: !root.claude
                    font.family: root.claude ? "serif" : Kirigami.Theme.smallFont.family
                    font.pointSize: root.tiles ? Kirigami.Theme.defaultFont.pointSize * 1.15
                        : root.claude ? Kirigami.Theme.defaultFont.pointSize * 1.05 : Kirigami.Theme.smallFont.pointSize
                    elide: Text.ElideRight
                    Layout.fillWidth: root.tiles
                    Layout.maximumWidth: root.tiles ? Number.POSITIVE_INFINITY : Kirigami.Units.gridUnit * 8
                    Layout.minimumWidth: Math.min(implicitWidth, Kirigami.Units.gridUnit * 4)
                }
                PanelDim {
                    Layout.fillWidth: !root.tiles
                    Layout.minimumWidth: 0
                    elide: Text.ElideRight
                    text: root.lead ? (root.tiles ? root.stateText(root.lead).split(" · ")[0] : root.stateText(root.lead)) : T.tr("no session")
                    color: root.lead && root.lead.state === "waiting" ? root.warn : root.lead && root.lead.state === "failed" ? root.alert : root.dim
                    opacity: root.lead && (root.lead.state === "waiting" || root.lead.state === "failed") || root.claude || root.tiles ? 1 : 0.65
                }
                // Output speed of the current or last turn: tokens over the time from each request to its last token.
                PanelDim {
                    visible: !!root.lead && root.lead.tpsWall > 0
                    Layout.minimumWidth: implicitWidth
                    text: visible ? "· " + root.lead.tpsWall + " tok/s" : ""
                    opacity: root.claude || root.tiles ? 1 : 0.65
                }
            }
            // Meters keep their natural width; the bar is never narrower than they need.
            RowLayout {
                id: gauges
                Layout.fillHeight: root.tiles
                spacing: root.tiles ? 2 : Kirigami.Units.largeSpacing
                Divider { opacity: !!root.lead && root.lead.context !== null ? 0.18 : 0 }
                Meter { opacity: !!root.lead && root.lead.context !== null ? 1 : 0; name: T.tr("Context"); value: root.lead ? root.lead.context || 0 : 0; tint: root.dusk; pill: "context" }
                Repeater {
                    model: root.limits.length
                    delegate: RowLayout {
                        required property int index
                        readonly property var item: root.limits[index] || ({})
                        Layout.fillHeight: root.tiles
                        spacing: root.tiles ? 2 : Kirigami.Units.largeSpacing
                        Divider {}
                        Meter { name: root.limitName(item.kind || ""); value: item.percent || 0; extra: root.resetIn(item); tint: item.kind === "seven_day" ? root.sage : root.sky; pill: item.kind === "seven_day" ? "seven_day" : "five_hour"; last: !root.showCost && index === root.limits.length - 1 }
                    }
                }
                // Cost is priced as on the API; the panel shows the current session, the popup the total.
                Divider { visible: root.showCost && !root.tiles; opacity: !!root.lead && root.lead.cost > 0 ? 0.18 : 0 }
                Item {
                    visible: root.showCost
                    opacity: !!root.lead && root.lead.cost > 0 ? 1 : 0
                    Layout.fillHeight: true
                    Layout.preferredWidth: Kirigami.Units.gridUnit * (root.tiles ? 4 : 3.2)
                    implicitHeight: costText.implicitHeight
                    Tile { visible: root.tiles; color: root.pills.cost.bg; roundRight: true }
                    PanelLabel {
                        id: costText
                        anchors.verticalCenter: parent.verticalCenter
                        x: root.tiles ? (parent.width - width) / 2 : parent.width - width
                        text: root.lead ? root.usd(root.lead.cost || 0) : ""; font.bold: true
                        color: root.tiles ? root.pills.cost.ink : root.claude ? root.sage : Kirigami.Theme.textColor
                    }
                }
            }
        }
    }

    // One-line rows with fixed column widths: nothing moves on hover or on refresh.
    fullRepresentation: Item {
        id: popup
        readonly property real unit: Kirigami.Units.gridUnit
        // As wide as the bar, but not narrower than the list needs nor wider than reads well.
        // Tiles: exactly the island's width, the painted background reaching the dialog's edges.
        readonly property real fit: root.tiles ? root.barWidth - 2 * Kirigami.Units.largeSpacing
            : Math.max(unit * 25, Math.min(root.barWidth, unit * 44))
        Layout.minimumWidth: fit
        Layout.maximumWidth: fit
        // Exactly as tall as the list: without the maximum the popup keeps the height it had with
        // more sessions, and the rows spread over it.
        Layout.minimumHeight: list.implicitHeight
        Layout.preferredHeight: list.implicitHeight
        Layout.maximumHeight: list.implicitHeight
        // The Claude style paints the popup like the bar, over the dialog's own padding, with
        // cream text whatever the Plasma theme.
        Binding { target: popup.Kirigami.Theme; property: "textColor"; value: root.ink; when: root.claude || root.tiles }
        Rectangle {
            id: sheet
            anchors.fill: parent
            anchors.margins: -Kirigami.Units.largeSpacing
            visible: root.claude || root.tiles
            color: root.tiles ? "#151412" : "#2b2a27"
            radius: root.tiles ? 16 : Kirigami.Units.cornerRadius
            // Tiles: square on the panel's side, so the menu sits on the bar like its top part.
            Rectangle {
                visible: root.tiles
                anchors { left: parent.left; right: parent.right }
                height: parent.radius
                y: Plasmoid.location === PlasmaCore.Types.TopEdge ? 0 : parent.height - height
                color: parent.color
            }
        }
        // Tiles: a bigger font for the list, the same one the bar uses.
        readonly property real big: Kirigami.Theme.defaultFont.pointSize

        ColumnLayout {
            id: list
            // Pinned to the top at its own height, so spare room never stretches the rows apart.
            anchors { left: parent.left; right: parent.right; top: parent.top }
            spacing: root.tiles ? 2 : Kirigami.Units.smallSpacing

            PlasmaComponents3.Label {
                visible: root.listed.length === 0
                text: T.tr("No active session")
                opacity: 0.6
            }
            Repeater {
                model: root.listed.length
                delegate: MouseArea {
                    id: entry
                    required property int index
                    readonly property var item: root.listed[index] || ({})
                    readonly property bool current: !!root.lead && item.id === root.lead.id
                    readonly property real unit: Kirigami.Units.gridUnit
                    Layout.fillWidth: true
                    Layout.preferredHeight: unit * (root.tiles ? 2.4 : 1.7)
                    readonly property bool pinned: root.picked !== "" && root.picked === item.id
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.openChat(item.id)

                    // Tiles: graphite rows joined into one block; the current one lighter, a pinned one outlined.
                    Rectangle {
                        anchors.fill: parent
                        visible: root.tiles
                        radius: 6
                        color: entry.current ? root.pills.session.bg : entry.containsMouse ? root.pills.session.hover : root.pills.context.bg
                        border.width: entry.pinned ? 1.5 : 0
                        border.color: root.pills.session.accent
                    }
                    Rectangle {
                        anchors.fill: parent
                        visible: !root.tiles
                        radius: Kirigami.Units.cornerRadius
                        color: root.claude ? root.sky : Kirigami.Theme.highlightColor
                        opacity: entry.current ? 0.22 : entry.containsMouse ? 0.1 : 0
                        border.width: entry.pinned ? 1 : 0
                        border.color: root.claude ? root.sky : Kirigami.Theme.highlightColor
                    }
                    PlasmaComponents3.ToolTip { text: root.projectName(entry.item) + " · " + root.modelName(entry.item.model); visible: entry.containsMouse && !edit.visible }

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: root.tiles ? 12 : Kirigami.Units.smallSpacing; anchors.rightMargin: root.tiles ? 8 : 2
                        spacing: root.tiles ? Kirigami.Units.largeSpacing : Kirigami.Units.smallSpacing
                        Dot { mode: entry.item.state || "idle"; spark: root.claude || root.tiles; size: root.tiles ? 14 : root.claude ? 12 : 9 }
                        Item {
                            Layout.preferredWidth: entry.unit * (root.tiles ? 10 : 5.5)
                            Layout.fillHeight: true
                            PlasmaComponents3.Label {
                                anchors.fill: parent
                                visible: !edit.visible
                                verticalAlignment: Text.AlignVCenter
                                text: root.fullNameOf(entry.item)
                                font.bold: !root.claude
                                font.family: root.claude ? "serif" : Kirigami.Theme.defaultFont.family
                                font.pointSize: root.tiles ? popup.big * 1.15 : Kirigami.Theme.defaultFont.pointSize
                                elide: Text.ElideRight
                            }
                            // Custom name: Enter saves, Esc cancels, an empty field goes back to the title.
                            PlasmaComponents3.TextField {
                                id: edit
                                anchors.fill: parent
                                anchors.topMargin: 1; anchors.bottomMargin: 1
                                visible: false
                                placeholderText: entry.item.title || root.projectName(entry.item) || ""
                                onAccepted: { root.rename(entry.item.id, text); visible = false; }
                                Keys.onEscapePressed: visible = false
                                onActiveFocusChanged: if (!activeFocus) visible = false
                            }
                        }
                        PlasmaComponents3.Label {
                            Layout.fillWidth: true
                            text: entry.item.state ? root.stateText(entry.item) : ""
                            elide: Text.ElideRight
                            font.pointSize: root.tiles ? popup.big : Kirigami.Theme.smallFont.pointSize
                            color: entry.item.state === "waiting" ? root.warn : entry.item.state === "failed" ? root.alert : root.tiles ? root.pills.session.dim : Kirigami.Theme.textColor
                            opacity: entry.item.state === "waiting" || entry.item.state === "failed" || root.tiles ? 1 : 0.65
                        }
                        // Output speed of the session's current or last turn; blank until measured.
                        PlasmaComponents3.Label {
                            Layout.preferredWidth: entry.unit * (root.tiles ? 4.2 : 3.4)
                            horizontalAlignment: Text.AlignRight
                            text: entry.item.tpsWall > 0 ? entry.item.tpsWall + " tok/s" : ""
                            font.pointSize: root.tiles ? popup.big : Kirigami.Theme.smallFont.pointSize
                            color: root.tiles ? root.pills.session.dim : Kirigami.Theme.textColor
                            opacity: root.claude || root.tiles ? 1 : 0.65
                        }
                        Bar {
                            Layout.preferredWidth: entry.unit * 2.2
                            value: entry.item.context || 0
                            color: root.tiles ? ((entry.item.context || 0) >= 80 ? "#ffb454" : root.pills.context.accent) : root.level(entry.item.context || 0, root.dusk)
                            track: root.tiles ? Qt.rgba(1, 1, 1, 0.12) : Qt.rgba(1, 1, 1, 0.14)
                            implicitHeight: root.tiles ? 8 : 6
                            opacity: entry.item.context === null ? 0 : 1
                        }
                        PlasmaComponents3.Label {
                            Layout.preferredWidth: entry.unit * 1.8
                            horizontalAlignment: Text.AlignRight
                            text: entry.item.context === null || entry.item.context === undefined ? "" : entry.item.context + "%"
                            font.pointSize: root.tiles ? popup.big : Kirigami.Theme.smallFont.pointSize
                            font.bold: root.tiles
                            color: root.tiles ? root.pills.context.ink : root.claude ? root.level(entry.item.context || 0, root.dusk) : Kirigami.Theme.textColor
                        }
                        PlasmaComponents3.Label {
                            visible: root.showCost
                            Layout.preferredWidth: entry.unit * (root.tiles ? 3.4 : 2.6)
                            horizontalAlignment: Text.AlignRight
                            text: entry.item.cost ? root.usd(entry.item.cost) : ""
                            font.pointSize: root.tiles ? popup.big : Kirigami.Theme.smallFont.pointSize
                            font.bold: root.tiles
                            color: root.tiles ? root.pills.cost.ink : root.claude ? root.sage : Kirigami.Theme.textColor
                            opacity: root.claude || root.tiles ? 1 : 0.8
                        }
                        // Buttons stay in the layout and only fade in, so the row keeps its width.
                        // The session's project folder, in the file manager or a terminal there.
                        Repeater {
                            model: [{ icon: "folder-open-symbolic", tip: T.tr("Open the folder"), act: "folder" }, { icon: "utilities-terminal-symbolic", tip: T.tr("Open a terminal here"), act: "terminal" }]
                            delegate: PlasmaComponents3.ToolButton {
                                required property var modelData
                                icon.name: modelData.icon
                                display: PlasmaComponents3.AbstractButton.IconOnly
                                text: modelData.tip
                                enabled: !!entry.item.cwd
                                Layout.preferredWidth: Kirigami.Units.iconSizes.small + Kirigami.Units.smallSpacing * 2
                                Layout.preferredHeight: Layout.preferredWidth
                                opacity: entry.item.cwd && (entry.containsMouse || hovered) ? 1 : 0
                                onClicked: { root.openPlace(entry.item, modelData.act); root.expanded = false; }
                                PlasmaComponents3.ToolTip { text: parent.text + "\n" + (entry.item.cwd || "") }
                            }
                        }
                        PlasmaComponents3.ToolButton {
                            icon.name: "window-pin"
                            display: PlasmaComponents3.AbstractButton.IconOnly
                            text: entry.pinned ? T.tr("Unpin from the panel") : T.tr("Pin to the panel")
                            checkable: true
                            checked: entry.pinned
                            Layout.preferredWidth: Kirigami.Units.iconSizes.small + Kirigami.Units.smallSpacing * 2
                            Layout.preferredHeight: Layout.preferredWidth
                            opacity: entry.pinned || entry.containsMouse || hovered ? 1 : 0
                            onClicked: root.pick(entry.item.id)
                            PlasmaComponents3.ToolTip { text: parent.text }
                        }
                        PlasmaComponents3.ToolButton {
                            icon.name: "edit-rename"
                            display: PlasmaComponents3.AbstractButton.IconOnly
                            text: T.tr("Rename")
                            Layout.preferredWidth: Kirigami.Units.iconSizes.small + Kirigami.Units.smallSpacing * 2
                            Layout.preferredHeight: Layout.preferredWidth
                            opacity: entry.containsMouse || hovered ? 1 : 0
                            onClicked: { edit.text = root.names[entry.item.id] || ""; edit.visible = true; edit.forceActiveFocus(); }
                        }
                    }
                }
            }

            // Tiles: the limits as two big tiles, 5 hours in plum and the week in crimson, each bar with
            // a mark for how much of the window has passed.
            GridLayout {
                visible: root.tiles && root.limits.length > 0
                Layout.fillWidth: true
                columns: 2
                columnSpacing: 2
                rowSpacing: 2
                Repeater {
                    model: root.tiles ? root.limits.slice().sort((a, b) => (a.kind === "five_hour" ? 0 : 1) - (b.kind === "five_hour" ? 0 : 1)) : []
                    delegate: Rectangle {
                        id: limitTile
                        required property var modelData
                        readonly property var pc: root.pills[modelData.kind === "seven_day" ? "seven_day" : "five_hour"]
                        readonly property real windowMs: modelData.kind === "five_hour" ? 5 * 3600000 : 7 * 86400000
                        readonly property real elapsed: modelData.resetsAt ? Math.max(0, Math.min(100, 100 * (1 - (Date.parse(modelData.resetsAt) - root.now) / windowMs))) : -1
                        readonly property real pct: modelData.percent || 0
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        implicitHeight: tileCol.implicitHeight + 24
                        radius: 6
                        color: pc.bg
                        ColumnLayout {
                            id: tileCol
                            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 12 }
                            spacing: 2
                            RowLayout {
                                Layout.fillWidth: true
                                PlasmaComponents3.Label { text: root.limitName(limitTile.modelData.kind || ""); color: limitTile.pc.dim; font.pointSize: popup.big }
                                Item { Layout.fillWidth: true }
                                PlasmaComponents3.Label { text: root.resetIn(limitTile.modelData); color: limitTile.pc.dim; font.pointSize: popup.big }
                            }
                            PlasmaComponents3.Label {
                                text: Math.round(limitTile.pct) + "%"
                                color: limitTile.pct >= 80 ? "#ffb454" : limitTile.pc.ink
                                font.pointSize: popup.big * 2.1; font.bold: true
                            }
                            Item {
                                Layout.fillWidth: true
                                implicitHeight: 14
                                Bar {
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: parent.width; height: 8
                                    value: limitTile.pct
                                    color: limitTile.pct >= 80 ? "#ffb454" : limitTile.pc.accent
                                    track: Qt.rgba(1, 1, 1, 0.12)
                                }
                                Rectangle {
                                    visible: limitTile.elapsed >= 0
                                    x: Math.max(0, Math.min(parent.width - 2, parent.width * limitTile.elapsed / 100 - 1))
                                    width: 2; height: parent.height; radius: 1
                                    color: limitTile.pc.ink
                                }
                            }
                        }
                    }
                }
            }
            Kirigami.Separator { Layout.fillWidth: true; Layout.topMargin: Kirigami.Units.smallSpacing; visible: !root.tiles && root.limits.length > 0 }
            Repeater {
                model: root.tiles ? 0 : root.limits.length
                delegate: RowLayout {
                    required property int index
                    readonly property var item: root.limits[index] || ({})
                    Layout.fillWidth: true
                    Layout.leftMargin: Kirigami.Units.smallSpacing; Layout.rightMargin: Kirigami.Units.smallSpacing
                    spacing: Kirigami.Units.smallSpacing
                    PlasmaComponents3.Label { text: root.limitName(item.kind || ""); Layout.preferredWidth: Kirigami.Units.gridUnit * 3.5; font: Kirigami.Theme.smallFont; opacity: 0.7 }
                    Bar { Layout.fillWidth: true; value: item.percent || 0; color: root.level(item.percent || 0, item.kind === "seven_day" ? root.sage : root.sky) }
                    PlasmaComponents3.Label {
                        text: (item.percent || 0) + "%"; font.bold: true; Layout.preferredWidth: Kirigami.Units.gridUnit * 1.8; horizontalAlignment: Text.AlignRight
                        color: root.claude ? root.level(item.percent || 0, item.kind === "seven_day" ? root.sage : root.sky) : Kirigami.Theme.textColor
                    }
                    PlasmaComponents3.Label { text: root.resetIn(item); Layout.preferredWidth: Kirigami.Units.gridUnit * 4.2; font: Kirigami.Theme.smallFont; opacity: 0.6 }
                }
            }
            // Bottom right: clears the finished sessions off the list and the bar.
            PlasmaComponents3.ToolButton {
                Layout.alignment: Qt.AlignRight
                Layout.preferredHeight: Kirigami.Units.gridUnit * 1.4
                visible: root.canClear
                icon.name: "edit-clear-history"
                icon.width: Kirigami.Units.iconSizes.small; icon.height: Kirigami.Units.iconSizes.small
                text: T.tr("Clear")
                font.pointSize: root.tiles ? popup.big : Kirigami.Theme.smallFont.pointSize
                opacity: hovered ? 1 : 0.7
                onClicked: root.clear()
                PlasmaComponents3.ToolTip { text: T.tr("Hide finished sessions; those still going stay") }
            }
        }
    }
}
