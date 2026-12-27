"""The history window: a day as one line in the sky, with a rise for every request, the requests
under it, and beside them what was asked, what came of it and how.

The file is read once per reload (in a thread when it is big) into plain `Item`s, which carry
everything the list, the line and the search need, so a key press only looks through strings.
"""
from __future__ import annotations

import html
import math
import os
import re
import time
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import shiboken6
from PySide6.QtCore import (QAbstractListModel, QEasingCurve, QEvent, QModelIndex, QPoint, QPointF, QRect, QRectF, QSize,
                            Qt, QTimer, QUrl, QVariantAnimation, Signal)
from PySide6.QtGui import (QDesktopServices, QFontMetricsF, QGuiApplication, QKeySequence, QLinearGradient, QPainter,
                           QPainterPath, QPen, QShortcut, QTextCharFormat, QTextCursor)
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QListView, QSizePolicy, QSplitter,
                               QSplitterHandle, QStackedWidget, QStyledItemDelegate, QTextEdit, QToolTip, QVBoxLayout,
                               QWidget)

from .. import history, plat, runs
from . import icons, messages
from .richtext import CUT, STEP_WORD, Answer, Doc, Steps, as_text, plain
from .theme import T
from .view import clock, many, step_words
from .view import spent as spent_
from .widgets import (KEYBOARD, Button, Copy, Field, IconButton, Keys, Line, Menu, Para, Scroll, Segmented, Strip,
                      ThinBar, Window, follow_theme, ms)

NBSP, NEW_LINE = "\u00a0", "\u2028"      # keeps two words together; a new line in the same paragraph
ROBOT = "🤖 "                # how a task from another agent is stored
TAGS = re.compile(r"\s*\[(?:DONE|NEED_INPUT|NEED)\]\s*")
UNDO = 6000                  # ms the „Върни“ strip stays
BIG = 1_500_000              # bytes: a bigger file is read in a thread
MANY_STEPS = 60              # more than this: the last ones, and a button for the rest
WIDE = 680                   # px: longer lines of text are hard to read
Day = namedtuple("Day", "name note day")


# ---------------------------------------------------------------- entries
def number(v) -> float:
    """A time or a duration from the file, 0 if it is not one."""
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        return 0.0
    return f if math.isfinite(f) and 0 < f < 4e9 else 0.0


def clean(text: str) -> str:
    """An answer without the marks the model leaves for Airglide."""
    return TAGS.sub(" ", text).strip() if "[" in text else text.strip()


class Item:
    """One entry of the history as the window needs it. `e` is the entry as it is in the file."""
    __slots__ = ("e", "key", "ask", "one", "reply", "t", "asked", "secs", "day", "steps", "did", "agent", "level",
                 "status", "problem", "quick", "_blob", "_snip")

    def __init__(self, e: dict):
        self.e = e
        ask, reply = str(e.get("ask") or ""), str(e.get("reply") or "")
        self.key = (e.get("t"), e.get("ask"))
        self.level = str(e.get("level") or "")
        self.agent = bool(e.get("run")) or self.level == "run" or ask.startswith(ROBOT)
        self.ask = ask.removeprefix(ROBOT).strip()
        self.one = " ".join(self.ask[:600].split()) or "Без думи"
        self.reply = clean(reply.removeprefix(ROBOT))
        self.t, self.secs = number(e.get("t")), number(e.get("secs"))
        self.asked = max(1.0, self.t - self.secs) if self.t else 0.0     # the entry is written when it ends
        lt = time.localtime(self.asked)
        self.day = date(lt.tm_year, lt.tm_mon, lt.tm_mday).toordinal() if self.t else 0
        steps, did = e.get("steps"), e.get("did")
        self.steps = [s for s in steps if isinstance(s, dict)] if isinstance(steps, list) else []
        self.did = [str(d) for d in did if d] if isinstance(did, list) else []
        self.problem = messages.problem(self.reply[:800])
        self.status = str(e.get("status") or "") or messages.status_of(self.reply[:800])
        self.quick = not (self.steps or self.level or self.agent) and self.status == "done" and 0 < self.secs < 5
        self._blob = ""
        self._snip = ((), "")

    @property
    def blob(self) -> str:
        """Everything that is searched, in lower case. Made once, when it is first needed."""
        if not self._blob:
            texts = [str(s.get("text") or "") for s in self.steps]
            self._blob = "\n".join([self.ask, self.reply, *texts, *self.did]).lower()
        return self._blob

    @property
    def hour(self) -> float:
        lt = time.localtime(self.asked)
        return lt.tm_hour + lt.tm_min / 60 + lt.tm_sec / 3600

    def snip(self, ws: tuple) -> str:
        """The words around what was searched for, from wherever most of it is."""
        if self._snip[0] != ws:
            best, text = 0, ""
            for src in (self.ask, self.reply, *(str(s.get("text") or "") for s in self.steps), *self.did):
                low = src.lower()
                n = sum(w in low for w in ws)
                if n > best:
                    best, text = n, src
                    if n == len(ws):
                        break
            self._snip = (ws, around(plain(text) if text is self.reply else " ".join(text.split()), ws))
        return self._snip[1]


def around(text: str, ws: tuple, before: int = 12, room: int = 160) -> str:
    low = text.lower()
    at = min((i for i in (low.find(w) for w in ws) if i >= 0), default=0)
    start = max(0, at - before)
    if start:
        start = text.find(" ", start, at) + 1 or start
    return ("…" if start else "") + text[start:start + room]


def words(query: str) -> tuple:
    """What to look for: every word has to be there, in any order."""
    return tuple(dict.fromkeys(query.lower().split()))


FILTERS = (("Всички", "all"), ("Мои", "mine"), ("От агенти", "agents"), ("Недовършени", "open"))


def fits(item: Item, ws: tuple, which: str = "all") -> bool:
    ok = {"mine": not item.agent, "agents": item.agent, "open": item.status != "done"}.get(which, True)
    return ok and all(w in item.blob for w in ws)


def marks(text: str, ws: tuple) -> list[tuple[int, int]]:
    """Where the words are in a text: (start, length), in order, without overlaps."""
    low = text.lower()
    if len(low) != len(text):        # a letter that changes length: the places would be wrong
        return []
    hits = sorted((m.start(), m.end()) for w in ws for m in re.finditer(re.escape(w), low))
    out: list[list[int]] = []
    for a, b in hits:
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b - a) for a, b in out]


def read(ready: bool = False) -> list[Item]:
    """The whole history, newest first; entries without a time are last. ready: prepare the
    search too (in a thread, where nobody waits for it)."""
    items = sorted((Item(e) for e in history.entries()), key=lambda i: i.asked, reverse=True)
    if ready:
        for i in items:
            i.blob
    return items


# ---------------------------------------------------------------- words
def total(secs: float) -> str:
    """How long a day's work took: 48 s, 11 мин, 1 ч 26 мин."""
    s = max(1, round(secs))
    if s < 60:
        return f"{s} s"
    m = max(1, round(s / 60))
    return f"{m} мин" if m < 60 else f"{m // 60} ч" + (f" {m % 60} мин" if m % 60 else "")


def spent(secs: float) -> str:
    return spent_(secs).replace(",0 s", " s")


def day_note(items: list[Item]) -> str:
    secs = sum(i.secs for i in items)
    return many(len(items), "заявка", "заявки") + (f" · {total(secs)}" if secs else "")


def day_full(t: float, now: float | None = None) -> str:
    """"Днес, 27 декември", "Четвъртък, 24 декември"."""
    if not t:
        return "Без дата"
    name, lt = messages.day_name(t, now), time.localtime(t)
    return name if "," in name else f"{name}, {lt.tm_mday} {messages.MONTH_NAMES[lt.tm_mon - 1]}"


def at(t: float) -> str:
    lt = time.localtime(t)
    return f"{lt.tm_hour}:{lt.tm_min:02d}"


def who(item: Item) -> str:
    """Who handed a task over: "T3 Code → Airglide" is a thread there, "airglide run" a command."""
    app = str(item.e.get("app") or "").split(" → ")[0].strip()
    return "терминала" if app == "airglide run" else app or "друг агент"


def app_of(item: Item) -> str:
    return "" if item.agent else icons.app_name({"app": str(item.e.get("app") or "")})


def note(item: Item) -> tuple[str, str, str]:
    """The quiet second line of a row: icon, its colour, and what follows the time."""
    if item.status == "need":
        return "bubble", "sunText", "чака отговора ти"
    if item.status == "stopped":
        return "stop", "t3", "спряно"
    if item.status != "done":
        return "warn", item.problem.tone if item.problem else "warn", item.problem.title if item.problem else "не стана"
    if item.agent:
        return "hand", "t2", f"задача от {who(item)}"
    if item.quick:
        return "bolt", "t2", "веднага"
    return "", "t3", app_of(item)


def meta(item: Item, now: float | None = None) -> list[str]:
    """The line under a request: when, how long, how."""
    out = [f"{day_full(item.asked, now)} в {at(item.asked)}"] if item.t else []
    if item.secs:
        out.append(spent(item.secs))
    n = sum(s.get("k") == "tool" for s in item.steps) or (0 if item.steps else len(item.did))
    if n:
        out.append(many(n, "стъпка", "стъпки"))
    out.append(f"задача от {who(item)}" if item.agent else app_of(item))
    if item.quick:
        out.append("без Claude")
    elif item.status != "failed":
        out.append({"deep": "мислих задълбочено", "quick": "отговорих бързо"}.get(item.level, ""))
    return [x.replace(" ", NBSP) if len(x) < 24 else x for x in out if x]


def exact(t: float) -> str:
    """"неделя, 27 декември 2026, 14:21:07", for the tooltip and the copy."""
    if not t:
        return "Без дата"
    lt = time.localtime(t)
    return (f"{messages.DAYS[lt.tm_wday]}, {lt.tm_mday} {messages.MONTH_NAMES[lt.tm_mon - 1]} {lt.tm_year}, "
            f"{lt.tm_hour}:{lt.tm_min:02d}:{lt.tm_sec:02d}")


def did_words(d: str) -> str:
    """"open_app(Zen)", as old entries have it -> "Отварям „Zen“"."""
    m = re.fullmatch(r"(\w+)(?:\((.*)\))?", d.strip(), re.S)
    if not m:
        return d
    word = history.TOOL_WORDS.get(m.group(1), m.group(1))
    return f"{word} „{m.group(2)}“" if m.group(2) else word


def trail(item: Item) -> tuple[list[dict], float]:
    """The steps ready to be drawn, and when the clock beside them starts (0: they have no times)."""
    if not item.steps:
        return [{"k": "tool", "text": did_words(d)} for d in item.did], 0.0
    out = []
    for s in item.steps:
        kind, text = s.get("k"), str(s.get("text") or "")
        if kind not in STEP_WORD:
            kind = "tool"
        out.append({"k": kind, "text": text, "t": number(s.get("t"))})
    times = [s["t"] for s in out if s["t"]]
    return out, min([item.asked, *times]) if times else 0.0


def problem_text(item: Item, now: float | None = None) -> str:
    """What a problem means today: a limit that has been renewed since is no longer in the way."""
    now, p = time.time() if now is None else now, item.problem
    if p.kind != "limit":
        return p.text
    until = messages.reset_time(p.raw, item.t or now)
    if not until:
        return p.text
    return "Вече се е подновил, можеш да попиташ пак." if until <= now else \
        f"Подновява се {messages.when_words(until, now)}. {messages.INSTANT}"


def as_copy(item: Item) -> str:
    """Everything about one request as plain text."""
    steps, t0 = trail(item)
    head = " · ".join(x for x in [exact(item.asked), *meta(item)[1 if item.t else 0:]] if x).replace(NBSP, " ")
    parts = [head, "Заявка:\n" + item.ask]
    if steps:
        parts.append("Стъпки:\n" + as_text(steps, t0))
    if item.reply:
        parts.append("Отговор:\n" + item.reply)
    return "\n\n".join(parts) + "\n"


# ---------------------------------------------------------------- the day as a line
def rise(secs: float) -> tuple[float, float]:
    """How high and how wide a request lifts the line: the longer it took, the more."""
    return min(46.0, 5 + 7.4 * math.log2(1 + secs / 12)), min(26.0, 4.5 + secs / 42)


def sky(rises: list[tuple[float, float, float]], width: float, step: float = 1.5) -> list[float]:
    """The height of the line every `step` px. rises: (x, height, half width)."""
    ys = [0.0] * (int(width / step) + 2)
    for x, a, s in rises:
        for i in range(max(0, int((x - 3 * s) / step)), min(len(ys), int((x + 3 * s) / step) + 2)):
            y = a * math.exp(-((i * step - x) / s) ** 2)
            ys[i] = min(54.0, max(ys[i], y) + .5 * min(ys[i], y))
    return ys


def day_hours(hours: list[float]) -> tuple[float, float]:
    """What part of the day to show: 7:30 to 23:30, more if they were up earlier or later."""
    return max(0.0, min([7.5, *(h - .5 for h in hours)])), min(24.0, max([23.5, *(h + .5 for h in hours)]))


class DayLine(QWidget):
    """One day: every request lifts the line for as long as it took, and the wing is now. Click a
    rise to open the request; with the arrow keys the selection flies along the day."""
    picked = Signal(object)
    turned = Signal(int)                 # 1: a later day, -1: an earlier one
    EDGE = 28
    HINT = "Всяко издигане е заявка: колкото по-дълго съм работил, толкова по-високо"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.TabFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.day, self.items, self.lit, self.current = 0, [], None, None
        self.ring, self._hot = False, None
        self._made = None                # what the curve below was made for
        self.xs: dict = {}               # item -> x of its rise
        self.ys: list[float] = []
        self.grow = QVariantAnimation(self, startValue=0.0, endValue=1.0)
        self.grow.setEasingCurve(QEasingCurve.OutCubic)
        self.grow.valueChanged.connect(lambda _: self.update())
        self.title = Line("", "strong", parent=self)
        alt = "⌥" if plat.MAC else "Alt+"
        self.back = IconButton("left", f"По-ранен ден ({alt}←)", click=lambda: self.turned.emit(-1), parent=self)
        self.next = IconButton("right", f"По-късен ден ({alt}→)", click=lambda: self.turned.emit(1), parent=self)
        self.setToolTip(self.HINT)
        follow_theme(self, self._dress)
        self._dress()

    def _dress(self):
        self.base = max(32, T.px(28)) + 54
        self.setFixedHeight(self.base + 10 + T.px(16) + 4)
        self._place()
        self.update()

    def _place(self):
        x = self.width() - 14 - 32
        self.next.move(x, 0)
        self.back.move(x - 32, 0)
        w = min(self.title.wanted(), self.width() - 120)
        self.title.setGeometry(x - 32 - 6 - w, (32 - self.title.sizeHint().height()) // 2, w, self.title.sizeHint().height())

    def resizeEvent(self, e):
        self._place()
        super().resizeEvent(e)

    def set(self, day: int, items: list[Item], lit: set | None, current: Item | None, earlier: bool, later: bool):
        """items: all of this day. lit: the ones the search and the filter leave (None: all)."""
        turned = day != self.day
        self.day, self.items, self.lit, self.current = day, sorted(items, key=lambda i: i.asked), lit, current
        self._made = self._hot = None
        self.title.set(day_full(items[0].asked) if items else "")
        self.back.setEnabled(earlier)
        self.next.setEnabled(later)
        self.setAccessibleName(f"{self.title.text()}, {day_note(items)}" if items else "")
        self._place()
        if turned and self.isVisible():
            self.grow.stop()
            self.grow.setDuration(ms(260))
            self.grow.start()
        self.update()

    def select(self, item: Item | None):
        self.current = item
        self.update()

    @property
    def today(self) -> bool:
        return self.day == date.today().toordinal()

    def x_at(self, hour: float) -> float:
        return self.EDGE + (hour - self.lo) / (self.hi - self.lo) * (self.width() - 2 * self.EDGE)

    def _curve(self):
        key = (self.width(), self.day, id(self.items))
        if key == self._made:
            return
        self._made = key
        self.lo, self.hi = day_hours([i.hour for i in self.items])
        self.xs = {i: self.x_at(min(self.hi, i.hour + i.secs / 7200)) for i in self.items}      # the middle of the work
        self.ys = sky([(self.xs[i], *rise(i.secs)) for i in self.items], self.width())
        self.lit_ys = None if self.lit is None else \
            sky([(self.xs[i], *rise(i.secs)) for i in self.items if i in self.lit], self.width())

    def height_at(self, x: float) -> float:
        i = max(0, min(len(self.ys) - 2, int(x / 1.5)))
        return (self.ys[i] + (self.ys[i + 1] - self.ys[i]) * (x / 1.5 - i)) * self._grown()

    def _grown(self) -> float:
        return float(self.grow.currentValue()) if self.grow.state() == QVariantAnimation.Running else 1.0

    # ------------------------------------------------ drawing
    def _path(self, a: int, b: int, end: float) -> QPainterPath:
        k, path = self._grown(), QPainterPath(QPointF(a * 1.5, self.base - self.ys[a] * self._grown()))
        for i in range(a + 1, b):
            if i * 1.5 >= end:
                break
            path.lineTo(i * 1.5, self.base - self.ys[i] * k)
        path.lineTo(min(end, (b - 1) * 1.5), self.base - self.height_at(min(end, (b - 1) * 1.5)))
        return path

    def _pen(self, end: float, k: float = 1.0) -> QPen:
        g = QLinearGradient(0, 0, max(end, 1), 0)
        for where, a in ((0, .1), (.05, .45), (.3, .85), (1, 1)):
            g.setColorAt(where, T.c("air", a * k))
        return QPen(g, 2, Qt.SolidLine, Qt.FlatCap, Qt.RoundJoin)

    def _fill(self, p: QPainter, path: QPainterPath, k: float = 1.0):
        area = QPainterPath(path)
        area.lineTo(path.currentPosition().x(), self.base)
        area.lineTo(path.elementAt(0).x, self.base)
        g = QLinearGradient(0, self.base - 50, 0, self.base)
        g.setColorAt(0, T.c("air", .3 * k))
        g.setColorAt(1, T.c("air", 0))
        p.fillPath(area, g)

    def paintEvent(self, _):
        self._curve()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, now = self.width(), time.localtime()
        end = min(w, max(6.0, self.x_at(now.tm_hour + now.tm_min / 60))) if self.today else w
        self._hours(p)
        p.setPen(QPen(T.c("hair"), 1))
        p.drawLine(QPointF(end + 18, self.base + .5), QPointF(w, self.base + .5)) if end < w - 18 else None
        whole = self._path(0, len(self.ys), end)
        if self.lit_ys is None:
            self._fill(p, whole)
            p.setPen(self._pen(end))
            p.setBrush(Qt.NoBrush)
            p.drawPath(whole)
        else:
            p.setPen(self._pen(end, .34))
            p.setBrush(Qt.NoBrush)
            p.drawPath(whole)
            for a, b in runs_of(self.lit_ys):
                if a * 1.5 < end:
                    part = self._path(a, b, end)
                    self._fill(p, part)
                    p.setPen(QPen(T.c("air"), 2, Qt.SolidLine, Qt.FlatCap, Qt.RoundJoin))
                    p.setBrush(Qt.NoBrush)
                    p.drawPath(part)
        if self.today:
            icons.paint_wing(p, end + 3, self.base - self.height_at(end) - .5, 23, T.c("air"), 13)
        for i in self.items:
            self._mark(p, i)
        if self.ring:
            p.setPen(QPen(T.c("air"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(9, 1, -9, -1), 10, 10)

    def _mark(self, p: QPainter, i: Item):
        x = self.xs[i]
        q = QPointF(x, self.base - self.height_at(x))
        off = "" if i.status == "done" else note(i)[1]
        tone = {"sunText": "sun", "t3": "t2"}.get(off, off)
        faded = self.lit is not None and i not in self.lit
        p.setBrush(T.c("win"))
        if i is self.current:
            p.setPen(QPen(T.c("t1"), 2))
            p.drawEllipse(q, 5.5, 5.5)
            if tone:
                p.setPen(Qt.NoPen)
                p.setBrush(T.c(tone))
                p.drawEllipse(q, 2.2, 2.2)
        elif tone:
            p.setPen(QPen(T.c(tone, .4 if faded else 1), 2))
            p.drawEllipse(q, 4, 4)
        if i is self._hot and i is not self.current:
            p.setPen(QPen(T.c("win"), 2))
            p.setBrush(T.c(tone or "air"))
            p.drawEllipse(q, 5, 5)

    def _hours(self, p: QPainter):
        p.setFont(T.font("time"))
        p.setPen(T.c("t3"))
        fm = p.fontMetrics()
        hour = (self.width() - 2 * self.EDGE) / (self.hi - self.lo)
        every = next((n for n in (1, 2, 3, 4, 6) if n * hour > fm.horizontalAdvance("22:00") + 34), 6)
        every = max(every, 2)
        for h in range(math.ceil(self.lo / every) * every, 25, every):
            x = self.x_at(h)
            text = f"{h % 24}:00"
            tw = fm.horizontalAdvance(text)
            if h <= self.hi and tw / 2 + 6 < x < self.width() - tw / 2 - 6:
                p.drawText(QPointF(x - tw / 2, self.base + 9 + fm.ascent()), text)

    # ------------------------------------------------ pointer and keys
    def _near(self, pos) -> Item | None:
        self._curve()
        if not self.items or pos.y() > self.base + 10:
            return None
        x = pos.x()
        best = min(self.items, key=lambda i: abs(self.xs[i] - x))
        return best if abs(self.xs[best] - x) <= max(9.0, rise(best.secs)[1] * 1.3) else None

    def mouseMoveEvent(self, e):
        i = self._near(e.position())
        if i is not self._hot:
            self._hot = i
            self.setCursor(Qt.PointingHandCursor if i else Qt.ArrowCursor)
            if i:
                q = self.mapToGlobal(QPoint(int(self.xs[i]) - 8, self.base - 4))
                self.setToolTip("")
                QToolTip.showText(q, tip(i, note(i)[2] if i.status != "done" else ""), self)
            else:
                QToolTip.hideText()
                self.setToolTip(self.HINT)
            self.update()

    def leaveEvent(self, e):
        self._hot = None
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and (i := self._near(e.position())):
            self.picked.emit(i)

    def keyPressEvent(self, e):
        d = {Qt.Key_Left: -1, Qt.Key_Right: 1}.get(e.key())
        if d and not e.modifiers() & ~Qt.KeypadModifier and self.items:
            at_ = self.items.index(self.current) if self.current in self.items else (len(self.items) if d < 0 else -1)
            if 0 <= at_ + d < len(self.items):
                self.ring = True
                self.picked.emit(self.items[at_ + d])
            return
        super().keyPressEvent(e)

    def focusInEvent(self, e):
        self.ring = e.reason() in KEYBOARD
        self.update()
        super().focusInEvent(e)

    def focusOutEvent(self, e):
        self.ring = False
        self.update()
        super().focusOutEvent(e)


def runs_of(ys: list[float], least: float = .6) -> list[tuple[int, int]]:
    """The stretches where the line is up: (from, to) as places in ys."""
    out, a = [], None
    for i, y in enumerate([*ys, 0.0]):
        if y > least and a is None:
            a = i
        elif y <= least and a is not None:
            out.append((max(0, a - 1), min(len(ys), i + 1)))
            a = None
    return out


def tip(i: Item, more: str = "") -> str:
    """A tooltip that wraps; the request can hold anything, so it is escaped."""
    head = " · ".join(x for x in (at(i.asked) if i.t else "", spent(i.secs) if i.secs else "", more) if x)
    text = i.ask[:500] + ("…" if len(i.ask) > 500 else "")
    return f"<qt><b>{html.escape(head)}</b><br>{html.escape(text)}</qt>".replace("\n", "<br>")


# ---------------------------------------------------------------- the list
class Rows(QAbstractListModel):
    """Day headings and requests, newest first."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list = []
        self.place: dict = {}            # item -> row

    def set(self, rows: list):
        self.beginResetModel()
        self.rows = rows
        self.place = {r: n for n, r in enumerate(rows) if isinstance(r, Item)}
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def flags(self, index):
        r = self.rows[index.row()] if index.isValid() else None
        return Qt.ItemIsEnabled | Qt.ItemIsSelectable if isinstance(r, Item) else Qt.NoItemFlags

    def data(self, index, role=Qt.DisplayRole):
        r = self.rows[index.row()]
        if role in (Qt.DisplayRole, Qt.AccessibleTextRole):
            if isinstance(r, Day):
                return f"{r.name}, {r.note}"
            return ", ".join(x for x in (r.one[:200], at(r.asked) if r.t else "", note(r)[2],
                                         spent(r.secs) if r.secs else "") if x)
        if role == Qt.ToolTipRole and isinstance(r, Item):
            return tip(r)
        return None


def by_day(items: list[Item], now: float | None = None) -> list:
    """The rows of the list: a heading before each day."""
    out, days = [], {}
    for i in items:
        days.setdefault(i.day, []).append(i)
    for day, its in days.items():
        out.append(Day(messages.day_name(its[0].asked, now) if day else "Без дата", day_note(its), day))
        out.extend(its)
    return out


class RowPainter(QStyledItemDelegate):
    LEFT, RIGHT = 20, 18

    def sizeHint(self, option, index):
        row = index.model().rows[index.row()]
        if isinstance(row, Day):
            return QSize(100, T.line("metaStrong") + (28 if index.row() else 16))
        return QSize(100, T.line("ui") + T.line("meta") + 18)

    def paint(self, p, option, index):
        row = index.model().rows[index.row()]
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(option.rect)
        if isinstance(row, Day):
            self._day(p, r, row)
        else:
            self._item(p, r, row, option.widget)
        p.restore()

    def _day(self, p, r, day: Day):
        h = T.line("metaStrong")
        box = QRectF(r.left() + self.LEFT, r.bottom() - h - 7, r.width() - self.LEFT - self.RIGHT, h)
        p.setFont(T.font("meta", tnum=True))
        p.setPen(T.c("t3"))
        p.drawText(box, Qt.AlignVCenter | Qt.AlignRight, day.note)
        room = box.width() - p.fontMetrics().horizontalAdvance(day.note) - 12
        p.setFont(T.font("metaStrong"))
        p.setPen(T.c("t2"))
        p.drawText(box, Qt.AlignVCenter | Qt.AlignLeft, p.fontMetrics().elidedText(day.name, Qt.ElideRight, int(room)))

    def _item(self, p, r, i: Item, view):
        on, hot = i is view.current, i is view.hot
        if on or hot:
            p.setPen(Qt.NoPen)
            p.setBrush(T.c("raised", 1 if on else .55))
            p.drawRoundedRect(r.adjusted(8, 0, -6, 0), 12, 12)
        if on and view.ring:
            p.setPen(QPen(T.c("air"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(9, 1, -7, -1), 11, 11)
        x, right, y = r.left() + self.LEFT, r.right() - self.RIGHT, r.top() + 9
        h1, h2 = T.line("ui"), T.line("meta")
        if i.secs and not i.quick:
            p.setFont(T.font("meta", tnum=True))
            p.setPen(T.c("t2" if on else "t3"))
            took = clock(max(1, round(i.secs)))
            p.drawText(QRectF(x, y, right - x, h1), Qt.AlignVCenter | Qt.AlignRight, took)
            right -= p.fontMetrics().horizontalAdvance(took) + 12
        f = T.font("ui", 600 if on else None)
        text = QFontMetricsF(f).elidedText(i.one, Qt.ElideRight, right - x)
        hits = marks(text, view.words)
        self._marked(p, x, y, h1, text, f, T.c("t1"), hits)
        # The second line; when what they look for is not in the first, the words around it.
        icon, tone, more = note(i)
        y += h1
        right = r.right() - self.RIGHT
        if icon:
            icons.paint(p, icon, tone, x + 7, y + h2 / 2, 14)
            x += 20
        f = T.font("meta", tnum=True)
        fm = QFontMetricsF(f)
        lead = at(i.asked) if i.t else ""
        found = i.snip(view.words) if view.words and not hits else ""
        ink = T.c("t2" if on else "t3")
        if found:
            lead += "  " if lead else ""
            self._marked(p, x, y, h2, lead, f, ink, [])
            x += fm.horizontalAdvance(lead)
            more = fm.elidedText(found, Qt.ElideRight, right - x)
            self._marked(p, x, y, h2, more, f, T.c("t2"), marks(more, view.words))
            return
        lead += " · " if lead and more else ""
        self._marked(p, x, y, h2, lead, f, ink, [])
        x += fm.horizontalAdvance(lead)
        if tone in ("warn", "bad", "sunText"):
            ink = T.c(tone)
        self._marked(p, x, y, h2, fm.elidedText(more, Qt.ElideRight, right - x), f, ink, [])

    @staticmethod
    def _marked(p, x, y, h, text, font, ink, hits):
        """A line of text with what was searched for on a wash."""
        fm = QFontMetricsF(font)
        p.setPen(Qt.NoPen)
        p.setBrush(T.c("air", .32))
        for a, n in hits:
            left, w = fm.horizontalAdvance(text[:a]), fm.horizontalAdvance(text[a:a + n])
            p.drawRoundedRect(QRectF(x + left - 1.5, y + (h - fm.height()) / 2, w + 3, fm.height()), 4, 4)
        p.setFont(font)
        p.setPen(ink)
        p.drawText(QRectF(x, y, fm.horizontalAdvance(text) + 8, h), Qt.AlignVCenter | Qt.AlignLeft, text)


class EntryList(QListView):
    """The requests. Only the rows in sight are painted, so hundreds cost nothing."""
    picked = Signal(object)
    asked = Signal(object)               # Enter
    dropped = Signal(object)             # Delete
    typed = Signal(str)                  # letters go to the search
    paged = Signal(int)                  # Space: read on in what is beside the list
    menu = Signal(object, QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.current: Item | None = None
        self.hot: Item | None = None
        self.words: tuple = ()
        self.ring = False
        self._quiet = False
        self.model_ = Rows(self)
        self.setModel(self.model_)
        self.setItemDelegate(RowPainter(self))
        self.setFrameShape(QFrame.NoFrame)
        self.viewport().setAutoFillBackground(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setAccessibleName("Заявки")
        self.setVerticalScrollBar(ThinBar())
        self.verticalScrollBar().setSingleStep(20)
        follow_theme(self, self._dress)

    def _dress(self):
        self.scheduleDelayedItemsLayout()
        self.viewport().update()

    # ------------------------------------------------ what is in it
    def set(self, rows: list, current: Item | None, ws: tuple, keep: bool):
        """keep: what is in sight stays where it is (a new request came in on top)."""
        bar = self.verticalScrollBar()
        anchor = None
        if keep and bar.value() > 0:
            top = self.indexAt(QPoint(10, 2))
            old = self.model_.rows
            if top.isValid():
                n = next((n for n in range(top.row(), len(old)) if isinstance(old[n], Item)), None)
                if n is not None:
                    anchor = old[n].key, self.visualRect(self.model_.index(n)).top()
        self._quiet = True
        self.words, self.hot, self.current = ws, None, current
        self.model_.set(rows)
        self.executeDelayedItemsLayout()
        if current in self.model_.place:
            self.setCurrentIndex(self.model_.index(self.model_.place[current]))
        self._quiet = False
        if not keep:
            self.reveal(current)
        elif anchor is None:
            bar.setValue(0)
        else:
            row = next((n for i, n in self.model_.place.items() if i.key == anchor[0]), None)
            if row is not None:
                bar.setValue(bar.value() + self.visualRect(self.model_.index(row)).top() - anchor[1])
        self.viewport().update()

    def select(self, item: Item | None):
        self.current = item
        row = self.model_.place.get(item)
        self._quiet = True
        self.setCurrentIndex(self.model_.index(row) if row is not None else QModelIndex())
        self._quiet = False
        self.reveal(item)
        self.viewport().update()

    def reveal(self, item: Item | None, top: bool = False):
        """Scroll until it is in sight, with the heading of its day if it is the first there."""
        row = self.model_.place.get(item)
        if row is None:
            return
        if top:
            self.scrollTo(self.model_.index(max(0, row - 1)), QAbstractItemView.PositionAtTop)
            return
        if isinstance(self.model_.rows[row - 1], Day):
            self.scrollTo(self.model_.index(row - 1))
        self.scrollTo(self.model_.index(row))

    def currentChanged(self, cur, prev):
        super().currentChanged(cur, prev)
        if not self._quiet and cur.isValid() and isinstance(self.model_.rows[cur.row()], Item):
            self.picked.emit(self.model_.rows[cur.row()])

    def step(self, by: int):
        """Move the selection by so many requests."""
        its = list(self.model_.place)
        if its:
            now = its.index(self.current) if self.current in self.model_.place else -1
            self.picked.emit(its[max(0, min(len(its) - 1, now + by))])

    def move_by_key(self, key) -> bool:
        page = max(1, self.viewport().height() // (T.line("ui") + T.line("meta") + 18) - 1)
        by = {Qt.Key_Up: -1, Qt.Key_Down: 1, Qt.Key_PageUp: -page, Qt.Key_PageDown: page,
              Qt.Key_Home: -10 ** 6, Qt.Key_End: 10 ** 6}.get(key)
        if by:
            self.step(by)
        return bool(by)

    # ------------------------------------------------ events
    def resizeEvent(self, e):
        """What is selected stays in sight when the window gets smaller."""
        row = self.model_.place.get(self.current)
        seen = row is not None and self.visualRect(self.model_.index(row)).bottom() <= e.oldSize().height()
        super().resizeEvent(e)
        if seen and self.visualRect(self.model_.index(row)).bottom() > self.viewport().height():
            self.scrollTo(self.model_.index(row))

    def keyPressEvent(self, e):
        plain_key = not e.modifiers() & ~(Qt.KeypadModifier | Qt.ShiftModifier)
        if plain_key and self.move_by_key(e.key()):
            self.ring = True
        elif plain_key and e.key() in (Qt.Key_Return, Qt.Key_Enter):
            if self.current and not e.isAutoRepeat():
                self.asked.emit(self.current)
        elif plain_key and e.key() == Qt.Key_Delete or plat.MAC and e.key() == Qt.Key_Backspace \
                and e.modifiers() == Qt.ControlModifier:        # ⌘⌫: Qt calls ⌘ Control there
            if self.current and not e.isAutoRepeat():
                self.dropped.emit(self.current)
        elif plain_key and e.key() == Qt.Key_Space:
            self.paged.emit(-1 if e.modifiers() & Qt.ShiftModifier else 1)
        elif plain_key and e.text().isprintable() and e.text().strip():
            self.typed.emit(e.text())
        else:
            e.ignore()                   # Esc and the rest are for the window

    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
        idx = self.indexAt(e.position().toPoint())
        row = self.model_.rows[idx.row()] if idx.isValid() else None
        row = row if isinstance(row, Item) else None
        if row is not self.hot:
            self.hot = row
            self.viewport().setCursor(Qt.PointingHandCursor if row else Qt.ArrowCursor)
            self.viewport().update()

    def leaveEvent(self, e):
        self.hot = None
        self.viewport().update()
        super().leaveEvent(e)

    def contextMenuEvent(self, e):
        if e.reason() == e.Reason.Keyboard and self.current in self.model_.place:
            rect = self.visualRect(self.model_.index(self.model_.place[self.current]))
            self.menu.emit(self.current, self.viewport().mapToGlobal(QPoint(rect.left() + 40, rect.center().y())))
            return
        idx = self.indexAt(e.pos())
        row = self.model_.rows[idx.row()] if idx.isValid() else None
        if isinstance(row, Item):
            self.picked.emit(row)
            self.menu.emit(row, e.globalPos())

    def focusInEvent(self, e):
        self.ring = e.reason() in KEYBOARD
        super().focusInEvent(e)
        self.viewport().update()

    def focusOutEvent(self, e):
        self.ring = False
        super().focusOutEvent(e)
        self.viewport().update()


# ---------------------------------------------------------------- one request
class Linked:
    """A text reached with Tab: the focus goes to its first link."""

    def focusInEvent(self, e):
        super().focusInEvent(e)
        if e.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason) and not self.textCursor().hasSelection():
            self.focusNextPrevChild(e.reason() == Qt.TabFocusReason)      # to a link at once, so the focus shows


class Reply(Linked, Answer):
    pass


class Ask(Linked, Doc):
    """What they asked, to select and copy. A very long one is cut and opens with a click."""
    CUT = 420

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAccessibleName("Заявка")
        self.full = False
        self.anchorClicked.connect(self._toggle)

    def set(self, text: str):
        if text != self.raw:
            self.raw, self.full = text, False
            self._write()

    def _again(self):
        self._write()

    def _toggle(self, url):
        if url.toString() == "more:":
            self.full = not self.full
            QTimer.singleShot(0, self, self._write)       # not while the click is still being handled

    def _write(self):
        long = len(self.raw) > self.CUT + 80
        text = self.raw if self.full or not long else self.raw[:self.CUT].rsplit(None, 1)[0] + "…"
        role = "title" if len(text) <= 110 and "\n" not in text else "lead" if len(text) <= 240 else "body"
        cur = self._start()
        cf = self._block(cur, role)
        cur.insertText(text.replace("\n", NEW_LINE), cf)
        if long:
            f = QTextCharFormat()
            f.setFont(T.font("meta", 500))
            f.setForeground(T.c("airText"))
            f.setAnchor(True)
            f.setAnchorHref("more:")
            cur.insertText("  по-малко" if self.full else "  още", f)
        self.updateGeometry()


def one_line(s: dict) -> str:
    """A step as it is drawn when it is cut."""
    return " ".join(step_words(s["k"], s["text"]).split())


class Trail(Linked, Steps):
    """The steps in the window: they can all be opened at once, and a search opens the ones where
    the match is in the part that is cut."""

    def __init__(self, parent=None):
        super().__init__(inset=30, spine=7.0, parent=parent)
        self.setProperty("surface", "win")

    def long_ones(self) -> set[int]:
        return {n for n, s in enumerate(self.steps) if len(one_line(s)) > CUT.get(s["k"], 160)}

    def open_all(self, on: bool):
        self.open = self.long_ones() if on else set()
        self._write()
        self.grew.emit()

    def look_for(self, ws: tuple):
        def hidden(s: dict) -> bool:
            low = one_line(s).lower()
            return any(w in low and w not in low[:CUT.get(s["k"], 160)] for w in ws)
        more = {n for n in self.long_ones() - self.open if hidden(self.steps[n])} if ws else set()
        if more:
            self.open |= more
            self._write()


def highlight(doc: Doc, ws: tuple):
    """Put what was searched for on a wash, in a text that is already written."""
    out = []
    for w in ws:
        cur = QTextCursor(doc.document())
        while len(out) < 300:
            cur = doc.document().find(w, cur)
            if cur.isNull():
                break
            sel = QTextEdit.ExtraSelection()
            sel.cursor = cur
            sel.format.setBackground(T.c("air", .32))
            out.append(sel)
    doc.setExtraSelections(out)


class Actions(QWidget):
    """What can be done with a request. When there is little room the words get shorter, then the
    icons stay alone; nothing goes away."""

    def __init__(self, go, again, copy, menu, parent=None):
        super().__init__(parent)
        self.go = Button("Продължи оттук", "primary", "reply", tip="Отваря лентата с тази заявка за основа", click=go,
                         parent=self)
        self.again = Button("Попитай пак", icon="retry", click=again, parent=self)
        self.copy = Copy(copy, "Копирай отговора", kind="quiet", parent=self)
        self.more = IconButton("more", "Още", click=menu, parent=self)
        self.all = (self.go, self.again, self.copy, self.more)
        self.short = 0
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        follow_theme(self, self._fit)

    def sizeHint(self):
        return QSize(300, self.go.sizeHint().height())

    def minimumSizeHint(self):
        return QSize(120, self.go.sizeHint().height())

    def _wide(self) -> int:
        return sum(b.sizeHint().width() for b in self.all) + 8 * (len(self.all) - 1)

    def _fit(self):
        done = self.copy.icon_name == "check"          # „Копирано“ is up: only move things
        for n, (again, copy) in enumerate((("Попитай пак", "Копирай отговора"), ("Попитай пак", "Копирай"),
                                           ("Попитай пак", ""), ("", ""))):
            if not done:
                self.copy.label, self.copy.done = copy, "Копирано" if copy else ""
                for b, text, name in ((self.again, again, "Попитай пак"), (self.copy, copy, "Копирай отговора")):
                    b.set(text=text, tip="" if text == name else name)
                    b.setAccessibleName(name)
            self.short = n
            if self._wide() <= self.width() or done:
                break
        x = 0
        for b in self.all:
            s = b.sizeHint()
            b.setGeometry(x, (self.height() - s.height()) // 2, s.width(), s.height())
            x += s.width() + 8

    def resizeEvent(self, e):
        self._fit()
        super().resizeEvent(e)

    def event(self, e):
        if e.type() == QEvent.LayoutRequest:
            self._fit()
        return super().event(e)


class Detail(Scroll):
    """One request: what was asked, what can be done with it, the answer and the way to it."""

    def __init__(self, win: "HistoryWindow"):
        super().__init__(QWidget())
        self.win = win
        self.item: Item | None = None
        self.words: tuple = ()
        self.setFocusPolicy(Qt.TabFocus)
        self.setAccessibleName("Заявката и отговорът")
        self.ask = Ask()
        self.meta = Para(role="meta", color="t3")
        self.actions = Actions(win.resume, win.again, lambda: self.item and self.item.reply, win.more)
        self.strip = Strip()
        self.answer = Reply()
        self.head = QWidget()
        self.how = Para("Как стигнах дотук", role="strong")
        self.unfold = Button("Разгъни всичко", "ghost", size=28, click=self._unfold)
        self.report = Button("Отвори доклада", "ghost", "page", size=28, click=lambda: win.open_file("report.md"))
        row = QHBoxLayout(self.head)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(self.how, 1, Qt.AlignVCenter)
        row.addWidget(self.unfold)
        row.addWidget(self.report)
        self.first = Button("", "ghost", "up", size=28, click=self._all_steps)
        self.steps = Trail()
        self.steps.grew.connect(self._mark)
        self.lay = QVBoxLayout(self.widget())
        self.lay.setSpacing(0)
        for w, gap in ((self.ask, 4), (self.meta, 16), (self.actions, 20), (self.strip, 16), (self.answer, 22),
                       (self.head, 6), (self.first, 4), (self.steps, 0)):
            self.lay.addWidget(w, 0, Qt.AlignLeft if w is self.first else Qt.Alignment())
            self.lay.addSpacing(gap) if gap else None
        self.lay.addStretch(1)
        self.gaps = {w: self.lay.itemAt(n + 1).spacerItem() for n in range(self.lay.count() - 2)
                     if (w := self.lay.itemAt(n).widget()) and self.lay.itemAt(n + 1).spacerItem()}
        for d in (self.ask, self.answer, self.steps):
            d.copyAvailable.connect(lambda on, d=d: on and self._only(d))
        self._margins()
        self.widget().hide()

    def _only(self, one: Doc):
        """One selection at a time, or Ctrl+C would have to guess."""
        for d in (self.ask, self.answer, self.steps):
            if d is not one and d.textCursor().hasSelection():
                cur = d.textCursor()
                cur.clearSelection()
                d.setTextCursor(cur)

    def _margins(self):
        w = self.viewport().width()
        self.lay.setContentsMargins(28, 14, max(24, w - 28 - WIDE), 28)

    def resizeEvent(self, e):
        self._margins()
        super().resizeEvent(e)

    def _visible(self, w: QWidget, on: bool):
        """Show or hide a part together with the gap under it."""
        w.setVisible(on)
        if w in self.gaps:
            gap = {self.strip: 16, self.answer: 22, self.head: 6, self.first: 4}.get(w, 0)
            self.gaps[w].changeSize(0, gap if on else 0)

    # ------------------------------------------------ filling
    def show_item(self, i: Item | None, ws: tuple = ()):
        same = i is not None and self.item is not None and i.e == self.item.e
        if same and ws == self.words:
            self.item = i
            return
        self.words = ws
        if i is None:
            self.item = None
            self.widget().hide()
            return
        self.widget().show()
        if not same:
            self.item = i
            self.setUpdatesEnabled(False)
            self._fill(i)
            self.setUpdatesEnabled(True)
            self.verticalScrollBar().setValue(0)
        self.item = i
        self.steps.look_for(ws)
        self._mark()

    def _fill(self, i: Item):
        self.ask.set(i.ask or "Без думи")
        self.set_meta()
        self.ask.setFocusPolicy(Qt.StrongFocus if len(i.ask) > Ask.CUT + 80 else Qt.ClickFocus)
        self.actions.again.setEnabled(bool(i.ask))
        self.actions.copy.setEnabled(bool(i.reply))
        p = i.problem
        if p:
            self.strip.tone, self.strip.icon_name = p.tone, "warn"
            page = next((b for b in p.buttons if b[1].startswith("settings:") or b[1] == "check"), None)
            self.strip.set("", page[0] if page else "",
                           page and (lambda: self.win.host.open_settings(page[1].split(":")[-1])))
            self.strip.para.set((p.title.rstrip(".") + ". ", "t1", 600), problem_text(i))
        elif i.status == "need":
            self.strip.tone, self.strip.icon_name = "sun", "bubble"
            self.strip.set("Тук чаках отговор от теб. „Продължи оттук“ отваря лентата, за да ми го дадеш.")
        self._visible(self.strip, bool(p) or i.status == "need")
        self.answer.set("" if p else i.reply or "Няма отговор.")
        self._visible(self.answer, not p)
        links = any(f.isCharFormat() and f.toCharFormat().isAnchor() for f in self.answer.document().allFormats())
        self.answer.setFocusPolicy(Qt.StrongFocus if links else Qt.ClickFocus)      # Tab goes through the links
        steps, t0 = trail(i)
        run = self.win.run_files(i)
        self._visible(self.head, bool(steps) or "report.md" in run)
        self.how.set("Как стигнах дотук" if steps else "Всичко по задачата")
        self.report.setVisible("report.md" in run)
        self._steps(steps, t0, MANY_STEPS if len(steps) > MANY_STEPS + 10 and not self._hidden_hit(steps) else 0)
        self.steps.setVisible(bool(steps))
        self.unfold.set("Разгъни всичко")
        self.unfold.setVisible(bool(self.steps.long_ones()))

    def _hidden_hit(self, steps) -> bool:
        return any(w in s["text"].lower() for s in steps[:-MANY_STEPS] for w in self.words)

    def _steps(self, steps, t0, limit: int):
        self.steps.set(steps, t0, limit=limit)
        self._visible(self.first, bool(limit))
        if limit:
            n = len(steps) - limit
            self.first.set(f"Покажи и {'първите ' + str(n) if n > 1 else 'първата'}")

    def _all_steps(self):
        self._steps(self.steps.steps, self.steps.t0, 0)
        self._mark()

    def _unfold(self):
        on = self.unfold.text() == "Разгъни всичко"
        if on and self.steps.limit:
            self._steps(self.steps.steps, self.steps.t0, 0)
        self.steps.open_all(on)
        self.unfold.set("Свий" if on else "Разгъни всичко")

    def set_meta(self):
        if self.item is not None:
            self.meta.set(" · ".join(meta(self.item)))
            self.meta.setToolTip(exact(self.item.asked))

    def _mark(self):
        for d in (self.ask, self.answer, self.steps):
            highlight(d, self.words)

    # ------------------------------------------------ keys
    def page(self, d: int):
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + d * max(40, self.viewport().height() - 60))

    def selected(self) -> str:
        """The text they have selected in any part of it."""
        return next((d.textCursor().selection().toPlainText() for d in (self.ask, self.answer, self.steps)
                     if d.textCursor().hasSelection()), "").replace(NBSP, " ")

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self.viewport().update()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.viewport().update()

    def paintEvent(self, e):
        if self.hasFocus():
            p = QPainter(self.viewport())
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(T.c("air"), 2))
            p.drawRoundedRect(QRectF(self.viewport().rect()).adjusted(10, 1, -2, -3), 10, 10)
            p.end()
        super().paintEvent(e)


# ---------------------------------------------------------------- nothing to show
class Blank(QWidget):
    """The wing at rest over a line, a sentence, and what to do about it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.title = Para(role="title", align=Qt.AlignHCenter)
        self.text = Para(role="ui", color="t2", align=Qt.AlignHCenter)
        self.button = Button("", "quiet", click=lambda: self._do and self._do())
        self.keys = Keys(plat.TALK_KEY, "работи навсякъде")
        self._do = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(40, 0, 40, 0)
        lay.setSpacing(0)
        lay.addStretch(4)
        lay.addSpacing(64)
        lay.addWidget(self.title)
        lay.addSpacing(6)
        lay.addWidget(self.text)
        lay.addSpacing(20)
        lay.addWidget(self.button, 0, Qt.AlignHCenter)
        lay.addSpacing(12)
        lay.addWidget(self.keys, 0, Qt.AlignHCenter)
        lay.addStretch(5)
        follow_theme(self)

    def say(self, title: str, text: str, button: str = "", do=None, warm: bool = False):
        self.title.set(title)
        self.text.set(text)
        self._do = do
        self.button.setVisible(bool(button))
        self.button.set(button or None, "mic" if warm else "", "warm" if warm else "quiet")
        self.keys.setVisible(warm)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, y = self.width(), self.title.y() - 30
        x = w / 2
        g = QLinearGradient(x - 230, 0, x - 8, 0)
        g.setColorAt(0, T.c("t3", 0))
        g.setColorAt(1, T.c("t3", .8))
        p.setPen(QPen(g, 2, Qt.SolidLine, Qt.FlatCap))
        path = QPainterPath(QPointF(x - 230, y + 8))
        path.cubicTo(x - 130, y + 10, x - 70, y - 4, x - 6, y)
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        g = QLinearGradient(x + 24, 0, x + 230, 0)
        c = T.c("hair")
        g.setColorAt(0, c)
        c.setAlpha(0)
        g.setColorAt(1, c)
        p.setPen(QPen(g, 1))
        p.drawLine(QPointF(x + 24, y + .5), QPointF(x + 230, y + .5))
        icons.paint_wing(p, x + 4, y - 1, 34, T.c("t3"), 4)


class Search(Field):
    """The search field, with a ✕ of ours (Esc does the same)."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.x = IconButton("close", "Изчисти търсенето (Esc)", 26, "t2", self.clear, self)
        self.x.setFocusPolicy(Qt.NoFocus)
        self.x.hide()
        self.setTextMargins(24, 0, 26, 0)
        self.textChanged.connect(lambda t: self.x.setVisible(bool(t)))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.x.move(self.width() - 32, (self.height() - 26) // 2)


class _Grip(QSplitterHandle):
    """The invisible edge between the list and the request: a line shows when the pointer is on it."""

    def enterEvent(self, e):
        self.update()

    leaveEvent = enterEvent

    def paintEvent(self, _):
        if self.underMouse():
            QPainter(self).fillRect(QRect(self.width() // 2, 8, 2, self.height() - 16), T.c("hair"))


class _Split(QSplitter):
    def createHandle(self):
        return _Grip(self.orientation(), self)


# ---------------------------------------------------------------- the window
class HistoryWindow(Window):
    """Every request, to read, search, continue, repeat, copy or throw away."""
    _ready = Signal(object, object)      # a job from the thread is done: what to do with it, its result

    def __init__(self, host):
        super().__init__("Airglide: история", "history", (1040, 740), (820, 520), host.settings)
        self.host = host
        self.items: list[Item] | None = None         # newest first; None until the file is read
        self.shown: list[Item] = []
        self.current: Item | None = None
        self.broken = self._quiet = False
        self._target = None              # the key of an entry to show once it is read
        self._wanted = False             # the window was closed when that was asked for
        self._gone: list[tuple] = []     # what „Върни“ brings back: (entry, its place)
        self._jobs, self._pool = 0, None
        self._today = date.today()
        self._ready.connect(self._finish)
        self._build()
        self._keys()
        self.undo_timer = QTimer(self, singleShot=True, interval=UNDO, timeout=self._undo_over)
        self.minute = QTimer(self, interval=20000, timeout=self._minute)
        follow_theme(self, self._dress)

    def _build(self):
        self.search = Search("Търси в заявки, отговори и стъпки", icon="search", name="Търсене")
        self.search.setMinimumWidth(160)
        self.search.setMaximumWidth(720)
        self.search.textChanged.connect(lambda _: self._quiet or self._fill())
        self.search.installEventFilter(self)
        self.which = Segmented([*FILTERS], "all", "Кои заявки", lambda _: self._fill())
        self.which.options[3] += ("Чакат отговор от теб, спрени са или не са станали",)
        top = QHBoxLayout()
        top.setContentsMargins(20, 16, 20, 10)
        top.setSpacing(12)
        top.addWidget(self.search, 1000)
        top.addStretch(1)
        top.addWidget(self.which)
        self.top = QWidget()
        self.top.setLayout(top)
        self.day = DayLine()
        self.day.picked.connect(self._pick)
        self.day.turned.connect(self.turn)
        self.list = EntryList()
        self.list.picked.connect(self._pick)
        self.list.asked.connect(lambda _: self.again())
        self.list.dropped.connect(self.delete)
        self.list.typed.connect(self._type)
        self.list.menu.connect(self._row_menu)
        self.strip = Strip(tone="air", icon="bin", button="Върни", click=self.undo)
        self.strip.button.set(kind="quiet")
        self.foot = QWidget()
        foot = QHBoxLayout(self.foot)
        foot.setContentsMargins(8, 6, 17, 8)         # as wide as the selected row above it
        foot.addWidget(self.strip)
        self.foot.hide()
        left = QWidget()
        lay = QVBoxLayout(left)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.list, 1)
        lay.addWidget(self.foot)
        left.setMinimumWidth(280)
        self.detail = Detail(self)
        self.detail.setMinimumWidth(380)
        self.list.paged.connect(self.detail.page)
        for d in (self.detail.ask, self.detail.answer, self.detail.steps):
            d.installEventFilter(self)
        self.split = _Split(Qt.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(8)
        self.split.addWidget(left)
        self.split.addWidget(self.detail)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 2)
        wide = self._sizes().get("history_list")
        wide = int(wide) if isinstance(wide, (int, float)) and 280 <= wide <= 700 else 360
        self.split.setSizes([wide, max(380, self.width() - wide - 8)])
        self.nothing = Blank()
        self.under = QStackedWidget()
        self.under.addWidget(self.split)
        self.under.addWidget(self.nothing)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.top)
        lay.addWidget(self.day)
        lay.addSpacing(2)
        lay.addWidget(self.under, 1)

    def _keys(self):
        for keys, fn in ((QKeySequence.Find, self._find), (QKeySequence.Copy, self.copy), ("F5", self.reload),
                         ("Ctrl+R", self.reload), ("Alt+Left", lambda: self.turn(-1)), ("Alt+Right", lambda: self.turn(1))):
            QShortcut(QKeySequence(keys), self, activated=fn)

    def _sizes(self) -> dict:
        return self.settings.extra.get("windows") or {}

    # ------------------------------------------------ opening and reading
    def open(self):
        """Show it; if it was closed, from the newest request on."""
        if not self.isVisible():
            if not self._wanted:
                self.current = None
            self._wanted = False
            self._clear()
            self.reload()
        super().open()
        self.search.setFocus(Qt.OtherFocusReason)

    def showEvent(self, e):
        super().showEvent(e)
        self.minute.start()
        if self.items is None and not self._jobs:
            self.reload()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.minute.stop()

    def closeEvent(self, e):
        self._undo_over()
        sizes, wide = self.settings.extra.setdefault("windows", {}), self.split.sizes()[0]
        if wide and abs(wide - (sizes.get("history_list") or 360)) > 8:
            sizes["history_list"] = wide
            self.settings.save()
        super().closeEvent(e)

    def reload(self):
        """Read the file again; what is selected, searched for and in sight stays."""
        self._run(lambda: read(ready=self._big()), self._loaded)

    def _loaded(self, items: list[Item] | None):
        self.broken = items is None
        self.items = items or []
        self._today = date.today()
        self._fill(keep=True)
        self._target = None              # it is not in the file any more, if it is still here

    def _run(self, job, then):
        """Do something with the file: at once if it is small, else in a thread, one after another."""
        if not self._jobs and not self._big():
            then(self._try(job))
            return
        self._jobs += 1
        if self._pool is None:
            self._pool = ThreadPoolExecutor(1, "history")

        def work():
            r = self._try(job)
            try:
                self._ready.emit(then, r)
            except RuntimeError:         # the window is gone
                pass
        self._pool.submit(work)

    @staticmethod
    def _big() -> bool:
        try:
            return os.path.getsize(history.FILE) > BIG
        except OSError:
            return False

    @staticmethod
    def _try(job):
        try:
            return job()
        except Exception as e:           # a file nobody can read must not take the window down
            print("history:", type(e).__name__, e)
            return None

    def _finish(self, then, result):
        self._jobs -= 1
        if shiboken6.isValid(self):
            then(result)

    def _minute(self):
        """Time goes on: the wing moves, and after midnight "Днес" is another day."""
        if date.today() != self._today:
            self.reload()
        self.day.update()

    def _dress(self):
        self.detail._mark()
        self.update()

    # ------------------------------------------------ what is shown
    def _fill(self, keep: bool = False):
        if self.items is None:
            return
        ws, which = words(self.search.text()), self.which.value()
        self.shown = [i for i in self.items if fits(i, ws, which)]
        key = self._target or (self.current.key if self.current else None)
        found = next((i for i in self.items if i.key == key), None) if key else None
        if self._target and found:
            self._target = None
            keep = False
            self.current = found
            if found not in self.shown:              # the search or the filter hides it
                self._clear()
                return self._fill()
        old = self.current
        keep = keep and old is not None
        self.current = found if found in self.shown else self._neighbour(old) if keep else None
        self.current = self.current or (self.shown[0] if self.shown else None)
        self.top.setVisible(bool(self.items))
        self.day.setVisible(bool(self.items))
        self.under.setCurrentIndex(0 if self.shown else 1)
        if not self.shown:
            self._say_nothing()
        self.list.set(by_day(self.shown), self.current, ws, keep)
        self.detail.show_item(self.current, ws)
        self._fly()

    def _neighbour(self, old: Item | None) -> Item | None:
        """What to select when the selected one is gone: the next older one."""
        return next((i for i in self.shown if i.asked <= old.asked), None) if old else None

    def _fly(self):
        """The day line follows the day of what is selected."""
        if not self.items:
            return
        day = self.current.day if self.current else self.day.day or self.items[0].day
        its = [i for i in self.items if i.day == day]
        if not its:
            day = self.items[0].day
            its = [i for i in self.items if i.day == day]
        lit = None if len(self.shown) == len(self.items) else {i for i in self.shown if i.day == day}
        days = {i.day for i in self.shown}
        self.day.set(day, its, lit, self.current, any(d < day for d in days), any(d > day for d in days))

    def _say_nothing(self):
        q = " ".join(self.search.text().split())
        if self.broken:
            self.nothing.say("Историята не се отвори", "Файлът ѝ не може да се прочете.", "Опитай пак", self.reload)
        elif not self.items:
            self.nothing.say("Тук ще е всичко, което съм направил", "Всяка заявка остава тук с отговора и стъпките до него.",
                             "Кажи нещо", self.host.talk, warm=True)
        elif q:
            other = self.which.value() != "all"
            self.nothing.say(f"Няма нищо за „{q[:60] + ('…' if len(q) > 60 else '')}“",
                             "Търся във всички заявки, отговори и стъпки." if not other else
                             f"Търся само в „{self.which.options[self.which.index][0]}“.",
                             "Изчисти търсенето" if not other else "Търси във всички",
                             lambda: (self.which.set_value("all") if other else self.search.clear(), self._fill()))
        else:
            title, text = {"mine": ("Няма твои заявки", "Засега само други агенти са ми давали задачи."),
                           "agents": ("Няма задачи от агенти", "T3 Code и терминалът ми дават задачи с „airglide run“."),
                           "open": ("Няма недовършени", "Всичко е стигнало докрай.")}.get(self.which.value(), ("", ""))
            self.nothing.say(title, text, "Покажи всички", self._clear_and_fill)

    def _clear(self):
        self._quiet = True
        self.search.clear()
        self.which.set_value("all")
        self._quiet = False

    def _clear_and_fill(self):
        self._clear()
        self._fill()
        self.list.setFocus(Qt.OtherFocusReason)

    def _pick(self, i: Item):
        if i not in self.list.model_.place:          # a rise that the filter leaves out
            self._target = i.key
            self._fill()
            return
        self.current = i
        self.list.select(i)
        self.detail.show_item(i, self.list.words)
        if i.day != self.day.day:
            self._fly()
        self.day.select(i)

    def show_entry(self, entry: dict | None):
        """Select this one, whatever is searched for or filtered now."""
        if entry:
            self._target, self._wanted = (entry.get("t"), entry.get("ask")), not self.isVisible()
            self.reload()

    def turn(self, by: int):
        """To the nearest day before or after that has something in it."""
        days = sorted({i.day for i in self.shown})
        days = [d for d in days if d < self.day.day] if by < 0 else [d for d in days if d > self.day.day]
        if days:
            day = days[-1] if by < 0 else days[0]
            i = next(i for i in self.shown if i.day == day)
            self._pick(i)
            self.list.reveal(i, top=True)

    # ------------------------------------------------ what can be done
    def resume(self):
        if self.current:
            self.host.resume(self.current.e)

    def again(self):
        if self.current and self.current.ask:
            self.host.repeat(self.current.ask)

    def copy(self):
        """Ctrl+C: what is selected, else the answer."""
        text = self.search.selectedText() if self.search.hasFocus() else ""
        text = text or self.detail.selected()
        if text:
            QGuiApplication.clipboard().setText(text)
        elif self.current and self.current.reply:
            self.detail.actions.copy.click()

    def copy_all(self):
        if self.current:
            QGuiApplication.clipboard().setText(as_copy(self.current))
            c = self.detail.actions.copy
            c.set(c.done, "check")
            QTimer.singleShot(1600, c, c._back)

    def run_files(self, i: Item | None) -> list[str]:
        """Which of the files of a task from an agent are still there."""
        rid = str(i.e.get("run") or "") if i else ""
        if not re.fullmatch(r"[\w.-]+", rid) or rid in (".", ".."):
            return []
        return [n for n in ("report.md", "screen.png") if (runs.folder(rid) / n).exists()]

    def open_file(self, name: str):
        if name in self.run_files(self.current):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(runs.folder(str(self.current.e["run"])) / name)))

    def delete(self, i: Item | None = None):
        """Take it out at once; for a few seconds „Върни“ brings it back."""
        i = i if isinstance(i, Item) else self.current
        if i is None or i not in (self.items or []):
            return
        self.items = [x for x in self.items if x is not i]
        if self.current is i:
            its = list(self.list.model_.place)
            n = its.index(i) if i in its else 0
            self.current = (its[n + 1:n + 2] or its[max(0, n - 1):n] or [None])[0]
        self._run(lambda: (i.e, history.remove(i.e)), self._removed)
        self._fill(keep=True)
        if self.current:
            self.list.reveal(self.current)

    def _removed(self, r):
        if not r or r[1] is None:
            return
        self._gone.append(r)
        self.strip.para.set("Изтрита е от историята" if len(self._gone) == 1 else f"Изтрити са {len(self._gone)}")
        self.foot.show()
        self.undo_timer.start()

    def undo(self):
        gone, self._gone = self._gone, []
        self._undo_over()
        if gone:
            self._target = (gone[-1][0].get("t"), gone[-1][0].get("ask"))
            self._run(lambda: [history.put_back(e, at_) for e, at_ in reversed(gone)], lambda _: self.reload())
            self.list.setFocus(Qt.OtherFocusReason)

    def _undo_over(self):
        self.undo_timer.stop()
        self._gone = []
        self.foot.hide()

    def _menu(self, whole: bool) -> Menu:
        i, m = self.current, Menu(self)
        if whole:
            m.add("Продължи оттук", self.resume, "reply")
            m.add("Попитай пак", self.again, "retry", enabled=bool(i.ask))
            m.add("Копирай отговора", self.copy_answer, "copy", enabled=bool(i.reply))
        m.add("Копирай всичко", self.copy_all, "page", "Заявката, стъпките и отговора")
        files = self.run_files(i)
        if "report.md" in files:
            m.add("Отвори доклада", lambda: self.open_file("report.md"), "out")
        if "screen.png" in files:
            m.add("Виж екрана накрая", lambda: self.open_file("screen.png"), "eye")
        m.addSeparator()
        m.add("Изтрий от историята\t" + ("⌘⌫" if plat.MAC else "Del"), self.delete, "bin")
        return m

    def copy_answer(self):
        self.detail.actions.copy.click()

    def more(self):
        b = self.detail.actions.more
        self._menu(whole=False).popup(b.mapToGlobal(QPoint(0, b.height() + 4)))

    def _row_menu(self, _i, pos: QPoint):
        self._menu(whole=True).popup(pos)

    # ------------------------------------------------ keys
    def _find(self):
        self.search.setFocus(Qt.ShortcutFocusReason)
        self.search.selectAll()

    def _type(self, text: str):
        """Letters pressed over the list go to the search."""
        self.search.setFocus(Qt.OtherFocusReason)
        self.search.insert(text)

    def eventFilter(self, o, e):
        if e.type() == QEvent.ShortcutOverride and e.matches(QKeySequence.Copy):
            e.ignore()                   # the window decides what is copied
            return True
        if o is self.search and e.type() == QEvent.KeyPress:
            if e.key() in (Qt.Key_Up, Qt.Key_Down, Qt.Key_PageUp, Qt.Key_PageDown) and self.shown:
                return self.list.move_by_key(e.key())
            if e.key() == Qt.Key_Escape and self.search.text():
                self.search.clear()
                return True
        return super().eventFilter(o, e)
