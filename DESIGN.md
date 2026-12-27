# The interface

One idea carries it: **the line**. A small wing flies along a thin line that crosses every bar.
Warm (apricot) means it is the person's turn: their voice keeps the wing up, and when they go
quiet it glides to a mark and lands exactly when the microphone stops. Cool (sky) means Airglide
is flying: the line is then the whole task on a time axis, with a mark for each step at the moment
it happened. Opened, the line bends down and becomes the list of steps. A question is a fork.

## Rules

- Warm = the person's turn. Cool = Airglide works, links, selection, the main button of a window.
  Amber = something works worse than it should. Red = it failed. Colour is never decoration, and
  never the only sign: there is always a word or a shape too.
- No boxes round groups, no lines between rows. Space groups things.
- One strong button (`primary` or `warm`) per view.
- Nothing moves unless something is happening. "По-малко движение" (`T.calm`) stops even that.
- Texts: Bulgarian, "ти", short plain sentences, no exclamation marks, no emoji, no capitals for
  whole words. Labels are what the person orders ("Слушай пак след отговор"), descriptions are
  Airglide talking ("Пропускам чужди гласове"). Quotes „ “. Decimals with a comma: 2,5 s.
- Every problem says what still works and has a button that fixes it.

## Parts (`airglide/ui/`)

| file | what |
|---|---|
| `theme.py` | `T`: colours `T.c("t1")`, type `T.font("title")`, sizes `T.px()`, `T.line()`, `T.calm`, `T.changed` |
| `icons.py` | `icons.paint(p, "mic", "t2", x, y, 20)`, the wing, app and tray icons, icons of their apps |
| `widgets.py` | text (`Line`, `Para`), `Button`, `IconButton`, `Switch`, `Segmented`, `Select`, `Field`, `Chip`, `Row`, `Strip`, `SettingRow`, `ChoiceCard`, `Group`, `Rule`, `Dot`, `Flow`, `Scroll`, `Copy`, `Keys`, `Menu`, `Window` |
| `airline.py` | `AirLine`: the line in all its modes |
| `richtext.py` | `Answer` (light markdown, no HTML, nothing loaded), `Steps` (steps on a spine) |
| `view.py` | what the bar should show for a state, as plain data (no Qt, tested) |
| `bar.py` | the bar that shows a view; its width grows with the text size (580 px at 100%) |
| `place.py` | asks the desktop to put the bar in its place, from a thread |
| `messages.py` | errors and limits: title, what still works, which button |
| `pointer.py`, `tray.py` | the marker on screen; tray icon and the menu |
| `history_win.py`, `settings_win.py`, `check_page.py`, `voice_win.py`, `voice_parts.py`, `help_win.py`, `welcome_win.py` | the windows |

Text: `Para(role=…, color=…)` for anything that wraps, `Line` for one line. Roles: display 28/600,
title 20/600, lead 17/600, speech 17, bar 15/600, body 15, ui 14, label 14/500, strong 14/600,
button 13/600, meta 13, metaStrong 13/600, small 12/500, time 12, key 12/500. Colours: t1 main,
t2 secondary, t3 quiet; card, win, raised, hover, hair; air/airText/airFill/onAir, sun/sunText/
sunFill/onSun, warn, bad, ok and their `…Wash`. Spacing on a grid of 4. Radii: card 24, choice
card 14, row 10–12, button 10, keycap 6.

Qt's own widgets (`Field`, `ThinBar`, `Menu`) carry their style sheet themselves; there is none for the
whole app, because Qt then walks every widget at each change of the theme.

To look at a change: `python tests/shots.py <folder> [dark|light] [1.0-1.3]` draws every window with
made-up data.

## The host

Windows get one object, the controller (`app.Airglide`). They use only this of it:

```python
host.settings                      # config.Settings; save with host.settings.save()
host.listener                      # speech.Listener: .cloud, .cloud_error, .engine_now(), ._model, .model_size
host.shortcuts_ok                  # {"toggle": bool, "talk": bool}; host.read_keys() looks again (any thread)
host.desktop_w, host.desktop_h
host.busy() -> bool                # a task is running or waiting
host.changed(what)                 # after saving a setting: "speech" (recognition, keys, words, voice), "agents"
                                   # (which Claude, model, effort, consent), "look" (theme, text, motion), "live" (read
                                   # on use: nothing to restart). Costly restarts wait for a pause and for the task.
host.open_settings(page="")        # page ids: listen, voice, speech, think, reply, consent, look, keys, check
host.open_voice(), host.open_help(), host.open_history(entry=None), host.open_welcome()
host.reset_bar_position()
host.try_it(text, send=False)      # the bar with this text in the field, or sent at once
host.repeat(text)                  # ask it again
host.resume(entry)                 # go on from an entry of the history: the bar, with it as context
host.talk()                        # start or finish a dictation
```

All of it is called on the interface thread. Anything slow (network, screenshots, D-Bus, keyring)
runs in a thread and comes back with a Qt signal.
