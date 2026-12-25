---
name: airglide
description: Hand a task to Airglide, the desktop assistant on this computer, which does it in the real GUI — clicks, types, reads windows and web pages, uses apps and sites where the person is already logged in (web consoles, dashboards, email, stores, settings dialogs, another T3 Code thread) — and get a written report back. Use it whenever work needs the desktop or a logged-in browser and there is no CLI or API for it, or to check what is actually on screen. `airglide run "task" --context-file notes.md`.
---

# Airglide: desktop work by a separate instance

Airglide runs on the person's desktop (KDE Plasma on Linux, or macOS). `airglide run` starts a
**fresh instance** of it (its own Claude conversation with desktop tools, apart from the person's
voice requests) that does your task and returns a report. You can deploy one whenever a step needs
the GUI; you do not need to ask the person first unless the step itself needs their approval.

## When to use it

- A web console or dashboard with no API at hand, where the person is logged in (Google Play
  Console, App Store Connect, Cloudflare, Firebase, analytics, banking-style portals: *read only
  unless asked*).
- Desktop apps: settings dialogs, Thunderbird/mail, file managers, an emulator window, a design tool.
- Checking what a page or app really shows (after a deploy, a UI change, an error dialog).
- Reading or writing in another T3 Code thread is better done with your own T3 tools when you have them.

Do not use it for what a shell command, an API or your own tools can do: it is slower and moves
the person's mouse and keyboard.

## How

```bash
airglide run "Open the Play Console, app OffLoad → Release overview. Report the status of the latest production release and any policy warnings, word for word." \
  --context "We just uploaded build 42 (versionCode 42) to the production track." \
  --timeout 540
```

- `--context TEXT` / `--context-file FILE` (repeatable, `-` = stdin): everything the instance
  needs. It knows nothing about your conversation: give URLs, names, exact text to type, what
  success looks like, and what to bring back (values, messages, screenshots).
- It waits up to `--timeout` seconds (default 540, below the 10-minute limit of a tool call)
  and prints the report. Exit code: 0 done, 2 needs input, 3 still running, 1 other.
- Long tasks: `airglide run "..." --no-wait` prints the run id; then
  `airglide runs wait <id> --timeout 540` as many times as needed (or run the first command in
  the background with a long timeout).
- Follow-up in the **same instance** (it remembers what it saw and did):
  `airglide run --continue <id> "Now open the warning and copy its full text."`
  — also how to answer its question when the status is "needs input".
- `airglide runs list`, `airglide runs show <id> [--full]`, `airglide runs stop <id>`.

## What you get back

Each run has a folder `~/.local/share/airglide/runs/<id>/`:

- `report.md` — status, the result (its answer to you), every step and its thinking, and how to continue
- `screen.png` — the screen when it finished (look at it to verify)
- `task.md` — the task and context exactly as you handed them over
- `run.json` — the machine-readable state

Keep the run id in your notes or your answer to the person, so the work can be traced and continued.

## Good to know

- There is one desktop: runs wait in line behind whatever Airglide is doing (the person's own
  requests too). The person sees a bar with "🤖 Задача от T3" and the live steps, and can stop it.
- The instance asks the person (a dialog on the bar) before anything that cannot be undone and was
  not asked for. Say explicitly in the task if it may submit, send, publish or delete.
- It does not type passwords or secrets it was not given; never put secrets in the task.
- If Airglide is not running, `airglide run` starts it. If the command is missing, Airglide is not
  installed on this computer.
