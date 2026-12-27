"""Puts the bar where it belongs. The desktop does the moving (a Wayland window cannot), which
takes a moment, so it is asked from a thread, one request at a time: the newest wins."""
from __future__ import annotations

import threading
import time

from PySide6.QtCore import QObject, Signal

from .. import kwin


class Placer(QObject):
    placed = Signal(object)       # {"x", "y", "top", "bottom"} of the window, or None if it failed

    def __init__(self, caption: str):
        super().__init__()
        self.caption = caption
        self.cond = threading.Condition()
        self.next: dict | None = None
        self.over = False
        threading.Thread(target=self._loop, daemon=True, name="placer").start()

    def ask(self, **want) -> None:
        with self.cond:
            if self.next and want.get("activate") is None:      # who gets the keyboard was already asked for
                want["activate"] = self.next.get("activate")
            self.next = want
            self.cond.notify()

    def close(self) -> None:
        with self.cond:
            self.over = True
            self.cond.notify()

    def _loop(self):
        while True:
            with self.cond:
                while self.next is None and not self.over:
                    self.cond.wait()
                if self.over:
                    return
                want, self.next = self.next, None
            pos = None
            for i in range(12):   # the window may not be on the screen yet
                try:
                    pos = kwin.place_own(self.caption, "top", **want)
                except Exception as e:
                    print(f"place: {e!r}")
                if pos is not None or self.next is not None or self.over:
                    break
                time.sleep(.03 + .02 * i)
            try:
                if self.next is None and not self.over:
                    self.placed.emit(pos)
            except RuntimeError:      # the app is closing
                return
