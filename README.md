# Claudbar

Your Claude Code sessions on the KDE Plasma 6 panel. See at a glance which session is working, which one is waiting for you and which one has finished, how full its context is, how much of your plan's limits you have used, and what it cost. One click takes you to the chat that needs you.

![Claudbar on the panel](docs/panel.png)

When a session asks for permission or asks you a question, its spark turns amber and blinks, and the bar gets an amber outline:

![A session waiting for you](docs/waiting.png)

A click on the bar opens the list of recent sessions and your limits:

![The session list](docs/popup.png)

*Unofficial community project, not affiliated with or endorsed by Anthropic.*

## Features

- **A spark per session.** Clay and turning while it works, amber and blinking while it waits for you, red when its turn failed, sage when it is done. The current session's spark is the larger one. Finished sessions fade out after 5 minutes; the latest one stays.
- **Waiting for a background task.** A session whose turn is over but which left something running (tests in a background shell, a subagent, a scheduled wake-up) is not done: it shows as a blue ring with what it waits for (`waiting for a task · 4 min · Run the tests`) until the task wakes it.
- **What the session is doing.** Its name, state and current step (`working · 2 min · Bash: Run the tests`), how many subagents it runs, its context usage and cost. The bar shows the most urgent session: waiting first, then failed, working, waiting for a task, and the latest.
- **Notifications.** A desktop notification when a session starts waiting for you or fails while Claude's window is not in front.
- **Plan limits.** The 5-hour and weekly usage, with the time until each resets. Values turn amber past 80% and red past 95%.
- **One click to the chat.** While a session waits, a click on the bar opens that chat in the Claude desktop app, bringing the window back if it was minimized.
- **The session list.** Sessions from the last 10 minutes (at least 3). Click a row to open its chat, pin a session to the bar, or give it a short name. *Clear* hides the finished ones; sessions still going stay, and so does the latest one when nothing is going.
- **Voice conversation.** A microphone tile at the bar's left: a click goes back to your one voice conversation and starts a call in it at once; holding the tile starts a new conversation (a Code session in a folder kept for voice, filed by the mod under a sidebar section named after that folder), which from then on is the one. A new session is made with a short message first ("reply with one word"), since the app writes a call's words to the session transcript only once the session exists; then the app's *Talk to Claude* button is pressed over the desktop's accessibility bus (AT-SPI), with no pointer or keys involved, so Claude has to run with `--force-renderer-accessibility`. It is quick and stays out of sight: with the pointer on the tile the page gets ready before the click (Claude back below the other windows, on the voice conversation; undone after 4 s without a click), so a click mostly just presses the button. A KWin script puts Claude's window below the other windows (back from minimized: a minimized window renders no page) and gives the focus straight back if the app takes it; afterwards the window is put back and minimized again if it was. If Claude's window is the one in use, the call shows there (the app runs calls only in its main window and ends a call whose page goes out of view). During the call the tile is red with a breathing ring, a click on it hangs up, and a bubble above it shows the whole call (scrolled with the wheel; it keeps to the newest line until you scroll up), read from the transcript's `voice_call_talk` entries ~0.1–0.25 s after each is said, and your words also while you say them: the app shows them in the call's prompt box as they are recognized but hides them from the accessibility bus, so `caption.py` reads them off Claude's window image (KWin renders that one window for `capture/claudbar-capture`, a small root-owned program that refuses any other window and asks nothing, installed with `sudo capture/install.sh`; Tesseract with the Polish model, only when that strip changed, all on the computer) while the call's page is shown; Claude's newest reply shows word by word at the pace of speech. The tile goes off about a second after the call ends. Calls are silent by default, as OpenAI's Skydive works: Claude's voice is muted for the call (its sound streams in PipeWire, `wpctl`; your microphone stays on) and the bubble shows the model's written answers at once instead of the spoken filler; `CLAUDBAR_VOICE_SILENT=0` keeps the voice. Quick commands skip the model: when a whole sentence is one short command (pause, play, next, previous, louder, quieter, mute, open an app, show a window; in Polish), `fastpath.py` does it ~0.1 s after you say it, through MPRIS, PipeWire or KWin, and the voice folder's instructions tell the model to only answer "done". A conversation past 60k tokens of context starts anew on the next click (`CLAUDBAR_VOICE_CONTEXT`), since a long context slows every answer.
- **Out of the way.** The widget, the microphone tile included, hides while Claude is closed and takes no space on the panel.

## Install

You need KDE Plasma 6 and Claude Code (the CLI or the desktop app's Code tab). With Python 3 a chat opens instantly; without it Claudbar falls back to `xdg-open`, which takes about a second.

**1. The widget**

```bash
git clone https://github.com/siw0o0/claudbar.git
cd claudbar
./install.sh
```

Right-click the panel, choose *Add Widgets…*, search for **Claudbar** and drag it onto the panel.

**2. The Claude Code plugin** that feeds it

In a terminal session (`claude`):

```
/plugin install claudbar --marketplace siw0o0/claudbar
```

Answer `y` to add the marketplace and pick the user scope. From a shell:

```bash
claude plugin install claudbar --marketplace siw0o0/claudbar
```

In the desktop app, where `/plugin` does not run: click **+** next to the prompt box, then **Plugins**, **Add marketplace** with `siw0o0/claudbar`, then **Add plugin**.

New sessions pick the plugin up. Restart open sessions, or the desktop app, to see them on the panel.

## Settings

Right-click the widget and choose *Configure Claudbar…*

- **Width**: the bar's fixed width on the panel, so it never jumps as names and times change. It never goes below what the meters need; a wider bar shows more of what a session is doing.
- **Compact**: percentages only, without the bars. On a small screen (a laptop's) the bar turns compact and narrower by itself; this can be turned off.
- **Cost**: show or hide the session's API-equivalent cost.
- **Notifications**: notify when a session waits for you or fails.
- **Voice**: the microphone tile, and the folder voice conversations start in (empty: `~/Voice conversations`, translated with the system language).
- **Look**: the Claude style (on by default) with a warm dark bar and list, sparks, serif session names and clay and kraft accents. Turned off, Claudbar follows your Plasma theme and shows plain blue, orange and green dots. The Tiles option puts each part of the bar on its own coloured tile (navy session, lavender context, plum and crimson limits, lime cost) in normal-size text, to match the Tiles theme of the Wydma desktop widget.

Session names come from the conversation's title (its first words on the bar, all of it in the list), or the project folder until there is a title.

## How it works

Everything stays on your machine.

1. **The plugin** (`mod/`) listens to Claude Code's session events and writes each session's state to `~/.cache/claudbar/sessions/<id>.json` and your plan's limits to `~/.cache/claudbar/usage.json`. It only observes: it never calls the model, so it costs no tokens, and it needs no login or API key.
2. **The widget** (`plasmoid/`) reads those files, and only when their modification times change. It finds the Claude desktop app through its tray icon on D-Bus, and opens chats through the app's `claude://code/continue` links. Terminal sessions have no chat in the app; they show on the bar while they work or wait.

Cost is the API-equivalent price Claude Code reports, not what a subscription charges.

While a session is busy the plugin rewrites its file once a minute. A session whose process died without saying so (a crash, a kill) stops doing that, and the widget drops it after three minutes.

The plugin has tests: `claude plugin test mod`.

## Notes

- **Panel Colorizer** overrides the text colour of panel widgets. To keep Claudbar's colours, add a global override for Claudbar with fallback turned off.
- **Languages**: English, and Polish when the system locale is Polish. Translations live in `plasmoid/contents/ui/tr.js`; a new language is one more catalog there.

## See also

[Wydma](https://github.com/siw0o0/wydma), a desktop widget for Plasma 6 that shows the same Claude limits next to a clock, system meters, power and VPN.

## Uninstall

```bash
./install.sh remove
```

Then run `/plugin uninstall claudbar` in Claude Code. You can delete `~/.cache/claudbar`.

## License

Claudbar is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version. See [LICENSE](LICENSE).

Copyright (C) 2026 siw0o0
