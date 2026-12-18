.pragma library

// Translations without a gettext build step: English is the source, others by locale prefix.
var catalogs = {
    pl: {
        "No active session": "Brak aktywnej sesji",
        "New conversation": "Nowa rozmowa",
        "no session": "bez sesji",
        "waiting for approval": "czeka na zgodę",
        "waiting for you": "czeka na ciebie",
        "Width": "Szerokość",
        "General": "Ogólne",
        "Width of the bar on the panel, in grid units. It never goes below what the meters need.": "Szerokość paska na panelu w jednostkach siatki. Nigdy nie spada poniżej tego, czego potrzebują liczniki.",
        "Percentages only, without the bars": "Same procenty, bez pasków",
        "working": "pracuje",
        "waiting for a task": "czeka na zadanie",
        "failed": "błąd",
        "%1 agents": "agenci: %1",
        "in the background: %1": "w tle: %1",
        "Open the folder": "Otwórz folder",
        "Dictate a note": "Podyktuj notatkę",
        "Dictating: click to finish": "Dyktujesz: kliknij, by zakończyć",
        "Writing down…": "Zapisuję…",
        "Dictation": "Dyktowanie",
        "Command run by the dictation button (empty: no button)": "Polecenie przycisku dyktowania (puste: bez przycisku)",
        "State file of the dictation tool": "Plik stanu narzędzia do dyktowania",
        "Open a terminal here": "Otwórz tu terminal",
        "workflow: %1": "workflow: %1",
        "Compact by itself on a small screen": "Sam przechodzi w kompaktowy na małym ekranie",
        "Cost": "Koszt",
        "Show what the session would cost on the API": "Pokazuj, ile sesja kosztowałaby w API",
        "Notifications": "Powiadomienia",
        "Notify when a session waits for you or fails": "Powiadamiaj, gdy sesja czeka na ciebie albo kończy się błędem",
        "Claude is waiting for you": "Claude czeka na ciebie",
        "Claude needs your approval": "Claude czeka na zgodę",
        "The turn ended with an error": "Tura zakończyła się błędem",
        "done": "gotowe",
        "question read": "pytanie przeczytane",
        "now": "teraz",
        "%1 ago": "%1 temu",
        "Context": "Kontekst",
        "5 h": "5 h",
        "Week": "Tydzień",
        "Pin to the panel": "Przypnij na pasku",
        "Unpin from the panel": "Odepnij z paska",
        "Rename": "Zmień nazwę",
        "Clear": "Wyczyść",
        "Hide finished sessions; those still going stay": "Ukrywa zakończone sesje; trwające zostają",
        "Compact": "Kompaktowy",
        "Look": "Wygląd",
        "Claude style: warm colours and a spark per session": "Styl Claude: ciepłe kolory i iskierka dla każdej sesji",
        "Tiles: one graphite island of joined segments, with folder and terminal buttons": "Kafle: jedna grafitowa wyspa zespolonych segmentów, z przyciskami folderu i terminala"
    }
};

var catalog = catalogs[Qt.locale().name.split("_")[0]] || {};

function tr(text) {
    var out = catalog[text] || text;
    for (var i = 1; i < arguments.length; i++)
        out = out.replace("%" + i, arguments[i]);
    return out;
}

// "2 agents" with the noun in the locale's plural form; nouns: agent, workflow, command, monitor, task, wake.
var nouns = {
    en: { agent: ["agent", "agents"], workflow: ["workflow", "workflows"], command: ["command", "commands"],
          monitor: ["monitor", "monitors"], task: ["task", "tasks"], wake: ["wake-up", "wake-ups"] },
    pl: { agent: ["agent", "agenty", "agentów"], workflow: ["workflow", "workflowy", "workflowów"],
          command: ["polecenie", "polecenia", "poleceń"], monitor: ["monitor", "monitory", "monitorów"],
          task: ["zadanie", "zadania", "zadań"], wake: ["wybudzenie", "wybudzenia", "wybudzeń"] }
};

function count(n, noun) {
    var lang = Qt.locale().name.split("_")[0];
    var forms = (nouns[lang] || nouns.en)[noun];
    if (lang !== "pl") return n + " " + forms[n === 1 ? 0 : 1];
    var tens = n % 100, ones = n % 10;
    return n + " " + forms[n === 1 ? 0 : ones >= 2 && ones <= 4 && (tens < 12 || tens > 14) ? 1 : 2];
}
