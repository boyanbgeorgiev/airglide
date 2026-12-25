"""macOS Accessibility (AXUIElement): window control and buttons by name.

elements(win) gives the same Elem list as the Linux AT-SPI code (airglide.a11y), with role
names mapped to the Linux ones so the ranking and the model's tools work the same way.
Chromium and Electron apps only build their tree when asked: AXManualAccessibility /
AXEnhancedUserInterface are set on them first.
"""
from __future__ import annotations

import time

import ApplicationServices as AS

ROLE_MAP = {
    "AXButton": "push button", "AXLink": "link", "AXMenuItem": "menu item", "AXMenuBarItem": "menu",
    "AXCheckBox": "check box", "AXRadioButton": "radio button", "AXTab": "page tab",
    "AXTextField": "entry", "AXTextArea": "entry", "AXSearchField": "entry", "AXSecureTextField": "password text",
    "AXComboBox": "combo box", "AXPopUpButton": "combo box", "AXMenuButton": "menu button",
    "AXDisclosureTriangle": "toggle button", "AXSwitch": "switch", "AXToggle": "toggle button",
    "AXStaticText": "label", "AXHeading": "heading", "AXImage": "image", "AXRow": "list item",
    "AXCell": "table cell", "AXOutlineRow": "tree item", "AXIncrementor": "spin button", "AXSlider": "slider",
}
SKIP_SUBTREE = {"AXMenuBar", "AXScrollBar", "AXValueIndicator"}
MAX_NODES = 4000


def trusted(prompt: bool = False) -> bool:
    """Has this app the Accessibility permission? prompt=True opens the system dialog."""
    try:
        opts = {AS.kAXTrustedCheckOptionPrompt: bool(prompt)}
        return bool(AS.AXIsProcessTrustedWithOptions(opts))
    except Exception:
        return bool(AS.AXIsProcessTrusted())


def app_element(pid: int):
    return AS.AXUIElementCreateApplication(int(pid))


def attr(el, name: str):
    if el is None:
        return None
    err, value = AS.AXUIElementCopyAttributeValue(el, name, None)
    return value if err == 0 else None


def set_attr(el, name: str, value) -> bool:
    return AS.AXUIElementSetAttributeValue(el, name, value) == 0


def perform(el, action: str) -> bool:
    return AS.AXUIElementPerformAction(el, action) == 0


def actions(el) -> list[str]:
    err, names = AS.AXUIElementCopyActionNames(el, None)
    return [str(n) for n in names] if err == 0 and names else []


def _point(value):
    ok, p = AS.AXValueGetValue(value, AS.kAXValueCGPointType, None)
    return (p.x, p.y) if ok else None


def _size(value):
    ok, s = AS.AXValueGetValue(value, AS.kAXValueCGSizeType, None)
    return (s.width, s.height) if ok else None


def rect(pos, size):
    """(x, y, w, h) from AXPosition / AXSize values, or None."""
    if pos is None or size is None:
        return None
    try:
        p, s = _point(pos), _size(size)
    except Exception:
        return None
    if not p or not s:
        return None
    return p[0], p[1], s[0], s[1]


_awake: set[int] = set()


def wake(pid: int) -> None:
    """Ask Chromium/Electron apps (Chrome, T3 Code, VS Code, Slack…) to build their tree."""
    if pid in _awake:
        return
    _awake.add(pid)
    app = app_element(pid)
    set_attr(app, "AXManualAccessibility", True)
    set_attr(app, "AXEnhancedUserInterface", True)
    time.sleep(0.15)


def _window_for(app, win: dict):
    best, best_d = None, 1e9
    for el in attr(app, "AXWindows") or []:
        r = rect(attr(el, "AXPosition"), attr(el, "AXSize"))
        if not r:
            continue
        d = abs(r[0] - win.get("x", 0)) + abs(r[1] - win.get("y", 0))
        if win.get("title") and str(attr(el, "AXTitle") or "") == win["title"]:
            d -= 5
        if d < best_d:
            best, best_d = el, d
    return best or attr(app, "AXFocusedWindow")


def _name(el, role: str) -> str:
    for key in ("AXTitle", "AXDescription"):
        v = attr(el, key)
        if v:
            return str(v).strip()
    if role in ("AXStaticText", "AXHeading", "AXCell", "AXRow"):
        v = attr(el, "AXValue")
        if isinstance(v, str) and v.strip():
            return v.strip()
    v = attr(el, "AXHelp") or attr(el, "AXPlaceholderValue")
    if v:
        return str(v).strip()
    title_el = attr(el, "AXTitleUIElement")
    if title_el is not None:
        v = attr(title_el, "AXValue") or attr(title_el, "AXTitle")
        if v:
            return str(v).strip()
    return ""


def elements(win: dict, budget: float = 2.5):
    """What can be seen in window `win` (a wm window dict), in reading order."""
    from ..a11y import Elem, FIELDS
    pid = win.get("pid")
    if not pid:
        return []
    wake(pid)
    root = _window_for(app_element(pid), win)
    if root is None:
        return []
    wx, wy, ww, wh = win.get("x", 0), win.get("y", 0), win.get("w", 1e6), win.get("h", 1e6)
    out, queue, end, n = [], [root], time.time() + budget, 0
    while queue and n < MAX_NODES and time.time() < end:
        el = queue.pop(0)
        n += 1
        role = str(attr(el, "AXRole") or "")
        if role in SKIP_SUBTREE:
            continue
        r = rect(attr(el, "AXPosition"), attr(el, "AXSize"))
        visible = r is not None and r[2] > 0 and r[3] > 0 and r[0] + r[2] > wx and r[0] < wx + ww \
            and r[1] + r[3] > wy and r[1] < wy + wh
        mapped = ROLE_MAP.get(role)
        if mapped and visible:
            name = _name(el, role)[:120]
            if name or mapped in FIELDS:
                out.append(Elem(mapped, name, r[0] + r[2] / 2, r[1] + r[3] / 2, r[2], r[3], el,
                                tuple(a.lower() for a in actions(el))))
        if r is not None and not visible and role not in ("AXWindow", "AXGroup", "AXScrollArea", "AXWebArea"):
            continue   # off screen: skip what is inside
        kids = attr(el, "AXChildren") or []
        queue.extend(list(kids)[:300])
    return out


def press(e) -> bool:
    el = e.acc
    for _ in range(3):
        if el is None:
            return False
        acts = actions(el)
        for want in ("AXPress", "AXPick", "AXConfirm", "AXOpen", "AXShowMenu"):
            if want in acts and perform(el, want):
                return True
        el = attr(el, "AXParent")
        if el is not None and str(attr(el, "AXRole") or "") in ("AXWindow", "AXApplication"):
            return False
    return False


def focus(e) -> bool:
    return set_attr(e.acc, "AXFocused", True)


TEXT_ROLES = {"AXStaticText", "AXHeading", "AXTextArea", "AXTextField", "AXLink", "AXCell", "AXButton"}


def text_of(win: dict, limit: int = 12000, budget: float = 4.0) -> str:
    """The readable text of a window, in reading order (depth first), one piece per line."""
    pid = win.get("pid")
    if not pid:
        return ""
    wake(pid)
    root = _window_for(app_element(pid), win)
    if root is None:
        return ""
    out, size, stack, end, n = [], 0, [root], time.time() + budget, 0
    last = None
    while stack and n < MAX_NODES * 2 and time.time() < end and size < limit:
        el = stack.pop()
        n += 1
        role = str(attr(el, "AXRole") or "")
        if role in SKIP_SUBTREE:
            continue
        if role in TEXT_ROLES:
            v = attr(el, "AXValue")
            text = v.strip() if isinstance(v, str) and v.strip() else _name(el, role)
            if text and text != last:
                line = ("# " + text) if role == "AXHeading" else ("[" + text + "]") if role == "AXButton" else text
                out.append(line)
                size += len(line) + 1
                last = text
            if role in ("AXStaticText", "AXTextArea", "AXTextField"):
                continue   # their children repeat the same text
        kids = list(attr(el, "AXChildren") or [])[:400]
        stack.extend(reversed(kids))
    return "\n".join(out)[:limit]
