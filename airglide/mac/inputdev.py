"""Keyboard and pointer on macOS, through Quartz events (needs the Accessibility permission).

Same interface as the Linux uinput module. Coordinates are global points with the origin at the
top left of the main screen, like everything else here. Key names are xdotool style; "super",
"meta", "win" and "cmd" are ⌘, "alt" and "option" are ⌥.
"""
from __future__ import annotations

import threading
import time

import Quartz

BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 0x110, 0x111, 0x112   # same ids as on Linux

KEYS: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11,
    "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21,
    "6": 22, "5": 23, "equal": 24, "=": 24, "9": 25, "7": 26, "minus": 27, "-": 27, "8": 28,
    "0": 29, "bracketright": 30, "]": 30, "o": 31, "u": 32, "bracketleft": 33, "[": 33, "i": 34,
    "p": 35, "return": 36, "enter": 36, "l": 37, "j": 38, "apostrophe": 39, "'": 39, "k": 40,
    "semicolon": 41, ";": 41, "backslash": 42, "\\": 42, "comma": 43, ",": 43, "slash": 44,
    "/": 44, "n": 45, "m": 46, "period": 47, ".": 47, "tab": 48, "space": 49, " ": 49,
    "grave": 50, "`": 50, "backspace": 51, "escape": 53, "esc": 53,
    "cmd": 55, "command": 55, "super": 55, "super_l": 55, "meta": 55, "win": 55,
    "shift": 56, "shift_l": 56, "capslock": 57, "caps_lock": 57,
    "alt": 58, "alt_l": 58, "option": 58, "ctrl": 59, "control": 59, "ctrl_l": 59, "control_l": 59,
    "shift_r": 60, "alt_r": 61, "altgr": 61, "ctrl_r": 62, "control_r": 62, "super_r": 54,
    "kp_decimal": 65, "kp_multiply": 67, "kp_add": 69, "kp_divide": 75, "kp_enter": 76,
    "kp_subtract": 78, "kp_0": 82, "kp_1": 83, "kp_2": 84, "kp_3": 85, "kp_4": 86, "kp_5": 87,
    "kp_6": 88, "kp_7": 89, "kp_8": 91, "kp_9": 92,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "insert": 114, "help": 114, "home": 115, "page_up": 116, "pageup": 116, "prior": 116,
    "delete": 117, "end": 119, "page_down": 121, "pagedown": 121, "next": 121,
    "left": 123, "right": 124, "down": 125, "up": 126,
}
FLAGS = {55: Quartz.kCGEventFlagMaskCommand, 54: Quartz.kCGEventFlagMaskCommand,
         56: Quartz.kCGEventFlagMaskShift, 60: Quartz.kCGEventFlagMaskShift,
         58: Quartz.kCGEventFlagMaskAlternate, 61: Quartz.kCGEventFlagMaskAlternate,
         59: Quartz.kCGEventFlagMaskControl, 62: Quartz.kCGEventFlagMaskControl}
# Media keys are "system defined" events, not key codes.
MEDIA = {"audioplay": 16, "xf86audioplay": 16, "audionext": 17, "xf86audionext": 17,
         "audioprev": 18, "xf86audioprev": 18, "audioraisevolume": 0, "xf86audioraisevolume": 0,
         "audiolowervolume": 1, "xf86audiolowervolume": 1, "audiomute": 7, "xf86audiomute": 7}
SHIFTED = {"!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8",
           "(": "9", ")": "0", "_": "-", "+": "=", "{": "[", "}": "]", "|": "\\", ":": ";",
           '"': "'", "~": "`", "<": ",", ">": ".", "?": "/"}


def key_code(name: str) -> int:
    n = name.strip().lower()
    if n in KEYS:
        return KEYS[n]
    raise ValueError(f"unknown key '{name}'")


def parse_combo(combo: str) -> list[int]:
    """'ctrl+shift+t' -> key codes, modifiers first. A shifted symbol like '?' adds shift."""
    codes = []
    for part in combo.replace(" ", "").split("+") if combo.strip() != "+" else ["+"]:
        if not part:
            continue
        p = part.lower()
        if p in SHIFTED:
            codes += [KEYS["shift"], KEYS[SHIFTED[p]]]
        elif len(part) == 1 and part.isupper():
            codes += [KEYS["shift"], KEYS[p]]
        else:
            codes.append(key_code(p))
    return codes


def _post(ev) -> None:
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)


def _media(key: int) -> None:
    from AppKit import NSEvent
    for down in (True, False):
        state = 0xA if down else 0xB
        ev = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            14, (0, 0), state << 8, 0, 0, None, 8, (key << 16) | (state << 8), -1)
        _post(ev.CGEvent())
        time.sleep(0.02)


class VirtualInput:
    """Keyboard + pointer. Use from one thread at a time (a lock guards it)."""

    def __init__(self, desktop_width: int = 0, desktop_height: int = 0):
        self.lock = threading.Lock()
        self.pos: tuple[int, int] | None = None
        self.flags = 0          # modifiers held by modifiers_down

    def close(self) -> None:
        pass

    # ---- keyboard ----
    def _key(self, code: int, down: bool, flags: int) -> None:
        ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(ev, flags)
        _post(ev)
        time.sleep(0.008)

    def _combo(self, codes: list[int], down_up: bool = True) -> None:
        flags = self.flags
        for c in codes:   # modifiers first, each adding its flag
            flags |= FLAGS.get(c, 0)
            self._key(c, True, flags)
        time.sleep(0.02)
        for c in reversed(codes):
            self._key(c, False, flags)
            flags &= ~FLAGS.get(c, 0)

    # stop: an event that ends it early, always with the keys up again.
    def press(self, combo: str, repeat: int = 1, stop: threading.Event | None = None) -> None:
        name = combo.strip().lower()
        with self.lock:
            for _ in range(max(1, repeat)):
                if stop is not None and stop.is_set():
                    return
                if name in MEDIA:
                    _media(MEDIA[name])
                else:
                    self._combo(parse_combo(combo))
                time.sleep(0.03)

    def hold(self, combo: str, seconds: float, stop: threading.Event | None = None) -> None:
        codes = parse_combo(combo)
        with self.lock:
            flags = self.flags
            for c in codes:
                flags |= FLAGS.get(c, 0)
                self._key(c, True, flags)
            (stop or threading.Event()).wait(min(seconds, 30))
            for c in reversed(codes):
                self._key(c, False, flags)
                flags &= ~FLAGS.get(c, 0)

    def modifiers_down(self, mods: str | None) -> list[int]:
        if not mods:
            return []
        codes = parse_combo(mods)
        for c in codes:
            self.flags |= FLAGS.get(c, 0)
            self._key(c, True, self.flags)
        return codes

    def modifiers_up(self, codes: list[int]) -> None:
        for c in reversed(codes):
            self.flags &= ~FLAGS.get(c, 0)
            self._key(c, False, self.flags)

    # ---- pointer ----
    def _mouse(self, etype, x: float, y: float, btn: int = 0, clicks: int = 1) -> None:
        ev = Quartz.CGEventCreateMouseEvent(None, etype, (x, y), btn)
        if clicks > 1:
            Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, clicks)
        if self.flags:
            Quartz.CGEventSetFlags(ev, self.flags)
        _post(ev)

    def _here(self) -> tuple[float, float]:
        loc = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        return loc.x, loc.y

    def move(self, x: float, y: float) -> None:
        with self.lock:
            self._mouse(Quartz.kCGEventMouseMoved, x, y)
            self.pos = (int(x), int(y))
            time.sleep(0.03)

    def glide(self, x: float, y: float, steps: int = 12, dragging: bool = False) -> None:
        """Move with a short visible glide, so the person sees where it goes."""
        etype = Quartz.kCGEventLeftMouseDragged if dragging else Quartz.kCGEventMouseMoved
        with self.lock:
            x0, y0 = self._here()
            for i in range(1, steps + 1):
                t = i / steps
                t = t * t * (3 - 2 * t)
                self._mouse(etype, x0 + (x - x0) * t, y0 + (y - y0) * t)
                time.sleep(0.012)
            self.pos = (int(x), int(y))

    def _button_types(self, btn: int):
        if btn == BTN_RIGHT:
            return Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp, Quartz.kCGMouseButtonRight
        if btn == BTN_MIDDLE:
            return Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp, Quartz.kCGMouseButtonCenter
        return Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp, Quartz.kCGMouseButtonLeft

    def button(self, btn: int, down: bool) -> None:
        d, u, b = self._button_types(btn)
        with self.lock:
            x, y = self._here()
            self._mouse(d if down else u, x, y, b)
            time.sleep(0.02)

    def click(self, x: float | None, y: float | None, btn: int = BTN_LEFT, count: int = 1,
              mods: str | None = None) -> None:
        if x is not None and y is not None:
            self.glide(x, y)
            time.sleep(0.05)
        d, u, b = self._button_types(btn)
        with self.lock:
            held = self.modifiers_down(mods)
            px, py = self._here()
            for n in range(1, count + 1):
                self._mouse(d, px, py, b, n)
                time.sleep(0.03)
                self._mouse(u, px, py, b, n)
                time.sleep(0.06)
            self.modifiers_up(held)

    def drag(self, x0: float, y0: float, x1: float, y1: float, mods: str | None = None) -> None:
        self.glide(x0, y0)
        with self.lock:
            held = self.modifiers_down(mods)
            self._mouse(Quartz.kCGEventLeftMouseDown, x0, y0, Quartz.kCGMouseButtonLeft)
        time.sleep(0.08)
        self.glide(x1, y1, steps=24, dragging=True)
        time.sleep(0.08)
        with self.lock:
            self._mouse(Quartz.kCGEventLeftMouseUp, x1, y1, Quartz.kCGMouseButtonLeft)
            self.modifiers_up(held)

    def scroll(self, direction: str, amount: int = 3, x: float | None = None, y: float | None = None,
               mods: str | None = None, stop: threading.Event | None = None) -> None:
        if x is not None and y is not None:
            self.glide(x, y)
        dy, dx = {"up": (1, 0), "down": (-1, 0), "left": (0, 1), "right": (0, -1)}[direction]
        with self.lock:
            held = self.modifiers_down(mods)
            for _ in range(max(1, min(amount, 50))):
                if stop is not None and stop.is_set():
                    break
                ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 2, dy * 3, dx * 3)
                if self.flags:
                    Quartz.CGEventSetFlags(ev, self.flags)
                _post(ev)
                time.sleep(0.03)
            self.modifiers_up(held)
