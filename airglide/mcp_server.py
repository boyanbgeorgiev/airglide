"""Backend 2's tools: an MCP server (stdio) that Claude Code starts for each request.

It runs the same actions as the API backend, and reaches the running Airglide
over D-Bus for the bar (status, confirmation, pointer, the person's app).
"""
from __future__ import annotations

import base64
import json
import queue
import sys
import threading
import traceback

from . import desktop, kwin
from .actions import Cancelled, Env, Executor, ToolError
from .plat import fit

# Claude Code passes images up to 2000 px on as they are; checked: coordinates come back exact.
MAX_EDGE = 2000


def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


INT = {"type": "integer"}
LOOK = {"type": "boolean", "description": "Also return a screenshot taken just after, instead of a separate screenshot call."}
STEP_TOOLS = ["click", "click_element", "key", "type_text", "scroll", "drag", "mouse_move", "open_url",
              "open_app", "switch_to_app", "wait", "screenshot", "find_elements", "read_text", "clipboard"]
TOOLS = [
    ("screenshot", "Capture the whole desktop (all screens). All x/y coordinates in other tools are pixels in the latest screenshot.", _obj({}, [])),
    ("zoom", "Look closer: returns a sharper crop of a region of the latest screenshot (corners in screenshot pixels).",
     _obj({"x0": INT, "y0": INT, "x1": INT, "y1": INT}, ["x0", "y0", "x1", "y1"])),
    ("find_elements", "List the buttons, links, tabs, menu items and fields a window shows, by name, from its accessibility tree (fast; no screenshot needed). query narrows it to names like that. Without window: the app the person works in.",
     _obj({"query": {"type": "string"}, "window": {"type": "string", "description": "App name or part of a title, e.g. 'Zen'"}}, [])),
    ("read_text", "Read the text a window shows (a web page, chat, email, document, form), in reading order, through the accessibility tree: faster and more exact than reading a screenshot, and it gets long text whole. For a browser it reads the page; whole_page also reads the parts scrolled out of view (instead of scrolling to read). Without window: the app the person works in.",
     _obj({"window": {"type": "string", "description": "App name or part of a title, e.g. 'Zen'"},
           "whole_page": {"type": "boolean"}, "max_chars": {"type": "integer", "minimum": 500, "maximum": 40000}}, [])),
    ("clipboard", "Read the clipboard, or with text put that text on it (for the person to paste, or to check what was copied).",
     _obj({"text": {"type": "string"}}, [])),
    ("click_element", "Press a button, link, tab, menu item or checkbox by its visible name (or focus a field by its label), through the accessibility tree: faster and more exact than a screenshot and click. Fails if nothing has that name; then take a screenshot and click by position.",
     _obj({"name": {"type": "string", "description": "Its visible text or label, e.g. 'Изпрати', 'Compose', 'Save'"},
           "window": {"type": "string", "description": "App name or part of a title; default: the app the person works in"},
           "role": {"type": "string", "description": "Optional: 'button', 'link', 'page tab', 'menu item', 'entry'…"},
           "index": {"type": "integer", "minimum": 1, "description": "Which match, when several have that name"},
           "screenshot_after": LOOK}, ["name"])),
    ("steps", "Do several actions in a row in one call (for example open_url, wait, click_element, type_text, key). Stops at the first that fails and says which. Use it when you already know the next actions, to save round trips.",
     _obj({"steps": {"type": "array", "minItems": 1, "maxItems": 12, "items": _obj({
         "tool": {"type": "string", "enum": STEP_TOOLS},
         "args": {"type": "object", "description": "The arguments that tool takes"}}, ["tool"])},
         "screenshot_after": LOOK}, ["steps"])),
    ("click", "Click at a point (screenshot pixels).", _obj({
        "x": INT, "y": INT, "button": {"type": "string", "enum": ["left", "right", "middle"]},
        "clicks": {"type": "integer", "minimum": 1, "maximum": 3},
        "modifiers": {"type": "string", "description": "Keys held during the click, e.g. 'ctrl' or 'ctrl+shift'."},
        "screenshot_after": LOOK},
        ["x", "y"])),
    ("drag", "Press the left button at one point, move to another, release.",
     _obj({"from_x": INT, "from_y": INT, "to_x": INT, "to_y": INT}, ["from_x", "from_y", "to_x", "to_y"])),
    ("mouse_move", "Move the pointer without clicking.", _obj({"x": INT, "y": INT}, ["x", "y"])),
    ("scroll", "Scroll the mouse wheel, optionally over a point.", _obj({
        "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
        "amount": {"type": "integer", "minimum": 1, "maximum": 30}, "x": INT, "y": INT,
        "screenshot_after": LOOK}, ["direction"])),
    ("type_text", "Type text into the focused field of the window in front (pasted through the clipboard, so any language works). Pass window (app name, e.g. 'Zen' for anything in the browser) to make sure it goes there: it is brought to the front and checked first. The result says which window got it.",
     _obj({"text": {"type": "string"}, "window": {"type": "string"}, "screenshot_after": LOOK}, ["text"])),
    ("key", "Press a key or shortcut, xdotool style: 'Return', 'Escape', 'ctrl+t', 'alt+Left', 'super'. Pass window (app name) to make sure it goes to that app.",
     _obj({"combo": {"type": "string"}, "repeat": {"type": "integer", "minimum": 1, "maximum": 50},
           "window": {"type": "string"}, "screenshot_after": LOOK}, ["combo"])),
    ("open_url", "Open a web address in a new tab of the person's browser (Zen) and bring Zen to the front. Use this for every website or link instead of typing addresses. A bare domain gets https://; plain words become a Google search.",
     _obj({"url": {"type": "string"}, "screenshot_after": LOOK}, ["url"])),
    ("open_app", "Start an installed application by name (e.g. 'Zen', 'kcalc', 'Dolphin', 'Viber', 'калкулатор'); brings it to the front if already open.",
     _obj({"name": {"type": "string"}}, ["name"])),
    ("switch_to_app", "Bring an open window to the front by app name or part of its title.",
     _obj({"name": {"type": "string"}}, ["name"])),
    ("wait_until_done_speaking", "Only for a message whose text the person is still dictating (email, chat, post): call this right before its final send click or key. It returns after a short pause in their speech (or when the microphone is off) and fails if they said more meanwhile; then complete the text first. Never use it for ordinary actions. t3_start_task and t3_send wait by themselves.", _obj({}, [])),
    ("list_windows", "List open windows (app, title, active, bounds in screenshot pixels), topmost first.", _obj({}, [])),
    ("point_at", "Show the person where something is: a pointer with a short label at a point (screenshot pixels), without clicking.",
     _obj({"x": INT, "y": INT, "label": {"type": "string"}}, ["x", "y", "label"])),
    ("confirm_with_user", "Ask the person to approve a consequential action first (sending, deleting, buying, submitting, closing unsaved work, changing settings). Returns 'approved' or 'declined'.",
     _obj({"question": {"type": "string"}}, ["question"])),
    ("wait", "Wait for something to load.", _obj({"seconds": {"type": "number", "maximum": 15}}, ["seconds"])),
    ("laptop_context", "What is going on on the laptop: open windows, T3 Code projects (with paths and git state) and recent T3 Code threads, recently used files. Call it when a request refers to their projects, recent work or files, instead of hunting on screen.",
     _obj({}, [])),
    ("t3_start_task", "Hand a task to the T3 Code agent (the person's coding-agent app) as a new thread in one of its projects. Use ONLY when the person explicitly asks to give the task to the agent / T3 Code (e.g. \"направи тази задача и я прати на агента\"); never for browser or desktop tasks, which you do yourself in Zen.",
     _obj({"project": {"type": "string", "description": "T3 Code project name, from laptop_context"},
           "message": {"type": "string", "description": "The task for the coding agent, self-contained"}}, ["project", "message"])),
    ("t3_wait", "Show a T3 Code thread to the person (it opens in the T3 Code app so they can watch) and wait until it has finished the work you gave it, then get the agent's final answer (or learn that it is waiting for the person's input). Use it after t3_start_task / t3_send whenever the rest of the request depends on the result, then carry on with the remaining steps yourself, using the answer (for example files it made). Blocks up to `minutes` (default 60) and shows the agent's progress to the person meanwhile; if the thread is still working after that, call it again — never give up on a task the person is waiting for.",
     _obj({"thread": {"type": "string", "description": "Thread id from t3_start_task / t3_send, its title, or 'current' (open in T3 Code now)"},
           "minutes": {"type": "number", "minimum": 1, "maximum": 60}}, ["thread"])),
    ("t3_read", "Read a T3 Code thread directly: its status and latest messages (what the agent answered, what it asks), without opening or scrolling its window. thread 'current' = the one open in the T3 Code window now (\"this chat\").",
     _obj({"thread": {"type": "string", "description": "'current', a thread title or id"},
           "messages": {"type": "integer", "minimum": 1, "maximum": 40}}, ["thread"])),
    ("t3_send", "Send a follow-up message to an existing T3 Code thread (queued if it is busy). Use ONLY when the person explicitly asks to send something to the agent / that T3 Code thread. Simpler and safer than typing into its window for sending a message.",
     _obj({"thread": {"type": "string", "description": "Thread title or id from laptop_context, or 'current' (the thread open in T3 Code now)"},
           "message": {"type": "string"}}, ["thread", "message"])),
]


class _LazyInput:
    """Creates the virtual keyboard and mouse only when an action needs them."""

    def __init__(self, w, h):
        self._w, self._h, self._dev = w, h, None
        self.pos = None

    def __getattr__(self, name):
        if self._dev is None:
            from .inputdev import VirtualInput
            self._dev = VirtualInput(self._w, self._h)
            try:
                self._dev.pos = kwin.cursor()
            except Exception:
                pass
        return getattr(self._dev, name)


def make_executor() -> Executor:
    w, h = desktop.desktop_size()
    proxy = []

    def app():
        # The bar may start after this server, or be restarted: look it up when needed.
        if not proxy:
            proxy.append(kwin.app_proxy())
        return proxy[0]

    def ask(fn, fallback):
        try:
            return fn(app())
        except Exception:
            proxy.clear()
            return fallback() if callable(fallback) else fallback

    def focus_target():
        return ask(lambda a: json.loads(str(a.focusTarget())), lambda: kwin.active_window())

    env = Env(
        vin=_LazyInput(w, h), desktop_w=w, desktop_h=h,
        status=lambda t: ask(lambda a: a.status(t), None),
        confirm=lambda q: bool(ask(lambda a: a.confirm(q, timeout=600), False)),   # no bar: don't
        point=lambda x, y, label: ask(lambda a: a.point(x, y, label), None),
        focus_target=focus_target,
        target_info=lambda: ask(lambda a: json.loads(str(a.targetInfo())), None),
        dictation=lambda: ask(lambda a: json.loads(str(a.dictationState())), None),
        request_id=lambda: ask(lambda a: int(a.requestId()), None),
    )
    # With confirmations on, risky keys are confirmed here too (the model is also told to ask
    # first); with them off, everything is approved without asking.
    from .config import Settings
    return Executor(env, confirm_risky=Settings.load().confirm_risky, max_edge=MAX_EDGE)


def call(ex: Executor, name: str, args: dict) -> dict:
    try:
        parts = ex.do(name, args)
    except ToolError as e:
        return {"content": [{"type": "text", "text": str(e)}], "isError": True}
    except Cancelled:
        return {"content": [{"type": "text", "text": "Stopped by the person."}], "isError": True}
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}
    content = []
    for kind, value in parts:
        if kind == "image":
            content.append({"type": "image", "data": base64.b64encode(value).decode(), "mimeType": "image/jpeg"})
        else:
            content.append({"type": "text", "text": value})
    return {"content": content, "isError": False}


def main() -> None:
    out_lock = threading.Lock()

    def send(msg):
        with out_lock:
            sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    # Messages are read while a tool works, so that "stop" reaches it: the person's „Спри“ comes as
    # notifications/cancelled, or as the end of the input when Claude Code itself is gone.
    todo: queue.Queue = queue.Queue()
    now: dict = {"id": None, "ex": None}
    gone: set = set()                       # calls taken back
    lock = threading.Lock()

    def read():
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("method") == "notifications/cancelled":
                with lock:
                    mid = (msg.get("params") or {}).get("requestId")
                    gone.add(mid)
                    if now["ex"] is not None and mid == now["id"]:
                        now["ex"].cancel.set()
            elif msg.get("id") is not None:
                todo.put(msg)               # other notifications need nothing
        with lock:
            gone.add(None)
            if now["ex"] is not None:
                now["ex"].cancel.set()
        todo.put(None)

    threading.Thread(target=read, daemon=True).start()
    ex, request = None, None
    while (msg := todo.get()) is not None:
        method, mid = msg.get("method"), msg.get("id")
        if method == "initialize":
            version = (msg.get("params") or {}).get("protocolVersion", "2025-06-18")
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": version, "capabilities": {"tools": {}},
                "serverInfo": {"name": "airglide", "version": "0.2.0"}}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": [
                {"name": n, "description": fit(d), "inputSchema": s} for n, d, s in TOOLS]}})
        elif method == "tools/call":
            params = msg.get("params") or {}
            if ex is None:
                ex = make_executor()
            else:                      # „Питай, преди да изпратя…“ may have been switched meanwhile
                from .config import Settings
                ex.confirm_risky = Settings.load().confirm_risky
            with lock:
                if None in gone:            # nobody waits for this any more
                    break
                if mid in gone:
                    continue
                now.update(id=mid, ex=ex)
                ex.cancel.clear()
            if (r := ex._request()) != request:     # a "yes" is good for the request it was given in
                ex.confirmed, request = False, r
            result = call(ex, params.get("name", ""), params.get("arguments") or {})
            with lock:
                now.update(id=None)
            send({"jsonrpc": "2.0", "id": mid, "result": result})
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unknown method {method}"}})


if __name__ == "__main__":
    main()
