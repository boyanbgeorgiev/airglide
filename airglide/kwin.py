"""Talk to KWin: run a small script and get its answer back over D-Bus.

KWin scripts cannot return values, so each script calls back into a D-Bus
object this process owns. The bus loop runs on a GLib thread.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

BUS_NAME = "org.airglide.Linux"
OBJ_PATH = "/KWinReply"
IFACE = "org.airglide.KWinReply"

_lock = threading.Lock()
_started = False
_waiters: dict[str, tuple[threading.Event, list]] = {}
_bus: dbus.SessionBus | None = None
_handlers: dict[str, callable] = {}


class _Reply(dbus.service.Object):
    @dbus.service.method(IFACE, in_signature="ss", out_signature="")
    def result(self, token, payload):
        waiter = _waiters.get(str(token))
        if waiter:
            waiter[1].append(str(payload))
            waiter[0].set()

    @dbus.service.method(IFACE, in_signature="s", out_signature="")
    def command(self, name):
        handler = _handlers.get(str(name))
        if handler:
            handler()

    @dbus.service.method(IFACE, in_signature="s", out_signature="")
    def activated(self, payload):
        handler = _handlers.get("__activated__")
        if handler:
            try:
                handler(json.loads(str(payload)))
            except ValueError:
                pass


def on_command(name: str, handler) -> None:
    """Called (on the GLib thread) when `airglide <name>` is run while the app is open."""
    _handlers[name] = handler


def start() -> None:
    """Start the bus loop once and export the reply object on this connection."""
    global _started, _bus
    with _lock:
        if _started:
            return
        import dbus.mainloop.glib
        dbus.mainloop.glib.threads_init()
        DBusGMainLoop(set_as_default=True)
        _bus = dbus.SessionBus()
        _Reply(_bus, OBJ_PATH)
        loop = GLib.MainLoop()
        threading.Thread(target=loop.run, daemon=True, name="glib").start()
        _started = True


_name = None


def claim_name() -> bool:
    """Take the app's well-known bus name. False if another airglide already has it."""
    global _name
    start()
    if _bus.name_has_owner(BUS_NAME):
        return False
    _name = dbus.service.BusName(BUS_NAME, _bus, do_not_queue=True)
    return True


def send_command(name: str) -> bool:
    """Ask a running airglide to do something (used by the hotkey launcher)."""
    try:
        bus = dbus.SessionBus()
        obj = bus.get_object(BUS_NAME, OBJ_PATH)
        obj.command(name, dbus_interface=IFACE)
        return True
    except dbus.DBusException:
        return False


def run(js_body: str, timeout: float = 2.0, retries: int = 1):
    """Run JS in KWin. The body must call reply(value) exactly once; value is JSON-encoded.

    When there is no answer in time it is tried once more, with more time, before giving up.
    """
    for attempt in range(retries + 1):
        try:
            return _run_once(js_body, timeout * (attempt + 1))
        except TimeoutError:
            if attempt == retries:
                raise
        except dbus.DBusException:
            if attempt == retries:
                raise
            time.sleep(0.2)


SCRIPTING, SCRIPT = "org.kde.kwin.Scripting", "org.kde.kwin.Script"
SOON = 0.3              # an answer normally takes 0.02-0.15 s
CLASH_LASTS = 600.0     # after a clash of numbers, how long scripts are started the other way at once
_turn = threading.Lock()   # one script at a time in this process
_clash_until = 0.0


def _launch(scripting, sid: int, answered: threading.Event) -> None:
    """Start the script KWin just loaded as number `sid`.

    KWin numbers a script by how many are loaded, so when an earlier one has been unloaded
    meanwhile, the number can belong to a script that is still there. "Run number 5" then starts
    that other one and ours never runs: every request failed for as long as the clash lasted
    (minutes at a time). Scripting.start() runs whatever has been loaded and not started yet,
    whatever its number, and leaves the running ones alone.
    """
    global _clash_until
    if time.monotonic() >= _clash_until:
        try:
            _bus.get_object("org.kde.KWin", f"/Scripting/Script{sid}", introspect=False).run(dbus_interface=SCRIPT)
            if answered.wait(SOON):
                return
        except dbus.DBusException:
            pass            # nothing has that number
        slow = True
    else:
        slow = False
    scripting.start(dbus_interface=SCRIPTING)
    if slow and answered.wait(SOON):
        _clash_until = time.monotonic() + CLASH_LASTS


def _run_once(js_body: str, timeout: float):
    start()
    scripting = _bus.get_object("org.kde.KWin", "/Scripting", introspect=False)   # raises while KWin is away
    token = uuid.uuid4().hex
    ev = threading.Event()
    box: list = []
    script = (
        "function reply(v){callDBus('%s','%s','%s','result','%s',JSON.stringify(v));}\n"
        "try {\n%s\n} catch (e) { reply({error: String(e)}); }\n"
    ) % (_bus.get_unique_name(), OBJ_PATH, IFACE, token, js_body)
    fd, path = tempfile.mkstemp(prefix="airglide-", suffix=".js")
    plugin = "airglide_" + token[:12]
    _waiters[token] = (ev, box)
    mine = _turn.acquire(timeout=1.0)      # a KWin that hangs must not hold the other threads up for long
    try:
        with os.fdopen(fd, "w") as f:
            f.write(script)
        end = time.monotonic() + timeout
        sid = int(scripting.loadScript(path, plugin, dbus_interface=SCRIPTING, signature="ss"))
        _launch(scripting, sid, ev)
        ev.wait(max(0.0, end - time.monotonic()))
    finally:
        try:
            scripting.unloadScript(plugin, dbus_interface=SCRIPTING)
        except dbus.DBusException:
            pass
        if mine:
            _turn.release()
        os.unlink(path)
        _waiters.pop(token, None)
    if not box:
        raise TimeoutError("KWin did not answer")
    value = json.loads(box[0])
    if isinstance(value, dict) and "error" in value and len(value) == 1:
        raise RuntimeError("KWin script: " + value["error"])
    return value


WINDOW_FIELDS = """
function info(w){ return {id: String(w.internalId), title: w.caption, app: w.resourceClass,
  desktopFile: w.desktopFileName, pid: w.pid, active: w === workspace.activeWindow,
  minimized: w.minimized, x: w.frameGeometry.x, y: w.frameGeometry.y,
  w: w.frameGeometry.width, h: w.frameGeometry.height,
  cx: w.clientGeometry ? w.clientGeometry.x : w.frameGeometry.x,
  cy: w.clientGeometry ? w.clientGeometry.y : w.frameGeometry.y}; }
function normal(w){ return w.normalWindow && !w.skipTaskbar; }
"""


def cursor() -> tuple[int, int]:
    v = run("reply([workspace.cursorPos.x, workspace.cursorPos.y]);")
    return int(v[0]), int(v[1])


def windows() -> list[dict]:
    """Normal windows, topmost first."""
    return run(WINDOW_FIELDS + """
var list = workspace.stackingOrder.filter(normal).map(info); list.reverse(); reply(list);""")


def active_window() -> dict | None:
    return run(WINDOW_FIELDS + "var w = workspace.activeWindow; reply(w ? info(w) : null);")


WATCH_PLUGIN = "airglide_watch"


_kwin_seen = False


def watch_activation(handler) -> None:
    """handler(window info) runs (on the GLib thread) whenever another app's window becomes active.

    A KWin script stays loaded for this, so the app always knows which window the person (or
    the assistant) is working in, without asking KWin at the moment it matters.
    """
    global _kwin_seen
    start()
    _handlers["__activated__"] = handler
    if not _kwin_seen:
        _kwin_seen = True
        owners = []

        def owner(name):         # KWin started again: the script went with the old one
            if name and owners and owners[-1] != name:
                threading.Thread(target=watch_activation, args=(_handlers["__activated__"],), daemon=True).start()
            if name:
                owners.append(name)
        _bus.watch_name_owner("org.kde.KWin", owner)
    scripting = _bus.get_object("org.kde.KWin", "/Scripting", introspect=False)
    try:
        scripting.unloadScript(WATCH_PLUGIN, dbus_interface=SCRIPTING)
    except dbus.DBusException:
        pass
    token, ev = uuid.uuid4().hex, threading.Event()
    _waiters[token] = (ev, [])
    script = WINDOW_FIELDS + """
function send(w) {
  if (w && w.resourceClass !== "airglide" && (w.normalWindow || w.dialog || w.utility))
    callDBus(%s, %s, %s, "activated", JSON.stringify(info(w)));
}
workspace.windowActivated.connect(send);
send(workspace.activeWindow);
callDBus(%s, %s, %s, "result", %s, "1");
""" % (*[json.dumps(x) for x in (_bus.get_unique_name(), OBJ_PATH, IFACE)] * 2, json.dumps(token))
    path = os.path.join(tempfile.gettempdir(), f"airglide-watch-{os.getuid()}.js")
    with open(path, "w") as f:
        f.write(script)
    try:
        with _turn:
            _launch(scripting, int(scripting.loadScript(path, WATCH_PLUGIN, dbus_interface=SCRIPTING, signature="ss")), ev)
    finally:
        _waiters.pop(token, None)


def activate(window_id: str) -> bool:
    return bool(run(WINDOW_FIELDS + """
var id = %s; var found = false;
workspace.stackingOrder.forEach(function(w){ if (String(w.internalId) === id) {
  if (w.minimized) w.minimized = false; workspace.activeWindow = w; found = true; } });
reply(found);""" % json.dumps(window_id)))


def close_window(window_id: str) -> bool:
    return bool(run(WINDOW_FIELDS + """
var id = %s; var found = false;
workspace.stackingOrder.forEach(function(w){ if (String(w.internalId) === id) { w.closeWindow(); found = true; } });
reply(found);""" % json.dumps(window_id)))


def screens() -> list[dict]:
    return run("""reply(workspace.screens.map(function(s){ return {name: s.name,
      x: s.geometry.x, y: s.geometry.y, w: s.geometry.width, h: s.geometry.height,
      scale: s.devicePixelRatio}; }));""")


def set_minimized(window_id: str, value: bool = True) -> bool:
    return bool(run(WINDOW_FIELDS + """
var id = %s; var found = false;
workspace.stackingOrder.forEach(function(w){ if (String(w.internalId) === id) { w.minimized = %s; found = true; } });
reply(found);""" % (json.dumps(window_id), "true" if value else "false")))


def toggle_maximized(window_id: str) -> bool:
    return bool(run(WINDOW_FIELDS + """
var id = %s; var found = false;
workspace.stackingOrder.forEach(function(w){ if (String(w.internalId) === id) {
  var area = workspace.clientArea(KWin.MaximizeArea, w);
  var full = Math.abs(w.frameGeometry.width - area.width) < 4 && Math.abs(w.frameGeometry.height - area.height) < 4;
  w.setMaximize(!full, !full); found = true; } });
reply(found);""" % json.dumps(window_id), retries=0))   # done twice it would undo itself


def place_own(caption: str, mode: str, width: int, height: int, x: int = 0, y: int = 0,
              activate: bool | None = False, screen_of: str | None = None, restore: str | None = None,
              pad: tuple = (0, 0, 0, 0)) -> dict | None:
    """Place one of airglide's own windows. Wayland apps cannot move themselves; KWin can.

    mode 'top': x, y are the offset of what is seen of the window (without `pad`: how far its
    shadow reaches at the left, top, right, bottom) from the top centre of the active screen, or of
    the screen holding window `screen_of` ("own": the screen it is on now); mode 'at': the window's top-left at x, y in desktop
    pixels. The window keeps the size it has.

    activate: True gives it the keyboard; False makes sure it does not have it (the window
    `restore` gets it back); None leaves the keyboard alone.
    Returns {x, y, top, bottom} (of the window; the edges of the screen's work area), or None
    while the window is not there yet.
    """
    return run("""
var caption = %s, mode = %s, W = %d, H = %d, X = %d, Y = %d, act = %s, ref = %s, restore = %s, P = %s;
var me = null;
workspace.stackingOrder.forEach(function(w){ if (w.resourceClass === "airglide" && w.caption === caption) me = w; });
if (!me) { reply(null); } else {
  var screen = workspace.activeScreen;
  if (ref === "own") screen = me.output;
  else if (ref) workspace.stackingOrder.forEach(function(w){ if (String(w.internalId) === ref) screen = w.output; });
  if (mode === "at") screen = me.output;
  var area = workspace.clientArea(KWin.MaximizeArea, screen, workspace.currentDesktop);
  if (mode === "top") {
    X = Math.round(area.x + (area.width - W) / 2 + X); Y = Math.round(area.y + Y - P[1]);
    X = Math.max(area.x - P[0], Math.min(X, area.x + area.width - W + P[2]));
    Y = Math.max(area.y - P[1], Math.min(Y, area.y + area.height - H + P[3]));
  }
  var g = me.frameGeometry;
  if (g.x !== X || g.y !== Y) me.frameGeometry = {x: X, y: Y, width: g.width, height: g.height};
  me.keepAbove = true; me.skipTaskbar = true; me.skipSwitcher = true; me.skipPager = true;
  me.onAllDesktops = true;
  if (act) workspace.activeWindow = me;
  if (act === false && workspace.activeWindow === me) {
    // A window that only shows something must not keep the keyboard: give it back to the
    // window that had it (not just the topmost one, which may be another app).
    var order = workspace.stackingOrder, back = null;
    if (restore) order.forEach(function(w){ if (String(w.internalId) === restore) back = w; });
    for (var i = order.length - 1; i >= 0 && !back; i--) {
      var w = order[i];
      if (w.resourceClass !== "airglide" && w.normalWindow && !w.minimized) { back = w; break; }
    }
    if (back) workspace.activeWindow = back;
  }
  reply({x: X, y: Y, top: area.y, bottom: area.y + area.height});
}""" % (json.dumps(caption), json.dumps(mode), width, height, x, y, json.dumps(activate),
        json.dumps(screen_of), json.dumps(restore), json.dumps(list(pad))))


def own_offset(caption: str, pad: tuple = (0, 0, 0, 0)) -> dict | None:
    """Where one of our windows is, as place_own's 'top' offsets on the screen it is on, and that
    screen's edges."""
    return run("""
var me = null, P = %s;
workspace.stackingOrder.forEach(function(w){ if (w.resourceClass === "airglide" && w.caption === %s) me = w; });
if (!me) { reply(null); } else {
  var area = workspace.clientArea(KWin.MaximizeArea, me.output, workspace.currentDesktop);
  var g = me.frameGeometry;
  reply({x: Math.round(g.x + g.width / 2 - (area.x + area.width / 2)), y: Math.round(g.y + P[1] - area.y),
         top: area.y, bottom: area.y + area.height});
}""" % (json.dumps(list(pad)), json.dumps(caption)))


SHORTCUT_COMPONENT = "airglide"
_shortcut_handlers: dict[str, callable] = {}


def register_shortcuts(shortcuts: dict[str, tuple[str, list[int], list[int]]], handler) -> dict[str, bool]:
    """shortcuts: action -> (friendly name, Qt key codes, earlier defaults).

    handler(action) runs on the GLib thread. Uses KDE's kglobalaccel, so the keys
    also show up (and can be changed) in System Settings > Shortcuts > Airglide.
    Keys the person chose are kept; keys still at an earlier default move to the new one.
    """
    start()
    ka = dbus.Interface(_bus.get_object("org.kde.kglobalaccel", "/kglobalaccel"), "org.kde.KGlobalAccel")
    out = {}
    for action, (friendly, keys, old) in shortcuts.items():
        aid = dbus.Array([SHORTCUT_COMPONENT, action, "Airglide", friendly], signature="s")
        ka.doRegister(aid)
        want = dbus.Array(keys, signature="i")
        ka.setShortcut(aid, want, dbus.UInt32(0x1))   # IsDefault: what "Reset" goes back to
        try:
            current = [int(k) for k in ka.shortcut(aid) if int(k)]
        except dbus.DBusException:
            current = []
        # SetPresent (2); NoAutoloading (4) replaces a stored key that is only an old default.
        flags = 0x2 | (0x4 if current and sorted(current) == sorted(old) else 0)
        got = ka.setShortcut(aid, want, dbus.UInt32(flags))
        out[action] = bool(len(got) and int(got[0]) != 0)

    def pressed(component, action, *_):
        if str(component) == SHORTCUT_COMPONENT:
            handler(str(action))

    _bus.add_signal_receiver(pressed, signal_name="globalShortcutPressed",
                             dbus_interface="org.kde.kglobalaccel.Component",
                             path="/component/" + SHORTCUT_COMPONENT)
    return out


def shortcut_names(shortcuts) -> dict[str, str]:
    """action -> the key that works for it now ("Meta+Space"), "" when another program has it.
    They can change it at any time in System Settings."""
    from PySide6.QtGui import QKeySequence
    ka = dbus.Interface(_bus.get_object("org.kde.kglobalaccel", "/kglobalaccel"), "org.kde.KGlobalAccel")
    out = {}
    for action, (friendly, keys, *_) in shortcuts.items():
        now = ka.shortcut(dbus.Array([SHORTCUT_COMPONENT, action, "Airglide", friendly], signature="s"))
        now = [int(c) for c in now if int(c)]
        code = next((k for k in keys if k in now), now[0] if now else 0)      # ours, if it is one of theirs
        out[action] = QKeySequence(code).toString() if code else ""
    return out


# ---------------------------------------------------------------- the app's own D-Bus API
# Used by the Claude Code tool server (a separate process) to reach the bar:
# show status, ask the person to confirm, draw the pointer, find the person's app.
APP_PATH = "/App"
APP_IFACE = "org.airglide.App"
app_handlers: dict[str, callable] = {}


class _App(dbus.service.Object):
    @dbus.service.method(APP_IFACE, in_signature="s", out_signature="")
    def status(self, text):
        app_handlers["status"](str(text))

    @dbus.service.method(APP_IFACE, in_signature="s", out_signature="b",
                         async_callbacks=("reply_ok", "reply_err"))
    def confirm(self, question, reply_ok, reply_err):
        # Waiting for the person must not block the bus loop (KWin replies arrive on it).
        def wait():
            try:
                reply_ok(bool(app_handlers["confirm"](str(question))))
            except Exception as e:
                reply_err(dbus.DBusException(str(e)))
        threading.Thread(target=wait, daemon=True).start()

    @dbus.service.method(APP_IFACE, in_signature="dds", out_signature="")
    def point(self, x, y, label):
        app_handlers["point"](float(x), float(y), str(label))

    @dbus.service.method(APP_IFACE, in_signature="", out_signature="s")
    def focusTarget(self):
        return json.dumps(app_handlers["focus_target"]())

    @dbus.service.method(APP_IFACE, in_signature="", out_signature="i")
    def requestId(self):
        d = app_handlers["request_id"]()
        return -1 if d is None else int(d)

    @dbus.service.method(APP_IFACE, in_signature="", out_signature="s")
    def dictationState(self):
        return json.dumps(app_handlers["dictation"]())

    @dbus.service.method(APP_IFACE, in_signature="", out_signature="s")
    def targetInfo(self):
        return json.dumps(app_handlers["target_info"]())


def export_app() -> None:
    _App(_bus, APP_PATH)


def app_proxy():
    """Called from the tool server process."""
    start()
    return dbus.Interface(_bus.get_object(BUS_NAME, APP_PATH), APP_IFACE)
