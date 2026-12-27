"""The line: Airglide's one moving thing, and the only divider in the interface.

A wing flies along it. Warm while it is the person's turn (their voice keeps the wing up, and
when they go quiet it glides down to a mark and lands exactly when the microphone stops), cool
while Airglide works: then the line is the whole task on a time axis, with a mark for each step
at the moment it happened (dot: did something, ring: read something, amber: it failed).

It repaints only while something is happening, and only its own strip.
"""
from __future__ import annotations

import math
import time
from collections import deque

from PySide6.QtCore import QElapsedTimer, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from . import icons
from .theme import T, mix

HEIGHT = {"rest": 14, "ready": 54, "listen": 62, "land": 62, "work": 30, "flat": 20, "fork": 104,
          "broken": 26, "turn": 40, "bend": 24, "follow": 30}
SCALES = (30, 60, 120, 300, 600, 1200, 3600, 7200)     # s: how much time the work line spans
LEFT, RIGHT = 24, 24
RUNWAY = 74            # the landing mark, from the right edge
MOVING = {"ready", "listen", "land", "work", "turn", "follow"}


def ease_out(k: float) -> float:
    k = max(0.0, min(1.0, k))
    return 1 - (1 - k) ** 3


def breeze(x: float, t: float, a: float) -> float:
    return a * (.62 * math.sin(x / 33 - 1.7 * t) + .38 * math.sin(x / 19 - 2.6 * t + 1.3))


def mark_kind(step_kind: str) -> str:
    """Which steps get a mark on the line."""
    return {"tool": "did", "result": "read", "error": "error"}.get(step_kind, "")


def span_for(seconds: float) -> int:
    return next((s for s in SCALES if seconds <= .92 * s), SCALES[-1])


class AirLine(QWidget):
    picked = Signal(int)                # a mark was clicked: its index in `marks`

    def __init__(self, parent=None, mode: str = "rest", bg: str = "card"):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.bg = bg
        self.clock = QElapsedTimer()
        self.clock.start()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.mode = ""
        self.level = 0.0                # their voice now, 0..1
        self._smooth = 0.0
        self.levels: deque = deque(maxlen=160)      # smoothed level, newest last, one per 1/30 s
        self.left = 0.0                 # s until the microphone stops
        self.total = 2.5                # s of quiet it waits
        self._drop = 0.0                # how far the landing has gone, 0..1 (eased back up on speech)
        self.elapsed = 0.0              # s the task has run
        self.started = 0.0              # time.time() when it started; 0 = `elapsed` is fixed
        self.span = 30.0
        self.marks: list[tuple[float, str, str]] = []    # (seconds, did|read|error, text)
        self.thinking = True
        self.duo = False                # a task from another agent: a second line flies along
        self.ends: tuple[float, float, float] = (300, 20, 66)    # fork: x of the buttons, y of each
        self.hot = -1                   # fork: which arm the pointer is on (0 yes, 1 no)
        self.tone = ""                  # broken: "warn" or "bad"
        self._hover = -1
        self._last = 0.0
        self.shape = None               # gives the outline to stay inside, for a line on a card's edge
        self.setMouseTracking(True)
        self.set_mode(mode)
        T.changed.connect(self.update)

    # ------------------------------------------------------------ state
    def set_mode(self, mode: str, height: int | None = None) -> None:
        if mode != self.mode:
            if mode in ("ready", "listen") and self.mode not in ("ready", "listen", "land"):
                self.levels.clear()
                self._smooth = 0.0
                self._drop = 0.0
            self.mode = mode
        self.setFixedHeight(height or HEIGHT.get(mode, 24))
        self._run()
        self.update()

    def set_level(self, v: float) -> None:
        self.level = max(0.0, min(1.0, v))

    def set_quiet(self, left: float, total: float) -> None:
        """How long until the microphone stops by itself (total <= 0: only by hand)."""
        self.left, self.total = left, total

    def set_work(self, started: float, marks: list, thinking: bool = False, duo: bool = False) -> None:
        self.started, self.marks, self.thinking, self.duo = started, marks, thinking, duo
        self.elapsed = max(0.0, time.time() - started) if started else self.elapsed
        want = span_for(self.elapsed)
        if self.span not in SCALES or want < self.span:
            self.span = float(want)
        self.update()

    def set_done(self, seconds: float, marks: list) -> None:
        """A finished task: its line at rest, the steps still on it."""
        self.started, self.elapsed, self.marks = 0.0, max(seconds, .1), marks

    def _run(self) -> None:
        moving = self.mode in MOVING and self.isVisible() and not (T.calm and self.mode in ("ready", "turn"))
        if moving:
            ms = 33 if self.mode in ("listen", "land", "follow") else 50
            if T.calm:
                ms = 100
            if not self.timer.isActive() or self.timer.interval() != ms:
                self._last = self.now()
                self.timer.start(ms)
        else:
            self.timer.stop()

    def now(self) -> float:
        return self.clock.elapsed() / 1000

    def showEvent(self, e):
        super().showEvent(e)
        self._run()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.timer.stop()

    def _tick(self):
        now = self.now()
        dt, self._last = min(.2, now - self._last), now
        if self.mode in ("ready", "listen", "land", "follow"):
            k = .38 if self.level > self._smooth else .13
            for _ in range(max(1, round(dt * 30))):
                self._smooth += (min(1.0, self.level * 1.7) - self._smooth) * k
                self.levels.append(self._smooth)
            want = 0.0
            if self.mode == "land" and self.total > 0:
                want = 1 - max(0.0, min(1.0, self.left / self.total))
            # Down exactly with the countdown; back up quickly when they speak again.
            self._drop = want if want >= self._drop else max(want, self._drop - dt / .22)
        elif self.mode == "work":
            if self.started:
                self.elapsed = time.time() - self.started
            want = float(span_for(self.elapsed))
            if want > self.span:
                self.span = want if T.calm else min(want, self.span + (want - self.span) * min(1, dt * 7) + dt * want * .4)
        self.update()

    # ------------------------------------------------------------ drawing helpers
    def _pen(self, c: QColor, w: float) -> QPen:
        return QPen(c, w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)

    def _hair(self, p, x0, x1, y):
        if x1 > x0:
            p.setPen(QPen(T.c("hair"), 1))
            p.drawLine(QPointF(x0, y), QPointF(x1, y))

    def _fade(self, p, width: float, h: float):
        """The line comes out of nothing at the left: the card's colour over it, not a gradient pen
        (much cheaper to paint)."""
        c = T.c(self.bg)
        g = QLinearGradient(0, 0, width, 0)
        for at, a in ((0, 1), (.25, .82), (.6, .38), (1, 0)):
            c.setAlphaF(a)
            g.setColorAt(at, c)
        p.fillRect(QRectF(0, 0, width, h), g)

    def _curve(self, p, f, x0, x1, step, pen):
        pts = QPolygonF()
        x = x0
        while x < x1:
            pts.append(QPointF(x, f(x)))
            x += step
        pts.append(QPointF(x1, f(x1)))
        p.setPen(pen)
        p.drawPolyline(pts)

    def _dots(self, p, path: QPainterPath, color, gap=8.0, r=.85, flow=0.0, a0=.75, a1=.75):
        n = path.length()
        p.setPen(Qt.NoPen)
        d = flow % gap
        while d < n:
            q = path.pointAtPercent(path.percentAtLength(d))
            color.setAlphaF(a0 + (a1 - a0) * d / max(n, 1))
            p.setBrush(color)
            p.drawEllipse(q, r, r)
            d += gap

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.shape:
            p.setClipPath(self.shape())
        getattr(self, "_paint_" + self.mode, self._paint_rest)(p, self.width(), self.height(), self.now())
        p.end()

    # ------------------------------------------------------------ the states
    def _paint_rest(self, p, w, h, t):
        self._hair(p, 0, w, h // 2 + .5)

    def _runway(self, p, w, ground, text: str, sun):
        """Where the wing will land: a short warm bar on the ground, and how long that is."""
        x = w - RUNWAY
        p.setPen(self._pen(sun, 2.6))
        p.drawLine(QPointF(x - 7, ground), QPointF(x + 7, ground))
        if text:
            p.setFont(T.font("time", 500))
            p.setPen(T.c("sunText"))
            p.drawText(QRectF(x + 3, ground - 21, 60, 16), Qt.AlignLeft | Qt.AlignVCenter, text)
        return x

    def _secs(self, s: float) -> str:
        return f"{s:.1f}".replace(".", ",").replace(",0", "") + " s"

    def _paint_ready(self, p, w, h, t):
        """The microphone is on, nobody has spoken: the wing waits, a dotted path invites the voice."""
        ground, sun = h - 9.5, T.c("sun")
        self._hair(p, 0, w, ground)
        path = QPainterPath(QPointF(66, ground - 7))
        path.cubicTo(150, ground - 14, w * .36, 14, w * .58, 13)
        path.cubicTo(w * .74, 12, w * .9, 14, w - 24, 15)
        self._dots(p, path, T.c("sun"), 9, .9, 0 if T.calm else t * 14, .85, .3)
        icons.paint_wing(p, 42, ground - 9 + (0 if T.calm else math.sin(t * 2) * .6), 27, sun, 8)

    def _paint_turn(self, p, w, h, t):
        """It needs them: the same waiting wing, lower."""
        self._paint_ready(p, w, h, t)

    def _level_at(self, back: float) -> float:
        """The voice `back` pixels behind the wing (the past flows left at 118 px/s)."""
        i = len(self.levels) - 1 - back / 118 * 30
        if i < 0 or not self.levels:
            return 0.0
        a = int(i)
        b = min(a + 1, len(self.levels) - 1)
        return self.levels[a] + (self.levels[b] - self.levels[a]) * (i - a)

    def _voice(self, p, w, h, t, drop: float, ground: float, top: float, sun: QColor):
        """The voice as three weaving strands of air; the wing rides at their head."""
        lvl = self._smooth
        x_up, y_up = w * .72, top + 9 - lvl * 5
        x_dn, y_dn = w - RUNWAY - 9, ground - 6
        k = drop
        gx = x_up + (x_dn - x_up) * k
        gy = y_up + (y_dn - y_up) * (k * k * .55 + k * .45)
        fade = w * .42
        self._hair(p, fade, w, ground)
        mid0 = h * .55

        def mid(x):
            u = x / gx
            return mid0 + (gy + 4 - mid0) * u ** 3

        amp = (h - 18) * .43
        if T.calm:
            amp *= .5
            t = 0
        phase = t * 6.4
        n = int(max(2, (gx - 6) / 4))
        xs = [i * (gx - 6) / n for i in range(n + 1)]
        env = [self._level_at(gx - x) * (.45 + .55 * x / gx) * min(1.0, (gx - x) / 34) for x in xs]
        mids = [mid(x) for x in xs]
        for sw, wave, a, ph, op in ((1.1, .118, .55, 4.2, .42), (1.4, .062, .75, 2.1, .6), (2.2, .084, 1, 0, 1)):
            c = QColor(sun)
            c.setAlphaF(op)
            pts = QPolygonF([QPointF(x, m + math.sin(x * wave - phase + ph) * a * min(amp * (e + .035), m - 2.5))
                             for x, m, e in zip(xs, mids, env)])
            p.setPen(QPen(c, sw, Qt.SolidLine, Qt.RoundCap, Qt.BevelJoin))
            p.drawPolyline(pts)
        self._fade(p, fade, h)
        self._hair(p, 0, fade, ground)
        return gx, gy

    def _paint_listen(self, p, w, h, t, drop=0.0):
        ground, sun = h - 7.5, T.c("sun")
        drop = max(drop, self._drop)
        gx, gy = self._voice(p, w, h, t, drop, ground, 4, sun)
        if self.total > 0:
            x = self._runway(p, w, ground, self._secs(max(0.0, self.left) if self.mode == "land" else self.total), sun)
            if drop < .97:
                path = QPainterPath(QPointF(gx + 17, gy + 3 + 5 * drop))
                path.quadTo(gx + (x - gx) * .62, gy + (ground - gy) * .35 + 3, x, ground - 5)
                self._dots(p, path, T.c("sun"), 7, .85, 0, .7, .7)
        icons.paint_wing(p, gx + 4, gy, 27, sun, (6 - self._smooth * 10) * (1 - drop) + 30 * min(1, drop * 3) * (1 - max(0, drop - .85) / .15 * .5))

    def _paint_land(self, p, w, h, t):
        self._paint_listen(p, w, h, t)

    def _paint_follow(self, p, w, h, t):
        """Listening again under an answer: a low, quiet version, the wing sinking with the seconds."""
        ground, sun = h - 7.5, T.c("sun")
        f = max(0.0, min(1.0, self.left / self.total)) if self.total > 0 else 1.0
        x = self._runway(p, w, ground, "", sun)
        gx = 40 + (x - 16 - 40) * (1 - f)
        gy = ground - 6 - 8 * math.sin(math.pi * min(1, .15 + (1 - f) * .85)) - self._smooth * 5
        self._curve(p, lambda q: ground - 6 - 8 * math.sin(math.pi * min(1, .15 + max(0, q - 40) / max(1, x - 56) * .85)) + 3
                    + breeze(q, 0 if T.calm else t, 1.2) * min(1, q / 60) * min(1, (gx - q) / 40), 0, max(6, gx - 6), 5, self._pen(sun, 1.8))
        self._fade(p, max(30, gx * .7), h)
        self._hair(p, 0, w, ground)
        path = QPainterPath(QPointF(gx + 17, gy + 2))
        path.quadTo((gx + x) / 2 + 8, gy, x, ground - 5)
        if x - gx > 26:
            self._dots(p, path, T.c("sun"), 8, .85, 0, .6, .6)
        icons.paint_wing(p, gx + 3, gy, 23, sun, 8 + 14 * (1 - f))

    # -- work -------------------------------------------------------------
    def x_at(self, s: float) -> float:
        return LEFT + 40 + (self.width() - LEFT - RIGHT - 40) * max(0.0, min(1.0, s / max(self.span, .1)))

    def _visible_marks(self):
        """(x, kind, index) from newest to oldest, never closer than 9 px; errors always win."""
        out, last = [], 1e9
        for i in range(len(self.marks) - 1, -1, -1):
            s, kind, _ = self.marks[i]
            x = self.x_at(s)
            if last - x < 9:
                if kind == "error" and out and out[-1][1] != "error":
                    out[-1] = (out[-1][0], "error", i)
                continue
            out.append((x, kind, i))
            last = x
        return out

    def _draw_marks(self, p, y_of, limit, air, faded=False):
        warn, bg = T.c("warn"), T.c(self.bg)
        for x, kind, i in self._visible_marks():
            if x > limit:
                continue
            y = y_of(x)
            big = 1.35 if i == self._hover else 1
            if kind == "error":
                p.setPen(self._pen(bg, 5))
                p.drawPolyline(QPolygonF([QPointF(x - 5, y), QPointF(x - 2, y - 4), QPointF(x + 2, y + 4), QPointF(x + 5, y)]))
                p.setPen(self._pen(warn, 1.8 * big))
                p.drawPolyline(QPolygonF([QPointF(x - 5, y), QPointF(x - 2, y - 4), QPointF(x + 2, y + 4), QPointF(x + 5, y)]))
            elif kind == "read":
                p.setPen(QPen(air, 1.5))
                p.setBrush(bg)
                p.drawEllipse(QPointF(x, y), 2.7 * big, 2.7 * big)
            else:
                p.setPen(QPen(bg, 1.5))
                p.setBrush(air)
                p.drawEllipse(QPointF(x, y), 3.6 * big, 3.6 * big)

    def _paint_work(self, p, w, h, t):
        air = T.c("air")
        B = h / 2 + (3 if h >= 28 else 0)
        gx = self.x_at(self.elapsed)
        tt = 0 if T.calm else t

        def y_of(x):
            return B + breeze(x, tt * .8, 2.0) * min(1.0, x / 80) * min(1.0, max(0.0, gx - x) / 30 + .35)

        self._hair(p, gx + 16, w, round(B) + .5)
        if self.duo:
            c = QColor(air)
            c.setAlphaF(.45)
            self._curve(p, lambda x: y_of(x - 12) + 5.5, 0, max(4, gx - 22), 5, self._pen(c, 1.3))
        loop = self.thinking
        if loop:
            # Thinking: it circles once before it goes on.
            R = 7.4 + (0 if T.calm else math.sin(tt * 1.7) * .9)
            x0, x1 = gx - 52, gx - 8
            self._curve(p, y_of, min(0, x0), x0, 4, self._pen(air, 2))
            pts = QPolygonF()
            for i in range(33):
                u = i / 32
                th = 2 * math.pi * u * u * (3 - 2 * u)
                x = x0 + (x1 - x0) * u
                pts.append(QPointF(x + R * math.sin(th), y_of(x) - R * (1 - math.cos(th))))
            p.setPen(self._pen(air, 2))
            p.drawPolyline(pts)
        else:
            self._curve(p, y_of, 0, max(2, gx - 7), 4, self._pen(air, 2))
        self._fade(p, max(46, min(gx * .8, w * .4)), h)
        self._draw_marks(p, y_of, gx - (54 if loop else 12), air)
        icons.paint_wing(p, gx + 3, y_of(gx) - .5, 23, air, 15 + (0 if T.calm else math.sin(tt * 1.7) * 2.5))

    def _paint_flat(self, p, w, h, t):
        """Landed: the task's line at rest, its steps still where they happened."""
        air = T.c("air")
        B = h // 2 + .5
        x1 = w - RIGHT - 10
        if not self.marks:
            self._hair(p, 0, w, B)
            return
        span, self.span = self.span, max(self.elapsed * 1.03, .1)
        c = QColor(air)
        c.setAlphaF(.62)
        p.setPen(self._pen(c, 1.6))
        p.drawLine(QPointF(0, B), QPointF(x1, B))
        self._fade(p, 90, h)
        self._hair(p, x1 + 14, w, B)
        self._draw_marks(p, lambda x: B, x1 - 12, mix(T.c(self.bg), air, .8))
        icons.paint_wing(p, x1 + 2, B - 1, 19, mix(T.c(self.bg), air, .85), 16)
        self._shown_span = self.span
        self.span = span

    def _paint_bend(self, p, w, h, t):
        """The line turns down and becomes the list of steps below."""
        air = T.c("air")
        y, x, r = 6, 32, 15
        g = QLinearGradient(x, 0, w, 0)
        g.setColorAt(0, air)
        c = QColor(air)
        c.setAlphaF(.0)
        g.setColorAt(1, c)
        path = QPainterPath(QPointF(w, y))
        path.lineTo(x + r, y)
        path.quadTo(x, y, x, y + r)
        path.lineTo(x, h)
        self._hair(p, x + r, w, y + .5)
        p.setPen(QPen(g, 2, Qt.SolidLine, Qt.FlatCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)

    def _paint_fork(self, p, w, h, t):
        """A question: the path splits towards the two buttons."""
        sun = T.c("sun")
        x1, y1, y2 = self.ends
        B = (y1 + y2) / 2 - 8
        x0 = min(w * .40, x1 - 70)
        for y, a, hot in ((y1, .85, self.hot == 0), (y2, .34, self.hot == 1)):
            c = QColor(sun)
            c.setAlphaF(1.0 if hot else (a if self.hot < 0 else .3))
            path = QPainterPath(QPointF(x0, B))
            path.cubicTo(x0 + 44, B, x1 - 46, y, x1, y)
            p.setPen(self._pen(c, 2.4 if hot else 2))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
        self._curve(p, lambda x: B + breeze(x, 1.2, 2) * min(1, x / 70) * min(1, (x0 - x) / 60), 0, x0 - 8, 4, self._pen(sun, 2))
        self._fade(p, x0 * .8, h)
        icons.paint_wing(p, x0 + 2, B - 1, 26, sun, 14)

    def _paint_broken(self, p, w, h, t):
        """Something is off: the line dips and stops."""
        c = T.c(self.tone or "warn")
        B, gx = h / 2 - 1, w * .5
        self._curve(p, lambda x: B - 2 + breeze(x, .6, 1.8) * min(1, x / 70) * (1 - max(0, (x - gx + 90) / 90))
                    + max(0, (x - gx + 90) / 90) ** 2 * 7, 0, gx, 4, self._pen(c, 2))
        self._fade(p, gx * .7, h)
        p.setPen(QPen(c, 1.8))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(gx + 11, B + 6), 3.2, 3.2)
        self._hair(p, gx + 28, w, round(B) + .5)

    # ------------------------------------------------------------ marks under the pointer
    def _mark_at(self, x: float) -> int:
        if self.mode not in ("work", "flat") or not self.marks:
            return -1
        span = self.span
        if self.mode == "flat":
            self.span = getattr(self, "_shown_span", span)
        best = min(self._visible_marks(), key=lambda m: abs(m[0] - x), default=None)
        self.span = span
        return best[2] if best and abs(best[0] - x) <= 8 else -1

    def mouseMoveEvent(self, e):
        i = self._mark_at(e.position().x())
        if i != self._hover:
            self._hover = i
            self.setCursor(Qt.PointingHandCursor if i >= 0 else Qt.ArrowCursor)
            if i >= 0:
                s, _, text = self.marks[i]
                QToolTip.showText(e.globalPosition().toPoint(), f"{clock(s)}  {text[:160]}", self)
            else:
                QToolTip.hideText()
            self.update()
        e.ignore()

    def leaveEvent(self, e):
        if self._hover >= 0:
            self._hover = -1
            self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and (i := self._mark_at(e.position().x())) >= 0:
            self.picked.emit(i)
            return
        e.ignore()                       # the bar moves the window


def clock(s: float) -> str:
    """0:07, 12:40, 1:02:09"""
    s = max(0, int(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def spent(s: float) -> str:
    """How long something took, in words: 0,4 s · 14 s · 1 мин 12 s"""
    if s < 9.5:
        return f"{s:.1f}".replace(".", ",").removesuffix(",0") + " s"
    s = round(s)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} мин" + (f" {s % 60} s" if s % 60 else "")
    return f"{s // 3600} ч {s % 3600 // 60} мин"
