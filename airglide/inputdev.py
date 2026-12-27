"""Keyboard and pointer input through /dev/uinput, with no daemon.

Two virtual devices are created:
- a keyboard that presses keys by Linux key code (layout independent for shortcuts),
- an absolute pointer (like a VM tablet) so a click lands exactly where asked,
  without pointer acceleration getting in the way.

Coordinates given to the pointer are in desktop pixels (the bounding box of all
screens, as KWin lays them out).
"""
from __future__ import annotations

import fcntl
import os
import struct
import threading
import time

EV_SYN, EV_KEY, EV_REL, EV_ABS = 0, 1, 2, 3
SYN_REPORT = 0
REL_HWHEEL, REL_WHEEL = 6, 8
REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES = 11, 12
ABS_X, ABS_Y = 0, 1
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 0x110, 0x111, 0x112
BUS_USB = 0x03

UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_SET_RELBIT = 0x40045566
UI_SET_ABSBIT = 0x40045567
UI_DEV_SETUP = 0x405C5503
UI_ABS_SETUP = 0x401C5504
UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502

ABS_MAX = 32767

# xdotool-style key names (what Claude's computer tool uses) -> Linux key codes.
KEYS: dict[str, int] = {
    "escape": 1, "esc": 1,
    "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9, "9": 10, "0": 11,
    "minus": 12, "-": 12, "equal": 13, "=": 13, "backspace": 14, "tab": 15,
    "q": 16, "w": 17, "e": 18, "r": 19, "t": 20, "y": 21, "u": 22, "i": 23, "o": 24, "p": 25,
    "bracketleft": 26, "[": 26, "bracketright": 27, "]": 27,
    "return": 28, "enter": 28, "kp_enter": 96,
    "ctrl": 29, "control": 29, "control_l": 29, "ctrl_l": 29,
    "a": 30, "s": 31, "d": 32, "f": 33, "g": 34, "h": 35, "j": 36, "k": 37, "l": 38,
    "semicolon": 39, ";": 39, "apostrophe": 40, "'": 40, "grave": 41, "`": 41,
    "shift": 42, "shift_l": 42, "backslash": 43, "\\": 43,
    "z": 44, "x": 45, "c": 46, "v": 47, "b": 48, "n": 49, "m": 50,
    "comma": 51, ",": 51, "period": 52, ".": 52, "slash": 53, "/": 53,
    "shift_r": 54, "kp_multiply": 55, "alt": 56, "alt_l": 56, "space": 57, " ": 57,
    "capslock": 58, "caps_lock": 58,
    "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64, "f7": 65, "f8": 66,
    "f9": 67, "f10": 68, "f11": 87, "f12": 88,
    "kp_7": 71, "kp_8": 72, "kp_9": 73, "kp_subtract": 74, "kp_4": 75, "kp_5": 76, "kp_6": 77,
    "kp_add": 78, "kp_1": 79, "kp_2": 80, "kp_3": 81, "kp_0": 82, "kp_decimal": 83,
    "ctrl_r": 97, "control_r": 97, "kp_divide": 98, "print": 99, "sysrq": 99,
    "alt_r": 100, "altgr": 100, "iso_level3_shift": 100,
    "home": 102, "up": 103, "page_up": 104, "pageup": 104, "prior": 104,
    "left": 105, "right": 106, "end": 107, "down": 108,
    "page_down": 109, "pagedown": 109, "next": 109, "insert": 110, "delete": 111,
    "audiomute": 113, "xf86audiomute": 113, "audiolowervolume": 114, "xf86audiolowervolume": 114,
    "audioraisevolume": 115, "xf86audioraisevolume": 115,
    "pause": 119, "super": 125, "super_l": 125, "meta": 125, "win": 125, "cmd": 125,
    "super_r": 126, "menu": 127,
    "audioplay": 164, "xf86audioplay": 164, "audionext": 163, "xf86audionext": 163,
    "audioprev": 165, "xf86audioprev": 165,
}
MODIFIERS = {"ctrl", "control", "control_l", "ctrl_l", "ctrl_r", "control_r", "shift",
             "shift_l", "shift_r", "alt", "alt_l", "alt_r", "altgr", "super", "super_l",
             "super_r", "meta", "win", "cmd"}
SHIFTED = {  # US layout characters that need shift
    "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8",
    "(": "9", ")": "0", "_": "-", "+": "=", "{": "[", "}": "]", "|": "\\", ":": ";",
    '"': "'", "~": "`", "<": ",", ">": ".", "?": "/",
}


def key_code(name: str) -> int:
    n = name.strip()
    low = n.lower()
    if low in KEYS:
        return KEYS[low]
    raise ValueError(f"unknown key: {name}")


def parse_combo(combo: str) -> list[int]:
    """'ctrl+shift+t' -> [29, 42, 20]. Single shifted chars like '+' add shift."""
    parts = [p for p in combo.replace(" ", "").split("+") if p] if combo.strip() != "+" else ["+"]
    if combo.endswith("++"):
        parts.append("+")
    codes: list[int] = []
    for p in parts:
        if len(p) == 1 and p in SHIFTED:
            codes += [KEYS["shift"], KEYS[SHIFTED[p]]]
        elif len(p) == 1 and p.isalpha() and p.isupper():
            codes += [KEYS["shift"], KEYS[p.lower()]]
        else:
            codes.append(key_code(p))
    return codes


def _event(fd: int, etype: int, code: int, value: int) -> None:
    now = time.time()
    sec = int(now)
    usec = int((now - sec) * 1_000_000)
    os.write(fd, struct.pack("llHHi", sec, usec, etype, code, value))


def _syn(fd: int) -> None:
    _event(fd, EV_SYN, SYN_REPORT, 0)


def _setup(fd: int, name: str, product: int) -> None:
    raw = name.encode()[:79]
    fcntl.ioctl(fd, UI_DEV_SETUP, struct.pack("HHHH80sI", BUS_USB, 0x1209, product, 1, raw, 0))


class VirtualInput:
    """Keyboard + absolute pointer. Use from one thread at a time (a lock guards it)."""

    def __init__(self, desktop_width: int, desktop_height: int):
        self.width = desktop_width
        self.height = desktop_height
        self.lock = threading.Lock()
        self.kbd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        fcntl.ioctl(self.kbd, UI_SET_EVBIT, EV_KEY)
        for code in sorted(set(KEYS.values())):
            fcntl.ioctl(self.kbd, UI_SET_KEYBIT, code)
        _setup(self.kbd, "airglide keyboard", 0xA161)
        fcntl.ioctl(self.kbd, UI_DEV_CREATE)

        self.ptr = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        fcntl.ioctl(self.ptr, UI_SET_EVBIT, EV_KEY)
        for b in (BTN_LEFT, BTN_RIGHT, BTN_MIDDLE):
            fcntl.ioctl(self.ptr, UI_SET_KEYBIT, b)
        fcntl.ioctl(self.ptr, UI_SET_EVBIT, EV_REL)
        for r in (REL_WHEEL, REL_HWHEEL, REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES):
            fcntl.ioctl(self.ptr, UI_SET_RELBIT, r)
        fcntl.ioctl(self.ptr, UI_SET_EVBIT, EV_ABS)
        for axis in (ABS_X, ABS_Y):
            fcntl.ioctl(self.ptr, UI_SET_ABSBIT, axis)
            # code, pad, value, minimum, maximum, fuzz, flat, resolution
            fcntl.ioctl(self.ptr, UI_ABS_SETUP, struct.pack("Hxxiiiiii", axis, 0, 0, ABS_MAX, 0, 0, 0))
        _setup(self.ptr, "airglide pointer", 0xA162)
        fcntl.ioctl(self.ptr, UI_DEV_CREATE)
        self.pos: tuple[int, int] | None = None
        time.sleep(0.4)  # let the compositor pick the devices up

    def close(self) -> None:
        for fd in (self.kbd, self.ptr):
            try:
                fcntl.ioctl(fd, UI_DEV_DESTROY)
                os.close(fd)
            except OSError:
                pass

    # ---- keyboard ----
    def _keys(self, codes: list[int], value: int) -> None:
        for c in codes:
            _event(self.kbd, EV_KEY, c, value)
            _syn(self.kbd)
            time.sleep(0.008)

    # stop: an event that ends it early, always with the keys up again.
    def press(self, combo: str, repeat: int = 1, stop: threading.Event | None = None) -> None:
        codes = parse_combo(combo)
        with self.lock:
            for _ in range(max(1, repeat)):
                if stop is not None and stop.is_set():
                    return
                self._keys(codes, 1)
                time.sleep(0.02)
                self._keys(list(reversed(codes)), 0)
                time.sleep(0.03)

    def hold(self, combo: str, seconds: float, stop: threading.Event | None = None) -> None:
        codes = parse_combo(combo)
        with self.lock:
            self._keys(codes, 1)
            (stop or threading.Event()).wait(min(seconds, 30))
            self._keys(list(reversed(codes)), 0)

    def modifiers_down(self, mods: str | None) -> list[int]:
        if not mods:
            return []
        codes = parse_combo(mods)
        self._keys(codes, 1)
        return codes

    def modifiers_up(self, codes: list[int]) -> None:
        if codes:
            self._keys(list(reversed(codes)), 0)

    # ---- pointer ----
    def _abs(self, x: float, y: float) -> None:
        x = min(max(x, 0), self.width - 1)
        y = min(max(y, 0), self.height - 1)
        ax = round(x * ABS_MAX / max(self.width - 1, 1))
        ay = round(y * ABS_MAX / max(self.height - 1, 1))
        _event(self.ptr, EV_ABS, ABS_X, ax)
        _event(self.ptr, EV_ABS, ABS_Y, ay)
        _syn(self.ptr)
        self.pos = (int(x), int(y))

    def move(self, x: float, y: float) -> None:
        with self.lock:
            self._abs(x, y)
            time.sleep(0.03)

    def glide(self, x: float, y: float, steps: int = 12) -> None:
        """Move with a short visible glide, so the person sees where it goes."""
        with self.lock:
            if self.pos is None:
                self._abs(x, y)
                return
            x0, y0 = self.pos
            for i in range(1, steps + 1):
                t = i / steps
                t = t * t * (3 - 2 * t)
                self._abs(x0 + (x - x0) * t, y0 + (y - y0) * t)
                time.sleep(0.012)

    def button(self, btn: int, down: bool) -> None:
        with self.lock:
            _event(self.ptr, EV_KEY, btn, 1 if down else 0)
            _syn(self.ptr)
            time.sleep(0.02)

    def click(self, x: float | None, y: float | None, btn: int = BTN_LEFT, count: int = 1,
              mods: str | None = None) -> None:
        if x is not None and y is not None:
            self.glide(x, y)
            time.sleep(0.05)
        with self.lock:
            held = self.modifiers_down(mods)
            for _ in range(count):
                _event(self.ptr, EV_KEY, btn, 1)
                _syn(self.ptr)
                time.sleep(0.03)
                _event(self.ptr, EV_KEY, btn, 0)
                _syn(self.ptr)
                time.sleep(0.06)
            self.modifiers_up(held)

    def drag(self, x0: float, y0: float, x1: float, y1: float, mods: str | None = None) -> None:
        self.glide(x0, y0)
        with self.lock:
            held = self.modifiers_down(mods)
            _event(self.ptr, EV_KEY, BTN_LEFT, 1)
            _syn(self.ptr)
        time.sleep(0.08)
        self.glide(x1, y1, steps=24)
        time.sleep(0.08)
        with self.lock:
            _event(self.ptr, EV_KEY, BTN_LEFT, 0)
            _syn(self.ptr)
            self.modifiers_up(held)

    def scroll(self, direction: str, amount: int = 3, x: float | None = None, y: float | None = None,
               mods: str | None = None, stop: threading.Event | None = None) -> None:
        if x is not None and y is not None:
            self.glide(x, y)
        axis, lo, sign = {
            "up": (REL_WHEEL, REL_WHEEL_HI_RES, 1), "down": (REL_WHEEL, REL_WHEEL_HI_RES, -1),
            "left": (REL_HWHEEL, REL_HWHEEL_HI_RES, -1), "right": (REL_HWHEEL, REL_HWHEEL_HI_RES, 1),
        }[direction]
        with self.lock:
            held = self.modifiers_down(mods)
            for _ in range(max(1, min(amount, 50))):
                if stop is not None and stop.is_set():
                    break
                _event(self.ptr, EV_REL, axis, sign)
                _event(self.ptr, EV_REL, lo, sign * 120)
                _syn(self.ptr)
                time.sleep(0.03)
            self.modifiers_up(held)
