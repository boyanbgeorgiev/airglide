"""Windows, hotkeys and the app's own IPC on macOS: the same functions as airglide.kwin.

- windows: Quartz window list (front to back) + Accessibility (raise, close, minimise);
- hotkeys: a Quartz event tap that swallows ⌥Space and ⌥⌘G (needs Accessibility);
- IPC: a Unix socket the running app listens on, for `airglide <command>` and for the Claude
  Code tool server (status, confirm, pointer, the person's app), like D-Bus on Linux;
- our own windows: moved by Qt on the main thread (macOS apps may place themselves).

Coordinates are global points with the origin at the top left of the main screen.
"""
from __future__ import annotations

import json
import os
import socket
import threading
import time

import Quartz
from AppKit import NSRunningApplication, NSScreen, NSWorkspace

from .. import plat

SOCK = f"/tmp/airglide-{os.getuid()}.sock"
PID_FILE = f"/tmp/airglide-{os.getuid()}.pid"
OWN_BUNDLE = "org.airglide.app"

_handlers: dict[str, callable] = {}
app_handlers: dict[str, callable] = {}
_server: socket.socket | None = None


# ---------------------------------------------------------------- IPC
def on_command(name: str, handler) -> None:
    """Called (on an IPC thread) when `airglide <name>` is run while the app is open."""
    _handlers[name] = handler


def start() -> None:
    pass


def _call(method: str, *args, timeout: float = 10.0):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(SOCK)
        s.sendall((json.dumps({"m": method, "a": list(args)}) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    finally:
        s.close()
    reply = json.loads(buf or b"{}")
    if "e" in reply:
        raise RuntimeError(reply["e"])
    return reply.get("r")


def _serve_one(conn: socket.socket) -> None:
    try:
        f = conn.makefile("rb")
        line = f.readline()
        if not line:
            return
        req = json.loads(line)
        m, a = req.get("m"), req.get("a") or []
        try:
            if m == "command":
                h = _handlers.get(a[0])
                if h:
                    h()
                r = True
            elif m == "status":
                app_handlers["status"](str(a[0]))
                r = None
            elif m == "confirm":
                r = bool(app_handlers["confirm"](str(a[0])))
            elif m == "point":
                app_handlers["point"](float(a[0]), float(a[1]), str(a[2]))
                r = None
            elif m == "focusTarget":
                r = json.dumps(app_handlers["focus_target"]())
            elif m == "targetInfo":
                r = json.dumps(app_handlers["target_info"]())
            elif m == "dictationState":
                r = json.dumps(app_handlers["dictation"]())
            elif m == "requestId":
                d = app_handlers["request_id"]()
                r = -1 if d is None else int(d)
            else:
                raise ValueError(f"unknown method {m}")
            out = {"r": r}
        except Exception as e:
            out = {"e": str(e)}
        conn.sendall((json.dumps(out) + "\n").encode())
    except Exception:
        pass
    finally:
        conn.close()


def claim_name() -> bool:
    """Become the running Airglide. False if another one already is."""
    global _server
    try:
        _call("ping", timeout=1.0)
        return False          # it answered (even with an error): someone is there
    except (FileNotFoundError, ConnectionRefusedError, socket.timeout, OSError):
        pass
    except RuntimeError:
        return False
    try:
        os.unlink(SOCK)
    except FileNotFoundError:
        pass
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(SOCK)
    os.chmod(SOCK, 0o600)
    s.listen(16)
    _server = s
    with open(PID_FILE, "w") as f:
        f.write(str(os.getpid()))

    def loop():
        while True:
            try:
                conn, _ = s.accept()
            except OSError:
                return
            threading.Thread(target=_serve_one, args=(conn,), daemon=True).start()
    threading.Thread(target=loop, daemon=True, name="ipc").start()
    return True


def send_command(name: str) -> bool:
    try:
        _call("command", name, timeout=5.0)
        return True
    except Exception:
        return False


class _Proxy:
    """What the tool server uses to reach the bar; same calls as the D-Bus proxy on Linux."""

    def status(self, text):
        return _call("status", str(text))

    def confirm(self, question, timeout=600):
        return _call("confirm", str(question), timeout=timeout)

    def point(self, x, y, label):
        return _call("point", float(x), float(y), str(label))

    def focusTarget(self):
        return _call("focusTarget")

    def targetInfo(self):
        return _call("targetInfo")

    def dictationState(self):
        return _call("dictationState")

    def requestId(self):
        return _call("requestId")


def app_proxy():
    return _Proxy()


# ---------------------------------------------------------------- the main thread (Qt)
_invoker = None


def export_app() -> None:
    """Called on the main thread at start: lets other threads run Qt code there."""
    global _invoker
    from PySide6.QtCore import QObject, Signal

    class Invoker(QObject):
        call = Signal(object)

    _invoker = Invoker()
    _invoker.call.connect(lambda fn: fn())


def _on_main(fn, timeout: float = 3.0):
    if threading.current_thread() is threading.main_thread() or _invoker is None:
        return fn()
    box, done = [], threading.Event()

    def run():
        try:
            box.append(fn())
        except Exception as e:
            box.append(e)
        done.set()
    _invoker.call.emit(run)
    done.wait(timeout)
    if box and isinstance(box[0], Exception):
        raise box[0]
    return box[0] if box else None


# ---------------------------------------------------------------- windows
def _own_pid() -> int | None:
    try:
        return int(open(PID_FILE).read().strip())
    except (OSError, ValueError):
        return None


_app_cache: dict[int, tuple[str, str]] = {}


def _app_of(pid: int, owner: str) -> tuple[str, str]:
    """(bundle id or name, display name) of the process that owns a window."""
    if pid not in _app_cache:
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        bid = (app.bundleIdentifier() if app else None) or owner or ""
        name = (app.localizedName() if app else None) or owner or ""
        _app_cache[pid] = (str(bid), str(name))
    return _app_cache[pid]


def _ax_titles(pid: int) -> list[tuple[str, tuple]]:
    """Window titles from Accessibility (when Screen Recording is off, Quartz hides them)."""
    from . import ax
    out = []
    for w in ax.attr(ax.app_element(pid), "AXWindows") or []:
        pos, size = ax.attr(w, "AXPosition"), ax.attr(w, "AXSize")
        out.append((str(ax.attr(w, "AXTitle") or ""), ax.rect(pos, size)))
    return out


def windows() -> list[dict]:
    """Normal windows on screen, topmost first."""
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    info = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []
    front = NSWorkspace.sharedWorkspace().frontmostApplication()
    front_pid = int(front.processIdentifier()) if front else -1
    own = _own_pid()
    out, seen_front, titles = [], False, {}
    for w in info:
        if int(w.get("kCGWindowLayer", 1)) != 0 or float(w.get("kCGWindowAlpha", 1)) == 0:
            continue
        b = w.get("kCGWindowBounds") or {}
        x, y, ww, hh = (float(b.get(k, 0)) for k in ("X", "Y", "Width", "Height"))
        if ww < 60 or hh < 40:
            continue
        pid = int(w.get("kCGWindowOwnerPID", 0))
        owner = str(w.get("kCGWindowOwnerName") or "")
        bid, name = _app_of(pid, owner)
        title = str(w.get("kCGWindowName") or "")
        if not title:
            if pid not in titles:
                try:
                    titles[pid] = _ax_titles(pid)
                except Exception:
                    titles[pid] = []
            for t, r in titles[pid]:
                if r and abs(r[0] - x) < 3 and abs(r[1] - y) < 3:
                    title = t
                    break
        is_own = pid == own or bid == OWN_BUNDLE
        active = pid == front_pid and not seen_front
        seen_front = seen_front or active
        out.append({"id": str(int(w.get("kCGWindowNumber", 0))), "title": title,
                    "app": "airglide" if is_own else bid, "desktopFile": "airglide" if is_own else name,
                    "pid": pid, "active": active, "minimized": False,
                    "x": x, "y": y, "w": ww, "h": hh, "cx": x, "cy": y})
    return out


def active_window() -> dict | None:
    for w in windows():
        if w["active"]:
            return w
    return None


def _find(window_id: str) -> dict | None:
    return next((w for w in windows() if w["id"] == str(window_id)), None)


def _ax_window(w: dict):
    """The Accessibility element for a window from windows()."""
    from . import ax
    best, best_d = None, 1e9
    for el in ax.attr(ax.app_element(w["pid"]), "AXWindows") or []:
        r = ax.rect(ax.attr(el, "AXPosition"), ax.attr(el, "AXSize"))
        if not r:
            continue
        d = abs(r[0] - w["x"]) + abs(r[1] - w["y"]) + abs(r[2] - w["w"]) + abs(r[3] - w["h"])
        if w.get("title") and str(ax.attr(el, "AXTitle") or "") == w["title"]:
            d -= 5
        if d < best_d:
            best, best_d = el, d
    return best


def activate(window_id: str) -> bool:
    w = _find(window_id)
    if not w:
        return False
    from . import ax
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(w["pid"])
    if app is not None:
        app.activateWithOptions_(1 << 1)   # NSApplicationActivateIgnoringOtherApps
    try:
        ax.set_attr(ax.app_element(w["pid"]), "AXFrontmost", True)
        el = _ax_window(w)
        if el is not None:
            ax.perform(el, "AXRaise")
            ax.set_attr(el, "AXMain", True)
    except Exception:
        pass
    return True


def _press_button(window_id: str, button: str) -> bool:
    w = _find(window_id)
    if not w:
        return False
    from . import ax
    el = _ax_window(w)
    btn = ax.attr(el, button) if el is not None else None
    return bool(btn is not None and ax.perform(btn, "AXPress"))


def close_window(window_id: str) -> bool:
    return _press_button(window_id, "AXCloseButton")


def set_minimized(window_id: str, value: bool = True) -> bool:
    w = _find(window_id)
    if not w:
        return False
    from . import ax
    el = _ax_window(w)
    return bool(el is not None and ax.set_attr(el, "AXMinimized", bool(value)))


def toggle_maximized(window_id: str) -> bool:
    return _press_button(window_id, "AXZoomButton")


def screens() -> list[dict]:
    out = []
    all_screens = NSScreen.screens()
    if not all_screens:
        return out
    top = all_screens[0].frame().size.height   # the main screen's height: flip y from bottom-left
    for s in all_screens:
        f = s.frame()
        out.append({"name": str(s.localizedName()) if hasattr(s, "localizedName") else "",
                    "x": f.origin.x, "y": top - (f.origin.y + f.size.height),
                    "w": f.size.width, "h": f.size.height, "scale": float(s.backingScaleFactor())})
    return out


def cursor() -> tuple[int, int]:
    loc = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    return int(loc.x), int(loc.y)


def watch_activation(handler) -> None:
    """handler(window info) whenever another app's window becomes the active one."""
    def loop():
        last = None
        while True:
            time.sleep(0.4)
            try:
                w = active_window()
            except Exception:
                continue
            key = (w or {}).get("id"), (w or {}).get("title")
            if w and key != last and w.get("app") != "airglide":
                last = key
                try:
                    handler(w)
                except Exception:
                    pass
    threading.Thread(target=loop, daemon=True, name="watch").start()


# ---------------------------------------------------------------- our own windows
def _widget(caption: str):
    from PySide6.QtWidgets import QApplication
    for w in QApplication.topLevelWidgets():
        if w.windowTitle() == caption:
            return w
    return None


def _ns_window(widget):
    try:
        import objc
        view = objc.objc_object(c_void_p=int(widget.winId()))
        return view.window()
    except Exception:
        return None


def _everywhere(widget) -> None:
    """On every Space and over full-screen apps, like a menu bar item's panel."""
    win = _ns_window(widget)
    if win is not None:
        # canJoinAllSpaces | stationary | fullScreenAuxiliary | ignoresCycle
        win.setCollectionBehavior_((1 << 0) | (1 << 4) | (1 << 8) | (1 << 6))
        win.setHidesOnDeactivate_(False)


def place_own(caption: str, mode: str, width: int, height: int, x: int = 0, y: int = 0,
              activate: bool | None = False, screen_of: str | None = None, restore: str | None = None,
              pad: tuple = (0, 0, 0, 0)) -> dict | None:
    """As kwin.place_own: 'top' offsets are of what is seen (without the shadow, `pad`)."""
    ref = _find(screen_of) if screen_of and screen_of != "own" else None

    def place():
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QCursor, QGuiApplication
        me = _widget(caption)
        if me is None:
            return None
        if screen_of == "own":
            screen = QGuiApplication.screenAt(me.frameGeometry().center())
        elif mode == "at":
            screen = QGuiApplication.screenAt(QPoint(int(x + width / 2), int(y + height / 2)))
        elif ref:
            screen = QGuiApplication.screenAt(QPoint(int(ref["x"] + ref["w"] / 2), int(ref["y"] + ref["h"] / 2)))
        else:
            screen = QGuiApplication.screenAt(QCursor.pos())
        screen = screen or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        X, Y = x, y
        if mode == "top":
            X = round(area.x() + (area.width() - width) / 2 + x)
            Y = round(area.y() + y - pad[1])
            X = max(area.x() - pad[0], min(X, area.x() + area.width() - width + pad[2]))
            Y = max(area.y() - pad[1], min(Y, area.y() + area.height() - height + pad[3]))
        me.move(int(X), int(Y))
        _everywhere(me)
        if activate:
            from AppKit import NSApplication
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            me.raise_()
            me.activateWindow()
        return {"x": X, "y": Y, "top": area.y(), "bottom": area.y() + area.height()}

    pos = _on_main(place)
    if activate is False and restore:
        # A window that only shows something must not keep the keyboard.
        front = NSWorkspace.sharedWorkspace().frontmostApplication()
        if front is not None and int(front.processIdentifier()) == os.getpid():
            activate_fn = globals()["activate"]
            activate_fn(restore)
    return pos


def own_offset(caption: str, pad: tuple = (0, 0, 0, 0)) -> dict | None:
    def where():
        from PySide6.QtGui import QGuiApplication
        me = _widget(caption)
        if me is None:
            return None
        g = me.frameGeometry()
        screen = QGuiApplication.screenAt(g.center()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        return {"x": round(g.x() + g.width() / 2 - (area.x() + area.width() / 2)),
                "y": round(g.y() + pad[1] - area.y()), "top": area.y(), "bottom": area.y() + area.height()}
    return _on_main(where)


# ---------------------------------------------------------------- hotkeys
ALT, CMD = Quartz.kCGEventFlagMaskAlternate, Quartz.kCGEventFlagMaskCommand
CTRL, SHIFT = Quartz.kCGEventFlagMaskControl, Quartz.kCGEventFlagMaskShift
HOTKEYS = {"talk": (49, ALT), "toggle": (5, ALT | CMD)}   # ⌥Space, ⌥⌘G
HOTKEY_NAMES = {"talk": "⌥Space", "toggle": "⌥⌘G"}
_tap = None


def register_shortcuts(shortcuts: dict, handler) -> dict[str, bool]:
    """⌥Space (talk) and ⌥⌘G (show/hide), swallowed so the app in front doesn't get them."""
    global _tap
    want = {HOTKEYS[a]: a for a in shortcuts if a in HOTKEYS}
    mask = CMD | ALT | CTRL | SHIFT

    def callback(proxy, etype, event, refcon):
        if etype in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
            Quartz.CGEventTapEnable(_tap, True)
            return event
        code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
        action = want.get((int(code), int(Quartz.CGEventGetFlags(event)) & mask))
        if action is None:
            return event
        if not Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventAutorepeat):
            threading.Thread(target=handler, args=(action,), daemon=True).start()
        return None   # swallowed

    _tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                                   Quartz.kCGEventTapOptionDefault,
                                   Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown), callback, None)
    if _tap is None:   # no Accessibility permission yet
        return {a: False for a in shortcuts}

    def loop():
        src = Quartz.CFMachPortCreateRunLoopSource(None, _tap, 0)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetCurrent(), src, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(_tap, True)
        Quartz.CFRunLoopRun()
    threading.Thread(target=loop, daemon=True, name="hotkeys").start()
    return {a: a in HOTKEYS for a in shortcuts}


def shortcut_names(shortcuts) -> dict[str, str]:
    """action -> the key that works for it now, "" while macOS does not let us hear it."""
    names = {"talk": plat.TALK_KEY, "toggle": plat.TOGGLE_KEY}
    return {a: names.get(a, "") if _tap is not None else "" for a in shortcuts}


def run(js_body: str, timeout: float = 3.0):
    raise NotImplementedError("KWin scripts exist only on Linux")
