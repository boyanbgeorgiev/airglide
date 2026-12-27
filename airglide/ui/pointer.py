"""The marker on the screen: "here it is". The wing flies in and stops with its nose at the spot,
two rings show how big the place is, and a small label says what it is. Clicks go through it.
"""
from __future__ import annotations

import math
import threading
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .. import kwin
from . import icons
from .theme import DARK, T

CAPTION = "Airglide pointer"      # how the window is found from outside: must not change
W, H = 380, 176
STAY, FLY, FADE = 5.0, .32, .35   # s
LABEL = 270                       # the widest label
NOSE, NOSE_UP = QPointF(14.6, -5.2), 20   # where the wing's nose is in its 32-unit box; how much it climbs


def _c(name: str, alpha: float | None = None) -> QColor:
    """Always the dark look: it lies on other apps, light or dark, and is read in a second."""
    v = DARK[name]
    q = QColor(v) if isinstance(v, str) else QColor(*v)
    if alpha is not None:
        q.setAlphaF(alpha)
    return q


class Pointer(QWidget):
    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowTransparentForInput
                         | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)
        self.setWindowTitle(CAPTION)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedSize(W, H)
        self.label = ""
        self.started = 0.0
        self.flip = (1, 1)            # -1: the wing and the label are at the left of / above the spot
        self.spot = QPointF(60, 60)
        self.anim = QTimer(self)
        self.anim.timeout.connect(self._tick)
        self.seq = 0

    def show_at(self, x: float, y: float, label: str):
        """x, y: desktop pixels."""
        self.label = " ".join((label or "").split())
        screen = next((s.geometry() for s in QGuiApplication.screens() if s.geometry().contains(int(x), int(y))), None)
        right = screen is None or x + W - 60 < screen.right()
        below = screen is None or y + H - 60 < screen.bottom()
        self.flip = (1 if right else -1, 1 if below else -1)
        self.spot = QPointF(60 if right else W - 60, 60 if below else H - 60)
        self.started = time.time()
        self.seq += 1
        seq = self.seq
        self.show()
        self.anim.start(16)
        x0, y0 = round(x - self.spot.x()), round(y - self.spot.y())

        def place():
            for _ in range(6):        # the window may not be there yet
                if seq != self.seq:
                    return
                try:
                    if kwin.place_own(CAPTION, "at", W, H, x0, y0) is not None:
                        return
                except Exception as e:
                    print(f"pointer: {e!r}")
                time.sleep(.05)
        threading.Thread(target=place, daemon=True).start()

    def _tick(self):
        t = time.time() - self.started
        if t > STAY:
            self.anim.stop()
            self.hide()
            return
        if T.calm:                    # nothing moves: paint now and then only
            self.anim.setInterval(200)
        self.update()

    def hideEvent(self, e):
        self.anim.stop()
        super().hideEvent(e)

    def paintEvent(self, _):
        t = time.time() - self.started
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        fly = 1.0 if T.calm else min(1.0, t / FLY)
        fly = 1 - (1 - fly) ** 3
        p.setOpacity(max(0.0, min(1.0, t / .12, (STAY - t) / FADE)) if not T.calm else 1.0)
        fx, fy = self.flip
        c = self.spot
        # Two rings, blue on a white rim: that shows on any page, and the middle stays free to read.
        beat = 0.0 if T.calm or t > 3.4 else (t % 1.1) / 1.1
        for r, a in ((14, 1.0), (14 + 16 * beat, (1 - beat) ** 1.5 if beat else 0.0)):
            if a > .02:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(255, 255, 255, int(235 * a)), 5.6))
                p.drawEllipse(c, r, r)
                p.setPen(QPen(QColor(21, 125, 170, int(255 * a)), 2.8))
                p.drawEllipse(c, r, r)
        # The wing comes along a shallow curve and stops outside the ring, its nose at the spot.
        far, size = 1 - fly, 42
        turn = math.radians(40 + 22 * far)
        d = 21 + 64 * far
        p.save()
        p.translate(c.x() + fx * d * math.cos(turn), c.y() + fy * d * math.sin(turn))
        p.scale(-fx, -fy if fy > 0 else 1)
        if fy > 0:                    # below the spot: it climbs up to it
            p.scale(1, -1)
        lean = math.degrees(turn) * (-1 if fy > 0 else 1)
        p.rotate(lean + NOSE_UP)
        icons.paint_wing(p, -NOSE.x() * size / 32, -NOSE.y() * size / 32, size, QColor("#157DAA"), 0, QColor(255, 255, 255, 240), 2.6)
        p.restore()
        if self.label:
            self._paint_label(p, c, fx, fy)

    def _paint_label(self, p: QPainter, c: QPointF, fx: int, fy: int):
        font = T.font("ui", 600)
        p.setFont(font)
        fm = p.fontMetrics()
        text = fm.elidedText(self.label, Qt.ElideRight, LABEL - 28)
        w, h = fm.horizontalAdvance(text) + 28, T.px(34)
        x = c.x() + 38 if fx > 0 else c.x() - 38 - w
        y = c.y() + 50 if fy > 0 else c.y() - 50 - h
        r = QRectF(x, y, w, h)
        p.setPen(Qt.NoPen)
        for grow, a in ((5, 14), (3, 26), (1.5, 44)):
            p.setBrush(QColor(4, 10, 14, a))
            p.drawRoundedRect(r.adjusted(-grow, -grow + 2, grow, grow + 2), h / 2 + grow, h / 2 + grow)
        p.setBrush(_c("card"))
        p.drawRoundedRect(r, h / 2, h / 2)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 215), 1.5))
        p.drawRoundedRect(r, h / 2, h / 2)
        p.setPen(_c("t1"))
        p.drawText(r, Qt.AlignCenter, text)
