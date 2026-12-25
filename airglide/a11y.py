"""Buttons, links and fields by name, from the apps' accessibility tree (AT-SPI).

Finding "Изпрати" here takes a fraction of a second and needs no screenshot, and pressing it
through its accessible action is exact. Apps only fill in the tree while accessibility is on
(enable()); Firefox/Zen and Electron apps read that when they start, so they need a restart once.

On Wayland the extents an app reports are relative to its own window, so they are moved by the
window's client origin from KWin.
"""
from __future__ import annotations

import re
import sys
import threading
import time
from dataclasses import dataclass, field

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
ACTIONS = ("click", "press", "jump", "activate", "toggle", "open", "select", "showmenu")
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
    acc: object = field(repr=False, default=None)
    actions: tuple = ()

    def label(self) -> str:
        return f"{self.role} «{self.name}»"


def available() -> bool:
    try:
        if MAC:
            from .mac import ax
            return ax.trusted()
        import pyatspi  # noqa: F401
        return True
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


def _app_for(win: dict):
    import pyatspi
    desk = pyatspi.Registry.getDesktop(0)
    pid = win.get("pid")
    want = norm(win.get("app", "")).split(".")[-1]
    by_name = None
    for app in desk:
        try:
            if pid and app.get_process_id() == pid:
                return app
            if want and norm(app.name) == want:
                by_name = app
        except Exception:
            continue
    return by_name


def _frame(app, win: dict):
    import pyatspi
    title = norm(win.get("title", ""))
    frames = []
    for i in range(min(app.childCount, 50)):
        try:
            c = app.getChildAtIndex(i)
            if c is not None:
                frames.append(c)
        except Exception:
            continue
    for c in frames:
        try:
            if title and norm(c.name) == title:
                return c
        except Exception:
            pass
    for c in frames:
        try:
            if c.getState().contains(pyatspi.STATE_ACTIVE):
                return c
        except Exception:
            pass
    for c in frames:
        try:
            if title and norm(c.name) and (norm(c.name) in title or title in norm(c.name)):
                return c
        except Exception:
            pass
    return frames[0] if len(frames) == 1 else None


def _elem(acc, ox: float, oy: float) -> Elem | None:
    import pyatspi
    try:
        role = acc.getRoleName()
        if role not in ROLES:
            return None
        name = (acc.name or "").strip()
        if not name:
            try:
                name = (acc.description or "").strip()
            except Exception:
                name = ""
        if not name and role not in FIELDS:
            return None
        ext = acc.queryComponent().getExtents(pyatspi.WINDOW_COORDS)
        if ext.width <= 0 or ext.height <= 0:
            return None
        actions = ()
        try:
            a = acc.queryAction()
            actions = tuple((a.getName(i) or "").lower() for i in range(a.nActions))
        except Exception:
            pass
        return Elem(role, name[:120], ox + ext.x + ext.width / 2, oy + ext.y + ext.height / 2,
                    ext.width, ext.height, acc, actions)
    except Exception:
        return None


def _matches(frame) -> list | None:
    """Everything showing, in one call, where the app supports it (GTK, Firefox, Chromium)."""
    import pyatspi
    try:
        col = frame.queryCollection()
        rule = col.createMatchRule(pyatspi.StateSet(pyatspi.STATE_SHOWING).raw(), col.MATCH_ALL,
                                   "", col.MATCH_NONE, [], col.MATCH_NONE, "", col.MATCH_NONE, False)
        return list(col.getMatches(rule, col.SORT_ORDER_CANONICAL, MAX_NODES, True))
    except Exception:
        return None


def _walk(frame, budget: float) -> list:
    import pyatspi
    out, queue, end = [], [frame], time.time() + budget
    while queue and len(out) < MAX_NODES and time.time() < end:
        node = queue.pop(0)
        try:
            if node is not frame and not node.getState().contains(pyatspi.STATE_SHOWING):
                continue
            out.append(node)
            n = min(node.childCount, 300)
            queue.extend(c for c in (node.getChildAtIndex(i) for i in range(n)) if c is not None)
        except Exception:
            continue
    return out


def elements(win: dict, budget: float = 2.5) -> list[Elem]:
    """What can be seen in window `win` (a kwin window dict), in reading order."""
    if MAC:
        from .mac import ax
        with _lock:
            return ax.elements(win, budget)
    with _lock:
        app = _app_for(win)
        if app is None:
            return []
        frame = _frame(app, win)
        if frame is None:
            return []
        ox, oy = win.get("cx", win.get("x", 0)), win.get("cy", win.get("y", 0))
        nodes = _matches(frame)
        if nodes is None:
            nodes = _walk(frame, budget)
        out, seen = [], set()
        for n in nodes:
            e = _elem(n, ox, oy)
            if e is None:
                continue
            key = (e.role, e.name, round(e.x), round(e.y))
            if key in seen:
                continue
            seen.add(key)
            out.append(e)
        return out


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
    found = [(score(e, query), i, e) for i, e in enumerate(elements(win))
             if not role or role in e.role]
    found = [t for t in found if t[0] > 0]
    found.sort(key=lambda t: (-t[0], t[1]))
    return [e for _, _, e in found]


def _do_action(acc) -> bool:
    try:
        a = acc.queryAction()
        names = [(a.getName(i) or "").lower() for i in range(a.nActions)]
        for want in ACTIONS:
            if want in names and a.doAction(names.index(want)):
                return True
    except Exception:
        pass
    return False


def press(e: Elem) -> bool:
    """Press it through its own action (no pointer needed), or through the button it is the
    label of. False if none worked: then click its centre instead."""
    if MAC:
        from .mac import ax
        return ax.press(e)
    acc = e.acc
    for _ in range(3):
        if acc is None:
            break
        if _do_action(acc):
            return True
        try:
            acc = acc.parent
            if acc is None or acc.getRoleName() in ("frame", "window", "dialog", "application"):
                break
        except Exception:
            break
    return False


def focus(e: Elem) -> bool:
    if MAC:
        from .mac import ax
        return ax.focus(e)
    try:
        return bool(e.acc.queryComponent().grabFocus())
    except Exception:
        return False


# Roles whose text is a whole page or panel made of other pieces: read their children instead.
CONTAINERS = {"frame", "window", "application", "document web", "document frame", "scroll pane",
              "panel", "filler", "internal frame", "viewport", "embedded", "page tab list", "tool bar",
              "menu bar", "tree", "table", "list", "form", "landmark", "grouping", "redundant object"}
EMBED = "\ufffc"   # where a child object sits inside its parent's text


def _expand(node, text: str, depth: int = 0) -> str:
    """A paragraph's text with its inline children (links, bold…) put back where they sit."""
    if EMBED not in text or depth > 4:
        return text.replace(EMBED, "")
    out, k = [], 0
    for ch in text:
        if ch != EMBED:
            out.append(ch)
            continue
        try:
            child = node.getChildAtIndex(k)
            k += 1
            t = child.queryText().getText(0, -1) if child is not None else ""
        except Exception:
            t = ""
        out.append(_expand(child, t, depth + 1) if t else "")
    return "".join(out)


def _quick_timeout() -> None:
    """An app that does not answer (a busy browser tab) must not hold a read up for 25 s."""
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        Atspi.set_timeout(1500, 15000)
    except Exception:
        pass


def _pages(frame, end: float) -> list:
    """The web pages showing in a window (role "document web"). Through the app's Collection
    (one call); a walk would also touch sleeping background tabs, which can hang for seconds."""
    import pyatspi
    try:
        col = frame.queryCollection()
        rule = col.createMatchRule(pyatspi.StateSet(pyatspi.STATE_SHOWING).raw(), col.MATCH_ALL, {},
                                   col.MATCH_NONE, [pyatspi.ROLE_DOCUMENT_WEB], col.MATCH_ANY, [],
                                   col.MATCH_NONE, False)
        found = list(col.getMatches(rule, col.SORT_ORDER_CANONICAL, 4, True))
    except Exception:
        return []
    return list(reversed(found))   # the stack pops the first page first


NAMED = {"image", "link", "push button", "button", "heading", "label", "static", "list item",
         "page tab", "menu item", "check box", "radio button", "toggle button"}


def text_of(win: dict, limit: int = 12000, budget: float = 4.0, whole_page: bool = False) -> str:
    """The readable text a window shows (page, chat, document), in reading order, one block per
    line: headings marked with #, fields with their value, pictures as [image: …]. For a browser,
    only the page. whole_page: also the parts of the page scrolled out of view.
    '' when the app exposes none."""
    if MAC:
        from .mac import ax
        with _lock:
            return ax.text_of(win, limit, budget)
    import pyatspi
    _quick_timeout()
    with _lock:
        app = _app_for(win)
        frame = _frame(app, win) if app is not None else None
        if frame is None:
            return ""
        pages = _pages(frame, time.time() + budget)
        out, size, end, n = [], 0, time.time() + budget, 0
        stack = list(pages) or [frame]
        anywhere = whole_page and bool(pages)   # inside a page, off-screen parts count too
        last = None
        while stack and n < MAX_NODES * 2 and time.time() < end and size < limit:
            node = stack.pop()
            n += 1
            try:
                if node is not frame and node not in pages and not anywhere \
                        and not node.getState().contains(pyatspi.STATE_SHOWING):
                    continue
                role = node.getRoleName()
            except Exception:
                continue
            text = None
            if role not in CONTAINERS:
                try:
                    text = node.queryText().getText(0, -1)
                except Exception:
                    text = None
            line = ""
            if text and text.replace(EMBED, "").strip():
                line = re.sub(r"[ \t]+", " ", _expand(node, text)).strip()
            elif not text and role in NAMED:
                try:
                    name = (node.name or "").strip()
                    leaf = node.childCount == 0
                except Exception:
                    name, leaf = "", False
                if name and (leaf or role in ("image", "heading", "link")):
                    line = f"[image: {name}]" if role == "image" else name
            if line:
                if role == "heading" and not line.startswith("# "):
                    line = "# " + line
                elif role in FIELDS:
                    line = f"[{(node.name or 'field').strip()}: {line}]"
                if line != last:
                    out.append(line)
                    size += len(line) + 1
                    last = line
                continue   # its children are inside the text already
            try:
                kids = [node.getChildAtIndex(i) for i in range(min(node.childCount, 400))]
            except Exception:
                continue
            stack.extend(c for c in reversed(kids) if c is not None)
            if not stack and pages and not out:
                stack, pages, anywhere = [frame], [], False   # the page gave nothing: the whole window
        return "\n".join(out)[:limit]


def describe(elems: list[Elem], to_image=None, limit: int = 150) -> str:
    lines = []
    for e in elems[:limit]:
        x, y = to_image(e.x, e.y) if to_image else (round(e.x), round(e.y))
        lines.append(f"- {e.role} «{e.name}» at ({x}, {y})")
    more = len(elems) - limit
    if more > 0:
        lines.append(f"… and {more} more (narrow it down with query)")
    return "\n".join(lines)
