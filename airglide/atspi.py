"""The questions to other apps through AT-SPI, in a process of their own:
python -m airglide.atspi, started and asked by a11y.py (one JSON line each way).

libatspi is not made for threads, and it does part of its work wherever GLib's main loop runs.
The app has such a loop in another thread (kwin.py), so an app that was slow to answer could take
Airglide down with it. Here there is one thread and no loop. The process leaves after IDLE seconds
without a question, which gives its memory back.
"""
from __future__ import annotations

import itertools
import json
import os
import re
import select
import time

from .a11y import FIELDS, MAX_NODES, ROLES, Elem, norm, score

IDLE = 180           # seconds without a question
KEEP = 6000          # found elements that can still be pressed
CROWD = 600          # more than this in one window: its controls are looked at first
ITEMS = {"list item", "tree item", "table cell"}
CONTENT = ITEMS | {"label", "section", "heading", "image", "icon", "link"}
LISTS = {"list", "list box", "tree", "tree table", "table", "document spreadsheet"}
ACTIONS = ("click", "press", "jump", "activate", "toggle", "open", "select", "showmenu")


def _quick_timeout() -> None:
    """An app that does not answer (a busy browser tab) must not hold us up: at-spi allows an app
    it has just met 15 s for each question."""
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        Atspi.set_timeout(1000, 1500)
    except Exception:
        pass


def _app_for(win: dict):
    import pyatspi
    desk = pyatspi.Registry.getDesktop(0)
    apps, pid = [], win.get("pid")
    for app in desk:             # the bus knows the numbers; names are asked of the apps, which may be busy
        try:
            if pid and app.get_process_id() == pid:
                return app
            apps.append(app)
        except Exception:
            continue
    want = norm(win.get("app", "")).split(".")[-1]
    for app in reversed(apps) if want else ():
        try:
            if norm(app.name) == want:
                return app
        except Exception:
            continue
    return None


def _frames(app, patience: float) -> list:
    """The app's windows. One that is busy (a page is loading) is asked again for a while."""
    end, empty = time.monotonic() + patience, 0
    while True:
        found, failed = [], False
        try:
            n = app.childCount
            failed = n < 0
            for i in range(min(n, 50)):
                try:
                    c = app.getChildAtIndex(i)
                    if c is not None:
                        found.append(c)
                except Exception:
                    failed = True
        except Exception:
            failed = True
        empty += not failed
        if found or empty > 1 or time.monotonic() > end:
            return found
        time.sleep(0.15)


def _frame(app, win: dict, patience: float = 5.0):
    import pyatspi
    title = norm(win.get("title", ""))
    frames = _frames(app, patience)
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


def _elem(acc, ox: float, oy: float, wanted=None) -> Elem | None:
    """wanted(role, name): leave the others out before asking the app where they are."""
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
        if not name and role not in FIELDS or wanted and not wanted(role, name):
            return None
        ext = acc.queryComponent().getExtents(pyatspi.WINDOW_COORDS)
        if ext.width <= 0 or ext.height <= 0:
            return None
        return Elem(role, name[:120], ox + ext.x + ext.width / 2, oy + ext.y + ext.height / 2,
                    ext.width, ext.height, acc)
    except Exception:
        return None


_role_ids: dict[str, list[int]] = {}


def _roles(which: str) -> list[int]:
    """AT-SPI's numbers for a question of _matches. By name, as some were renamed ("push button" is
    now "button"). A question holds only numbers under 128, and "switch" is above, so the wide ones
    name what to leave out."""
    if not _role_ids:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        names = {i: Atspi.role_get_name(Atspi.Role(i)) for i in range(1, min(128, int(Atspi.Role.LAST_DEFINED)))}
        for key, fits in (("all but others", lambda n: n not in ROLES), ("all but items", lambda n: n not in ROLES - ITEMS),
                          ("controls", lambda n: n in ROLES - CONTENT), ("items", ITEMS.__contains__),
                          ("lists", LISTS.__contains__)):
            _role_ids[key] = [i for i, n in names.items() if fits(n)]
    return _role_ids[which]


def _matches(top, which: str = "all but others") -> list | None:
    """The elements under `top` that are showing, in one call, where the app supports it (GTK, Qt,
    Firefox, Chromium)."""
    import pyatspi
    try:
        col = top.queryCollection()
        rule = col.createMatchRule(pyatspi.StateSet(pyatspi.STATE_SHOWING).raw(), col.MATCH_ALL, {}, col.MATCH_NONE,
                                   _roles(which), col.MATCH_NONE if which.startswith("all but") else col.MATCH_ANY,
                                   [], col.MATCH_NONE, False)
        return list(col.getMatches(rule, col.SORT_ORDER_CANONICAL, MAX_NODES, True))
    except Exception:
        return None


class _InSight:
    """Is everything around an element showing too? Qt says that the entries of a closed list or of
    a hidden tab are showing; pressing them does nothing, or hits what lies there instead."""

    def __init__(self, frame):
        import pyatspi
        self.showing = pyatspi.STATE_SHOWING
        self.known = {frame: True}

    def __call__(self, node) -> bool:
        way = []
        try:
            up = node.parent
            while up is not None and up not in self.known and len(way) < 60:
                way.append(up)
                if not up.getState().contains(self.showing):
                    self.known[up] = False
                    break
                up = up.parent
        except Exception:
            return True             # it does not say: as it was before
        yes = self.known.get(up, True)
        self.known.update((w, yes) for w in way)
        return yes


def _qt(frame) -> tuple[list | None, "_InSight"]:
    """The elements of a Qt window. The entries only of the lists in sight: those of a hidden tab (a
    folder with thousands of files) would take all the time there is."""
    in_sight = _InSight(frame)
    nodes, lists = _matches(frame, "all but items"), _matches(frame, "lists")
    if nodes is None or lists is None:
        return None, in_sight
    for one in lists:
        if in_sight(one):
            nodes += _matches(one, "items") or []
    return nodes, in_sight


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


def _where(win: dict) -> tuple:
    return win.get("cx", win.get("x", 0)), win.get("cy", win.get("y", 0))


def elements(win: dict, budget: float = 2.5, wanted=None) -> list[Elem]:
    """What can be seen in window `win`, in reading order. wanted(role, name): only those."""
    app = _app_for(win)
    frame = _frame(app, win) if app is not None else None
    if frame is None:
        return []
    ox, oy = _where(win)
    in_sight = None
    if _toolkit(app) == "qt":
        nodes, in_sight = _qt(frame)
    else:
        nodes = _matches(frame)
    if nodes is None:
        nodes, in_sight = _walk(frame, budget), None
    order = range(len(nodes))
    if len(nodes) > CROWD and in_sight is None:     # the buttons must not wait for a thousand rows
        first = _matches(frame, "controls") or []
        known = set(nodes)
        nodes += [n for n in first if n not in known]
        first = set(first)
        order = sorted(range(len(nodes)), key=lambda i: nodes[i] not in first)
    out, seen, end = [], set(), time.monotonic() + budget + 1
    for i in order:
        e = _elem(nodes[i], ox, oy, wanted)
        if e is not None and (in_sight is None or in_sight(nodes[i])):
            key = (e.role, e.name, round(e.x), round(e.y))
            if key not in seen:
                seen.add(key)
                out.append((i, e))
        if time.monotonic() > end:
            break
    return [e for _, e in sorted(out, key=lambda t: t[0])]


def _toolkit(app) -> str:
    try:
        return (app.get_toolkit_name() or "").lower()
    except Exception:
        return ""


def _do_action(acc) -> bool:
    try:
        a = acc.queryAction()
        names = [(a.getName(i) or "").lower() for i in range(a.nActions)]
    except Exception:
        return False
    for want in ACTIONS:
        if want not in names:
            continue
        try:
            if a.doAction(names.index(want)):
                return True
        except Exception as e:
            # It got the press and is still at it (it opened a dialog, or it quit): a click now
            # would press it a second time.
            if re.search(r"not receive a reply|without replying|peer disconnected", str(e)):
                return True
    return False


def press(acc) -> bool:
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


def focus(acc) -> bool:
    try:
        return bool(acc.queryComponent().grabFocus())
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
    import pyatspi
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


# ------------------------------------------------------------------- the process
_found: dict[int, object] = {}       # number → element, as told to the app
_numbers = itertools.count(1)


def answer(q: dict):
    do = q.pop("do")
    if do in ("press", "focus"):
        acc = _found.get(q["number"])
        return acc is not None and (press if do == "press" else focus)(acc)
    if do == "text":
        return text_of(**q)
    query, role = q.pop("query", None), q.pop("role", None)

    def wanted(r, name):
        return (not role or role in r) and score(Elem(r, name[:120], 0, 0, 0, 0), query) > 0
    out = []
    for e in elements(q["win"], wanted=wanted if query else None):
        i = next(_numbers)
        _found[i] = e.acc
        out.append([e.role, e.name, e.x, e.y, e.w, e.h, os.getpid(), i])
    for i in list(_found)[:-KEEP]:
        del _found[i]
    return out


def main() -> None:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ImportError, OSError, ValueError):
        pass
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)                    # what a library prints is not an answer
    _quick_timeout()
    buf = b""
    while select.select([0], [], [], IDLE)[0]:
        data = os.read(0, 65536)
        if not data:
            break
        buf += data
        while b"\n" in buf:
            line, _, buf = buf.partition(b"\n")
            try:
                got = {"ok": answer(json.loads(line))}
            except Exception as e:
                got = {"error": f"{type(e).__name__}: {e}"}
            out.write(json.dumps(got) + "\n")
            out.flush()
    os._exit(0)                      # nothing to put in order, and GLib's own goodbye can hang


if __name__ == "__main__":
    main()
