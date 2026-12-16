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
        "Tiles: session, context, limits and cost as coloured tiles": "Kafle: sesja, kontekst, limity i koszt jako kolorowe kafelki",
        "Voice conversations": "Rozmowy głosowe",
        "Voice": "Głos",
        "Microphone button that starts a new voice conversation": "Przycisk mikrofonu, który zaczyna nową rozmowę głosową",
        "Folder": "Folder",
        "New voice conversation": "Nowa rozmowa głosowa",
        "End the call": "Zakończ rozmowę",
        "You": "Ty",
        "Connecting…": "Łączę…",
        "Connecting… wait a moment": "Łączę… poczekaj chwilę",
        "Cancel": "Anuluj",
        "Click: talk": "Klik: rozmowa",
        "Hold: new conversation": "Przytrzymaj: nowa rozmowa",
        "%1 · %2. Reply with one word: ready.": "%1 · %2. Odpowiedz jednym słowem: gotowe.",
        "Claude is answering…": "Claude odpowiada…",
        "Call on · listening": "Rozmowa · słucham",
        "Call on · Claude is speaking": "Rozmowa · Claude mówi",
        "Call on · microphone off": "Rozmowa · mikrofon wyłączony",
        "The call did not start by itself: click Talk to Claude. To have it start, run Claude with --force-renderer-accessibility.": "Rozmowa nie zaczęła się sama: kliknij Talk to Claude. Żeby zaczynała się sama, uruchamiaj Claude z --force-renderer-accessibility.",
        "Where voice conversations start; the app's sidebar lists them under its name. Empty: %1": "Gdzie zaczynają się rozmowy głosowe; pasek boczny aplikacji grupuje je pod jego nazwą. Puste: %1"
    }
};

var catalog = catalogs[Qt.locale().name.split("_")[0]] || {};

function tr(text) {
    var out = catalog[text] || text;
    for (var i = 1; i < arguments.length; i++)
        out = out.replace("%" + i, arguments[i]);
    return out;
}
