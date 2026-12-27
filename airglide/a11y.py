"""Buttons, links and fields by name, from the apps' accessibility tree (AT-SPI).

Finding "Изпрати" here takes a fraction of a second and needs no screenshot, and pressing it
through its accessible action is exact. Apps only fill in the tree while accessibility is on
(enable()); Firefox/Zen and Electron apps read that when they start, so they need a restart once.

On Wayland the extents an app reports are relative to its own window, so they are moved by the
window's client origin from KWin.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import select
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

MAC = sys.platform == "darwin"   # there: macOS Accessibility (airglide.mac.ax) instead of AT-SPI

ROLES = {"button", "menu button", "switch", "push button", "toggle button", "link", "menu item", "check menu item", "radio menu item",
         "page tab", "check box", "radio button", "list item", "entry", "password text", "combo box",
         "tree item", "table cell", "menu", "spin button", "slider", "heading", "image", "icon",
         "push button menu", "text", "editbar", "section", "label"}
# What a person would call "clicking on X", in order of preference.
CLICKABLE = {"button", "menu button", "switch", "push button", "toggle button", "link", "menu item", "check menu item", "radio menu item",
             "page tab", "check box", "radio button", "list item", "combo box", "tree item",
             "push button menu", "menu", "table cell"}
FIELDS = {"entry", "password text", "combo box", "spin button", "text", "editbar"}
MAX_NODES = 4000

_lock = threading.Lock()


@dataclass
class Elem:
    role: str
    name: str
    x: float          # desktop (logical) pixels, centre
    y: float
    w: float
    h: float
    acc: object = field(repr=False, default=None)     # (helper process, number); on a Mac its AXUIElement
    actions: tuple = ()

    def label(self) -> str:
        return f"{self.role} «{self.name}»"


def available() -> bool:
    try:
        if MAC:
            from .mac import ax
            return ax.trusted()
        return importlib.util.find_spec("pyatspi") is not None    # never loaded here: see atspi.py
    except Exception:
        return False


def enable() -> bool:
    """Turn accessibility on for the session (apps started from now on fill in their trees;
    Qt apps also start at once)."""
    if MAC:
        return True   # Chromium apps are woken one by one (ax.wake)
    try:
        import dbus
        bus = dbus.SessionBus()
        o = bus.get_object("org.a11y.Bus", "/org/a11y/bus")
        props = dbus.Interface(o, "org.freedesktop.DBus.Properties")
        if not bool(props.Get("org.a11y.Status", "IsEnabled")):
            props.Set("org.a11y.Status", "IsEnabled", dbus.Boolean(True))
        return True
    except Exception:
        return False


def norm(text: str) -> str:
    t = (text or "").lower().replace("ё", "е")
    t = re.sub(r"[\"'„“”«»`’()\[\]{}:;,.!?…]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


class _Helper:
    """The process that asks the apps (atspi.py): started when needed, gone when idle."""
    PATIENCE = 25        # seconds for one answer; each app has 1.5 s for each small question

    def __init__(self):
        self._lock = threading.Lock()
        self._p: subprocess.Popen | None = None
        self._buf = b""

    def _start(self) -> None:
        root = str(Path(__file__).resolve().parent.parent)
        self._p = subprocess.Popen([sys.executable, "-m", "airglide.atspi"], cwd=root, bufsize=0,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def _stop(self) -> int | None:
        """Its exit code if it had left by itself: 0 after being idle."""
        p, self._p, self._buf = self._p, None, b""
        if p is None:
            return None
        for f in (p.stdin, p.stdout):
            f.close()
        try:
            return p.wait(0.5)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            return None

    def _line(self) -> bytes:
        end, fd = time.monotonic() + self.PATIENCE, self._p.stdout.fileno()
        while b"\n" not in self._buf:
            if not select.select([fd], [], [], max(0.0, end - time.monotonic()))[0]:
                raise TimeoutError
            data = os.read(fd, 1 << 16)
            if not data:
                raise EOFError
            self._buf += data
        line, _, self._buf = self._buf.partition(b"\n")
        return line

    def ask(self, do: str, of: int | None = None, **q):
        """The answer; None when there is none. of: the process that knows this element."""
        with self._lock:
            for _ in range(2):           # it may have just left, or been brought down by an odd app
                if of is not None and (self._p is None or self._p.pid != of):
                    return None
                try:
                    if self._p is None:
                        self._start()
                    self._p.stdin.write(json.dumps({"do": do, **q}).encode() + b"\n")
                    got = json.loads(self._line())
                    if "error" in got:
                        print(f"accessibility: {do}: {got['error']}", file=sys.stderr, flush=True)
                    return got.get("ok")
                except TimeoutError:
                    print(f"accessibility: no answer to “{do}”", file=sys.stderr, flush=True)
                    self._p.kill()
                    self._stop()
                    return None
                except (OSError, EOFError, ValueError):
                    code = self._stop()
                    if code == 0:
                        continue
                    print(f"accessibility: its process ended ({code})", file=sys.stderr, flush=True)
                    if of is not None:
                        raise RuntimeError("The accessibility helper stopped in the middle: look at the window to "
                                           "see whether it was pressed.")
            return None


_helper = _Helper()


def elements(win: dict, query: str = "", role: str | None = None) -> list[Elem]:
    """What can be seen in window `win` (a kwin window dict), in reading order; with `query`,
    only what is named like it."""
    if MAC:
        from .mac import ax
        with _lock:
            return ax.elements(win, 2.5)
    got = _helper.ask("elements", win=_plain(win), query=query, role=role) or []
    return [Elem(*e[:6], acc=tuple(e[6:])) for e in got]


def _plain(win: dict) -> dict:
    return {k: win.get(k) for k in ("app", "title", "pid", "x", "y", "cx", "cy") if win.get(k) is not None}


def score(e: Elem, query: str) -> float:
    q, n = norm(query), norm(e.name)
    if not q or not n:
        return 0.0
    if n == q:
        s = 100.0
    elif n.startswith(q + " ") or n.endswith(" " + q):
        s = 80.0
    elif re.search(rf"(^| ){re.escape(q)}( |$)", n):
        s = 65.0
    elif q in n:
        s = 45.0
    elif all(w in n for w in q.split()):
        s = 35.0
    else:
        return 0.0
    if e.role in CLICKABLE:
        s += 10
    elif e.role in FIELDS:
        s += 5
    s -= min(len(n) - len(q), 60) / 10   # the shorter, closer name wins a tie
    return s


def find(win: dict, query: str, role: str | None = None) -> list[Elem]:
    found = [(score(e, query), i, e) for i, e in enumerate(elements(win, query, role)) if not role or role in e.role]
    found = [t for t in found if t[0] > 0]
    found.sort(key=lambda t: (-t[0], t[1]))
    return [e for _, _, e in found]


def in_window(e: Elem, win: dict) -> bool:
    """False for a row that is scrolled out of view: a click there would land on something else."""
    if not win.get("w") or not win.get("h"):
        return True
    return win["x"] <= e.x <= win["x"] + win["w"] and win["y"] <= e.y <= win["y"] + win["h"]


def press(e: Elem) -> bool:
    """Press it through its own action (no pointer needed), or through the button it is the
    label of. False if none worked: then click its centre instead."""
    if MAC:
        from .mac import ax
        return ax.press(e)
    pid, number = e.acc
    return bool(_helper.ask("press", of=pid, number=number))


def focus(e: Elem) -> bool:
    if MAC:
        from .mac import ax
        return ax.focus(e)
    pid, number = e.acc
    return bool(_helper.ask("focus", of=pid, number=number))


def text_of(win: dict, limit: int = 12000, budget: float = 4.0, whole_page: bool = False) -> str:
    """The readable text a window shows (page, chat, document), in reading order, one block per
    line: headings marked with #, fields with their value, pictures as [image: …]. For a browser,
    only the page. whole_page: also the parts of the page scrolled out of view.
    '' when the app exposes none."""
    if MAC:
        from .mac import ax
        with _lock:
            return ax.text_of(win, limit, budget)
    return _helper.ask("text", win=_plain(win), limit=limit, budget=budget, whole_page=whole_page) or ""


def describe(elems: list[Elem], to_image=None, limit: int = 150) -> str:
    lines = []
    for e in elems[:limit]:
        x, y = to_image(e.x, e.y) if to_image else (round(e.x), round(e.y))
        lines.append(f"- {e.role} «{e.name}» at ({x}, {y})")
    more = len(elems) - limit
    if more > 0:
        lines.append(f"… and {more} more (narrow it down with query)")
    return "\n".join(lines)
