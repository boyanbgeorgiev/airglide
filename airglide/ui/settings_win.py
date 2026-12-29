"""The settings: a page for each thing. Every change is saved and applied at once, so there is no
„Запази“; only a key is saved by its own button, after it was tried.

A page writes `host.settings`, saves, and tells the controller what kind of change it was
(`host.changed`): the controller knows what has to restart and when.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import threading
from collections import deque
from typing import NamedTuple

import shiboken6
from PySide6.QtCore import (Property, QEasingCurve, QElapsedTimer, QEvent, QObject, QPointF, QPropertyAnimation, QRectF,
                            QSize, Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import (QColor, QDesktopServices, QFontMetricsF, QGuiApplication, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPolygonF)
from PySide6.QtWidgets import QGraphicsOpacityEffect, QHBoxLayout, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget

from .. import checks, claude_code, config, keytest, plat, speech, voice
from ..plat import MAC
from . import icons
from .airline import AirLine, spent
from .check_page import CheckPage
from .theme import DARK, LIGHT, T
from .voice_parts import FixesEditor, WordsEditor
from .widgets import (Button, ChoiceCard, Field, Group, Keys, Line, Para, Scroll, Segmented, Select, SettingRow, Strip,
                      Switch, Window, _Press, follow_theme, ms, paint_keys, rounded, split_keys)

PAGES = (("listen", "Слушане", "wave"), ("voice", "Моят глас", "voice"), ("speech", "Разпознаване", "cloud"),
         ("think", "Мислене", "loop"), None,
         ("reply", "Отговори", "bubble"), ("consent", "Съгласие", "shield"), ("look", "Вид", "look"),
         ("keys", "Клавиши", "keys"), None,
         ("check", "Проверка", "pulse"))
STORE = plat.KEYRING
OTHER = object()                    # „Друг…“ in a list of models
PAGE_WIDTH = 720                    # a row longer than this is hard to follow with the eye

GROQ_KEYS = "https://console.groq.com/keys"
CLOUDFLARE_KEYS = "https://dash.cloudflare.com/?to=/:account/ai/workers-ai"
ANTHROPIC_KEYS = "https://platform.claude.com/settings/keys"


# ---------------------------------------------------------------- the logic, without widgets
def with_own(options: list[tuple], value, label=str) -> list[tuple]:
    """The options, and the saved value too when it was set by hand to something else: numbers in
    their place, words at the end."""
    if any(o[1] == value for o in options):
        return list(options)
    own = (label(value), value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        i = next((i for i, o in enumerate(options) if o[1] > value), len(options))
        return [*options[:i], own, *options[i:]]
    return [*options, own]


def number(v) -> float:
    try:
        return max(0.0, float(v or 0))
    except (TypeError, ValueError):
        return 0.0


def longest(silence: float) -> float:
    """How long an unfinished sentence may wait: the same rule as where the microphone is stopped."""
    return max(silence, min(8.0, max(speech.LONG_PAUSE, silence * 2)))


def tail(key: str) -> str:
    """The end of a key, enough to tell two keys apart. Nothing of a short one."""
    key = (key or "").strip()
    return key[-3:] if len(key) >= 16 else ""


def things(n: int) -> str:
    return "едно нещо чака" if n == 1 else f"{n} неща чакат"


class Secret(NamedTuple):
    """Where one key lives. What is read and written goes through config, except removing."""
    name: str
    env: str
    user: str
    file: str
    get: str
    set: str
    what: str                       # which part of Airglide uses it, for host.changed

    def stored(self) -> str:
        return getattr(config, self.get)() or ""

    def save(self, value: str) -> str:
        return getattr(config, self.set)(value)

    def forget(self) -> bool:
        """Take it out of the keyring and out of the file. False: something still has it."""
        return config.forget_secret(self.user, config.CONFIG_DIR / self.file) and not self.stored()


GROQ = Secret("Groq", "GROQ_API_KEY", config.GROQ_USER, "groq_key", "get_groq_key", "set_groq_key", "speech")
CLOUDFLARE = Secret("Cloudflare", "CLOUDFLARE_AI_TOKEN", config.CLOUDFLARE_USER, "cloudflare_token",
                    "get_cloudflare_token", "set_cloudflare_token", "speech")
ANTHROPIC = Secret("Anthropic", "ANTHROPIC_API_KEY", config.KEYRING_USER, "api_key", "get_api_key", "set_api_key", "agents")


def sentences_read() -> int:
    """How many sentences the voice print was made of; 0 when that is not known."""
    try:
        return len(json.loads(voice.PROFILE_FILE.read_text()).get("own_scores") or [])
    except (OSError, ValueError, AttributeError):
        return 0


def open_shortcuts() -> bool:
    """The desktop's own settings for shortcuts, where these two can be changed."""
    for cmd in (["systemsettings", "kcm_keys"], ["kcmshell6", "kcm_keys"]):
        if shutil.which(cmd[0]):
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return True
            except OSError:
                pass
    return False


class Hush:
    """Hears when they stop talking, the way speech.record_phrase does (it follows the noise in the room)."""

    def __init__(self):
        self.noise = None
        self.last_loud = 0.0        # 0: nobody has spoken yet

    def feed(self, level: float, now: float) -> bool:
        rms = level * 6000
        if self.noise is None:
            self.noise = min(rms, 600.0)
        elif rms < self.noise:
            self.noise = self.noise * .7 + rms * .3
        else:
            self.noise += (rms - self.noise) * .005
        loud = rms > max(self.noise * 2.5, 500)
        if loud:
            self.last_loud = now
        return loud


def browse(url: str) -> None:
    QDesktopServices.openUrl(QUrl(url))


# ---------------------------------------------------------------- small parts
class Away(QObject):
    """Runs something slow in a thread and gives what it returned back on the interface thread."""
    _back = Signal(object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._back.connect(self._land)

    def __call__(self, fn, then) -> None:
        def work():
            try:
                out = fn()
            except Exception as e:
                out = e
            try:
                self._back.emit(then, out)
            except RuntimeError:            # the window is gone
                pass
        threading.Thread(target=work, daemon=True).start()

    def _land(self, then, out):
        who = getattr(then, "__self__", None)
        if not isinstance(who, QObject) or shiboken6.isValid(who):
            then(out)


class EscTo(QObject):
    """Esc in a field that was opened for a moment closes the field, not the window."""

    def __init__(self, w: QWidget, fn):
        super().__init__(w)
        self.fn = fn
        w.installEventFilter(self)

    def eventFilter(self, w, e):
        return e.type() == QEvent.KeyPress and e.key() == Qt.Key_Escape and bool(self.fn())


class Row(SettingRow):
    """SettingRow shows its sentence before it has a parent, which opens a window for a moment and takes the focus."""

    def __init__(self, title: str, desc: str = "", control: QWidget | None = None, below: QWidget | None = None,
                 parent=None):
        super().__init__(title, "", control, below, parent)
        self.set_desc(desc)


class FitRow(Row):
    """A setting whose control goes under the text when there is no room beside it."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.under = False
        follow_theme(self, self._fit)

    def _fit(self):
        c = self.control
        if c is None:
            return
        spare = self.width() - c.sizeHint().width()
        under = spare < T.px(230 if self.under else 214)        # two numbers: no jumping at the edge
        if under == self.under:
            return
        self.under = under
        lay = self.layout()
        top = lay.itemAt(0).layout()
        if under:
            top.removeWidget(c)
            lay.insertWidget(1, c, 0, Qt.AlignLeft)
        else:
            lay.removeWidget(c)
            top.addWidget(c, 0, Qt.AlignRight | Qt.AlignVCenter)
        if hasattr(c, "turn"):
            c.turn(under)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()


class Cards(QWidget):
    """Choices side by side, all as tall as the tallest."""

    def __init__(self, *cards: QWidget, gap: int = 12, parent=None):
        super().__init__(parent)
        self.cards, self.gap = cards, gap
        for c in cards:
            c.setParent(self)
            c.setAutoExclusive(True)        # arrows move between them, Tab goes past
        pol = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        pol.setHeightForWidth(True)
        self.setSizePolicy(pol)
        follow_theme(self, self._again)

    def _again(self):
        self.updateGeometry()
        self._place()

    def _each(self, w: int) -> int:
        return (w - self.gap * (len(self.cards) - 1)) // len(self.cards)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w: int) -> int:
        return max(c.heightForWidth(self._each(w)) for c in self.cards)

    def sizeHint(self):
        return QSize(500, self.heightForWidth(max(self.width(), 400)))

    def minimumSizeHint(self):
        return QSize(300, self.heightForWidth(max(self.width(), 300)))

    def _place(self):
        w = self._each(self.width())
        for i, c in enumerate(self.cards):
            c.setGeometry(i * (w + self.gap), 0, w, self.height())

    def resizeEvent(self, e):
        self._place()
        super().resizeEvent(e)

    def event(self, e):
        if e.type() == QEvent.LayoutRequest:
            self.updateGeometry()
        return super().event(e)


class Note(QWidget):
    """What came out of something, under it: a mark and a sentence."""
    MARK = {"ok": "check", "warn": "warn", "bad": "warn", "wait": "", "info": "info"}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tone = "info"
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.para = Para(role="meta", color="t2")
        lay.addWidget(self.para, 1)
        follow_theme(self)
        self.hide()

    def set(self, tone: str, *spans):
        self.tone = tone
        self.para.set(*spans)
        self.layout().setContentsMargins(24 if self.MARK[tone] else 0, 0, 0, 0)
        self.setVisible(bool(self.para.text()))
        self.update()

    def text(self) -> str:
        return self.para.text()

    def paintEvent(self, _):
        if self.MARK[self.tone]:
            icons.paint(QPainter(self), self.MARK[self.tone], {"info": "t3"}.get(self.tone, self.tone), 8,
                        T.line("meta") / 2, 16)


def paint_seat(p: QPainter, b: Button) -> None:
    """What a ghost button on a raised card sits on, so that it still looks like a button."""
    if b.kind == "ghost" and b.isVisible():
        p.setPen(Qt.NoPen)
        p.setBrush(T.c("hover"))
        p.drawRoundedRect(QRectF(b.geometry()), 10, 10)


class Caps(Keys):
    """A key combination in big keycaps."""

    def _wide(self, k: str) -> int:
        return max(T.px(34), T.fm("label").horizontalAdvance(k) + T.px(22))

    def sizeHint(self):
        return QSize(sum(self._wide(k) + 5 for k in self.keys) - 5, T.px(34) + 2)

    minimumSizeHint = sizeHint

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(T.font("label"))
        x = 0
        for k in self.keys:
            r = QRectF(x, 0, self._wide(k), T.px(34))
            p.setPen(Qt.NoPen)
            p.setBrush(T.c("hover"))
            p.drawRoundedRect(r.translated(0, 2), 9, 9)
            p.setBrush(T.c("raised"))
            p.drawRoundedRect(r, 9, 9)
            p.setPen(T.c("t1"))
            p.drawText(r, Qt.AlignCenter, k)
            x += self._wide(k) + 5


# ---------------------------------------------------------------- the pages' list
class NavItem(_Press):
    def __init__(self, page: str, text: str, icon: str, parent=None):
        super().__init__(parent)
        self.page, self.icon_name, self.count = page, icon, 0
        self.setText(text)
        self.setAccessibleName(text)
        self.setCheckable(True)
        self.setAutoExclusive(True)         # the arrows move the choice, Tab goes on to the page
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def nextCheckState(self):
        self.setChecked(True)

    def set_count(self, n: int):
        if n != self.count:
            self.count = n
            self.setAccessibleName(f"{self.text()}, {things(n)}" if n else self.text())
            self.setToolTip(things(n).capitalize() if n else "")
            self.update()

    def sizeHint(self):
        return QSize(160, T.px(36))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on, hot = self.isChecked(), self.underMouse()
        if self.ring:
            self.paint_ring(p, 10)
        cy = self.height() / 2
        icons.paint(p, self.icon_name, "t1" if on or hot else "t2", 18, cy, 20)
        p.setFont(T.font("ui", 600 if on else None))
        p.setPen(T.c("t1" if on or hot else "t2"))
        p.drawText(QRectF(39, 0, self.width() - 39, self.height()), Qt.AlignVCenter | Qt.AlignLeft, self.text())
        if self.count:
            p.setFont(T.font("small", 600))
            n = str(self.count)
            w = max(T.px(20), p.fontMetrics().horizontalAdvance(n) + 12)
            r = QRectF(self.width() - w - 8, cy - T.px(10), w, T.px(20))
            p.setPen(Qt.NoPen)
            p.setBrush(T.c("warnWash"))
            p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
            p.setPen(T.c("warn"))
            p.drawText(r, Qt.AlignCenter, n)


class Nav(QWidget):
    """The list of pages. The line comes down its left edge and leans towards the open one."""
    picked = Signal(str)
    X, LEAN, SPREAD = 11, 9, 17

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(216)
        self.setAccessibleName("Страници")
        self.items: dict[str, NavItem] = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 18, 12, 16)
        lay.setSpacing(0)
        for it in PAGES:
            if it is None:
                lay.addSpacing(14)
                continue
            b = self.items[it[0]] = NavItem(*it)
            b.clicked.connect(lambda _=False, page=it[0]: self.picked.emit(page))
            lay.addWidget(b)
        lay.addStretch(1)
        self.foot = Para("Всичко се запазва само.", role="small", color="t3")
        lay.addWidget(self.foot)
        self._y = -1.0
        self._anim = QPropertyAnimation(self, b"lean", self)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        follow_theme(self)

    def _get(self):
        return self._y

    def _set(self, v):
        self._y = v
        self.update(0, 0, 28, self.height())

    lean = Property(float, _get, _set)

    def _goal(self) -> float:
        b = next((b for b in self.items.values() if b.isChecked()), None)
        return b.geometry().center().y() + .5 if b else -1.0

    def select(self, page: str):
        self.items[page].setChecked(True)
        to = self._goal()
        self._anim.stop()
        if T.calm or not self.isVisible() or self._y < 0:
            self._set(to)
            return
        self._anim.setDuration(ms(220))
        self._anim.setStartValue(self._y)
        self._anim.setEndValue(to)
        self._anim.start()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.layout().activate()
        self._anim.stop()
        self._set(self._goal())

    def event(self, e):
        if e.type() == QEvent.LayoutRequest:        # another text size: the rows moved
            QTimer.singleShot(0, self, self._settle)
        return super().event(e)

    def _settle(self):
        if shiboken6.isValid(self) and self._anim.state() != QPropertyAnimation.Running:
            self._set(self._goal())

    def fail(self, text: str):
        self.foot.set((text, "bad")) if text else self.foot.set("Всичко се запазва само.")

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h, c = self.height(), self._y
        s = T.px(self.SPREAD)
        pts = QPolygonF()
        y = -2
        while y <= h + 2:
            pts.append(QPointF(self.X + self.LEAN * math.exp(-((y - c) / s) ** 2 / 2), y))
            y += 3
        g = QLinearGradient(0, c - 130, 0, c + 130)
        for at, name in ((0, "hair"), (.34, "air"), (.66, "air"), (1, "hair")):
            g.setColorAt(at, T.c(name))
        p.setPen(QPen(g, 2, Qt.SolidLine, Qt.FlatCap, Qt.RoundJoin))
        p.drawPolyline(pts)


# ---------------------------------------------------------------- a page
class PageScroll(Scroll):
    """Keeps the page's right edge where it is when the scroll bar comes and goes."""

    def __init__(self, page: "Page"):
        super().__init__(page)
        self.verticalScrollBar().rangeChanged.connect(self._edge)

    def _edge(self, *_):
        bar = self.verticalScrollBar()
        self.widget().layout().setContentsMargins(28, 24, 40 - (bar.sizeHint().width() if bar.maximum() else 0), 28)


class Page(QWidget):
    """A heading, a sentence, and rows under them. Knows how to read and write one setting."""
    title = text = ""
    agents = False                  # what is changed here restarts Claude: say so while a task runs

    def __init__(self, win: "SettingsWindow"):
        super().__init__()
        self.win, self.host, self.s = win, win.host, win.host.settings
        self.fresh: list = []       # what brings each control up to date with the settings
        out = QHBoxLayout(self)
        out.setContentsMargins(28, 24, 40, 28)
        out.setSpacing(0)
        col = QWidget()
        col.setMaximumWidth(PAGE_WIDTH)
        self.col = QVBoxLayout(col)
        self.col.setContentsMargins(0, 0, 0, 0)
        self.col.setSpacing(0)
        out.addWidget(col, 1)
        out.addStretch(0)
        if self.title:
            self.sub = Para(self.text, color="t2")
            self.col.addWidget(Para(self.title, role="title"))
            self.col.addSpacing(2)
            self.col.addWidget(self.sub)
            self.col.addSpacing(16)
        self.build()
        self.col.addStretch(1)
        self.load()

    def build(self) -> None: ...

    def load(self) -> None:
        """Show what the settings say now."""
        for fn in self.fresh:
            fn()
        self.tick()

    def tick(self) -> None:
        """Once a second while the page is open."""
        if self.agents:
            wait = self.host.busy()
            self.sub.set(self.text, (" Промените важат след тази задача.", "airText") if wait else "")

    def leave(self) -> None:
        """Another page was opened, or the window closed."""

    # -- one setting ------------------------------------------------------
    def get(self, name: str):
        return self.s.ui(name) if name in self.s.UI else getattr(self.s, name)

    def put(self, name: str, value, what: str = "live") -> bool:
        """Save one setting and tell the controller. False: it was so already, or it could not be saved."""
        if self.get(name) == value:
            return False
        try:
            if name in self.s.UI:
                self.s.set_ui(name, value)
            else:
                setattr(self.s, name, value)
                self.s.save()
        except OSError as e:
            self.win.nav.fail(f"Не мога да запазя: {e.strerror or e}")
            return False
        self.win.nav.fail("")
        if what:
            self.host.changed(what)
        return True

    # -- rows -------------------------------------------------------------
    def add(self, w: QWidget, space: int = 0) -> QWidget:
        if space:
            self.col.addSpacing(space)
        self.col.addWidget(w)
        return w

    def switch(self, title: str, desc: str, name: str, what: str = "live") -> Row:
        c = Switch(bool(self.get(name)), title, lambda on: self.put(name, on, what))
        self.fresh.append(lambda: c.setChecked(bool(self.get(name))))
        return self.add(Row(title, desc, c))

    def segments(self, title: str, desc: str, name: str, options: list, what: str = "live", label=str, then=None,
                 read=None) -> FitRow:
        """A few choices side by side; a value set by hand gets its own."""
        read = read or (lambda: self.get(name))
        c = Segmented(with_own(options, read(), label), read(), title)

        def show():
            now = with_own(c.options, read(), label)
            if now != c.options:
                c.options = now
                c.updateGeometry()
            c.set_value(read())
            if then:
                then(read())

        def chosen(v):
            self.put(name, v, what)
            if then:
                then(v)
        c.changed.connect(chosen)
        self.fresh.append(show)
        return self.add(FitRow(title, desc, c))

    def select(self, title: str, desc: str, name: str, options: list, what: str = "live", label=str, read=None) -> FitRow:
        read = read or (lambda: self.get(name))
        c = Select(with_own(options, read(), label), read(), title, lambda v: self.put(name, v, what))
        self.fresh.append(lambda: c.set_options(with_own(c.options, read(), label)) or c.set_value(read()))
        return self.add(FitRow(title, desc, c))


# ---------------------------------------------------------------- listening
STRANDS = ((1.1, .118, .55, 4.2, .42), (1.4, .062, .75, 2.1, .6), (2.2, .084, 1, 0, 1))     # as on the line in the bar


def murmur(t: float) -> float:
    """A made-up voice: how loud it is at a moment."""
    word = 1 / (1 + math.exp(-9 * (math.sin(t * 2.3 + .7) + .45)))      # quieter between the words
    return (.5 * math.sin(t * 3.3) ** 2 + .5 * math.sin(t * 7.1 + 1) ** 2) * (.2 + .8 * word)


def paint_voice(p: QPainter, x1: float, y0: float, y1: float, env, shift: float, amp: float, color: QColor) -> None:
    """A voice as three weaving strands from the left edge to x1. env(x): how loud it was there."""
    n = max(2, int(x1 / 3))
    xs = [i * x1 / n for i in range(n + 1)]
    loud = [env(x) for x in xs]
    for w, wave, a, ph, op in STRANDS:
        c = QColor(color)
        c.setAlphaF(op)
        p.setPen(QPen(c, w, Qt.SolidLine, Qt.RoundCap, Qt.BevelJoin))
        p.drawPolyline(QPolygonF([QPointF(x, y0 + (y1 - y0) * (x / x1) ** 3 + math.sin((x + shift) * wave + ph) * a * amp
                                          * (e + .035)) for x, e in zip(xs, loud)]))


def paint_dots(p: QPainter, path: QPainterPath, color: QColor, gap: float = 7.0, r: float = .9) -> None:
    n = path.length()
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    d = 0.0
    while d < n:
        p.drawEllipse(path.pointAtPercent(path.percentAtLength(d)), r, r)
        d += gap


class SilencePicture(QWidget):
    """What the chosen silence looks like: their voice, then the wing comes down for exactly that
    long. „Пробвай“ does the same with the real microphone, so it also shows that it hears them."""
    level = Signal(float)
    FLOW = 118                      # px a second that the voice runs to the left
    TALK = 1.3                      # s of made-up voice before the silence

    def __init__(self, page: Page):
        super().__init__()
        self.page = page
        self.total = 2.5            # s of quiet; 0 = only by hand
        self.down = 0.0             # s of quiet so far
        self.mode = "still"         # still, play (the made-up voice), live (theirs)
        self.levels: deque = deque((murmur(i / 30) for i in range(150)), maxlen=150)
        self.shift, self.t, self.now = 0.0, 0.0, 0.0        # where the waves are; the clock; how loud it is
        self.hush, self.stop = Hush(), threading.Event()
        self.heard_at = 0.0
        self.clock = QElapsedTimer()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.level.connect(self._level)
        self.hint = Line("", "meta", "t2")
        self.button = Button("Пробвай", "ghost", "mic", size=32, click=self.toggle)
        self.help = Button("Провери", "ghost", size=32, click=lambda: page.win.show_page("check"))
        self.help.setAccessibleName("Провери микрофона")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        top = QHBoxLayout(self)
        top.setContentsMargins(18, 14, 14, 0)
        top.setSpacing(12)
        top.addWidget(self.hint, 1, Qt.AlignTop)
        top.addWidget(self.help, 0, Qt.AlignTop)
        top.addWidget(self.button, 0, Qt.AlignTop)
        self._idle_words()
        follow_theme(self, self._dress)
        self._dress()

    def _dress(self):
        self.setFixedHeight(T.px(30) + 84 + 2 * T.px(17) + 20)
        self.hint.setFixedHeight(T.px(30))
        self.update()

    def _idle_words(self):
        self.hint.set("Кажи нещо и виж кога ще спра.", "t2")
        self.button.set("Пробвай", "mic")
        self.help.hide()
        self.setAccessibleName("Слушам, докато натиснеш " + plat.TALK_KEY if not self.total else
                               f"Спирам след {spent(self.total)} тишина")

    # -- the made-up voice -------------------------------------------------
    def set_silence(self, seconds: float, play: bool = False):
        self.total = seconds
        if self.mode == "live":
            self.finish()
        self._idle_words()
        if play and seconds and not T.calm and self.isVisible():
            self.mode, self.t, self.down = "play", 0.0, 0.0
            self.clock.start()
            self.timer.start(33)
        else:
            self.rest()

    def rest(self):
        """As it is when nothing happens: landed."""
        self.timer.stop()
        self.mode, self.down = "still", self.total
        self.update()

    # -- theirs ------------------------------------------------------------
    def toggle(self):
        if self.mode == "live":
            self.stop.set()
            return
        self.mode, self.down, self.now, self.heard_at, self.t = "live", 0.0, 0.0, 0.0, 0.0
        self.levels = deque([0.0] * 150, maxlen=150)
        self.hush, self.stop = Hush(), threading.Event()
        stop, quiet = self.stop, self.total or 60.0
        self.hint.set("Слушам. Кажи нещо и замълчи." if self.total else "Слушам. Кажи нещо и натисни „Стига“.", "sunText")
        self.button.set("Стига", "stop")
        self.clock.start()
        self.timer.start(33 if not T.calm else 100)
        self.page.win.away(lambda: speech.record_phrase(self._from_mic, quiet=quiet, max_seconds=30.0, stop=stop),
                           self._recorded)

    def _from_mic(self, v: float):
        try:
            self.level.emit(v)      # the microphone's thread
        except RuntimeError:
            pass

    def _level(self, v: float):
        if self.mode != "live":
            return
        now = self.clock.elapsed() / 1000
        self.now = min(1.0, v * 1.7)
        if self.hush.feed(v, now):
            if not self.heard_at:
                self.hint.set("Чувам те.", "sunText")
            self.heard_at = now
        elif not self.heard_at and now > speech.NOTHING_HEARD:
            self.stop.set()

    def _recorded(self, out):
        if self.mode != "live":
            return
        heard = bool(out) and not isinstance(out, Exception)
        by_hand = self.stop.is_set() and self.heard_at
        late = self.clock.elapsed() > 29500
        self.finish(landed=heard and not by_hand and not late)
        self.help.setVisible(not heard and not by_hand)
        if isinstance(out, Exception):
            self.hint.set("Микрофонът не тръгна. Може да го ползва друга програма.", "bad")
        elif by_hand:
            self.hint.set("Спрях. Микрофонът те чува.", "ok")
        elif heard and late:
            self.hint.set("Спрях след 30 s, толкова трае пробата. Микрофонът те чува.", "ok")
        elif heard:
            self.hint.set(f"Спрях след {spent(self.total)} тишина. Микрофонът те чува.", "ok")
        else:
            self.hint.set("Не чух нищо. Говори по-близо или провери микрофона.", "warn")

    def finish(self, landed: bool = True):
        self.stop.set()
        self._idle_words()
        self.rest()
        if not landed:
            self.down = 0.0

    def hideEvent(self, e):
        if self.mode == "live":
            self.finish()           # never listens when it is not on screen
        elif self.mode == "play":
            self.rest()
        super().hideEvent(e)

    # -- drawing -----------------------------------------------------------
    def _voice(self, dt: float, v: float):
        for _ in range(max(1, round(dt * 30))):
            last = self.levels[-1]
            self.levels.append(last + (v - last) * (.45 if v > last else .2))
        self.shift += max(1, round(dt * 30)) * self.FLOW / 30

    def _tick(self):
        now = self.clock.elapsed() / 1000
        dt, self.t = min(.2, now - self.t), now
        if self.mode == "play":
            if now < self.TALK:
                self._voice(dt, murmur(now + 2))
            else:
                self.down = now - self.TALK
                if self.down >= self.total:
                    self.rest()
                    return
        elif self.mode == "live":
            if not self.heard_at and now > speech.NOTHING_HEARD + .5:
                self.stop.set()         # the microphone sends nothing at all
            quiet = now - self.heard_at if self.heard_at else 0.0
            if self.total and quiet > .35:
                self.down = min(self.total, quiet)
                self.hint.set(f"Тишина. Спирам след {spent(max(.1, self.total - quiet))}.", "sunText")
            else:
                if self.down:
                    self.hint.set("Чувам те.", "sunText")
                self.down = max(0.0, self.down - dt * self.total / .22) if self.total else 0.0
                self._voice(dt, self.now)
        self.update()

    def _loud(self, back: float) -> float:
        i = len(self.levels) - 1 - back / self.FLOW * 30
        if i < 0:
            return 0.0
        a = int(i)
        return self.levels[a] + (self.levels[min(a + 1, len(self.levels) - 1)] - self.levels[a]) * (i - a)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, sun = self.width(), T.c("sun")
        p.setPen(Qt.NoPen)
        p.setBrush(T.c("raised"))
        p.drawRoundedRect(QRectF(self.rect()), 16, 16)
        paint_seat(p, self.button)
        top = 14 + T.px(30)
        ground, high = top + 71.5, top + 22
        x0 = max(104.0, min(170.0, w * .26))
        far = longest(self.total) if self.total else 8.0
        k = (w - x0 - 58) / max(8.4, far + .4, self.total + .4)       # px for a second
        p.setPen(QPen(T.c("hair"), 1))
        p.drawLine(QPointF(0, ground), QPointF(w, ground))
        if not self.total:
            self._by_hand(p, w, x0, high, ground, sun)
        else:
            self._landing(p, w, x0, high, ground, x0 + self.total * k, x0 + far * k if far > self.total + .3 else 0, sun)
        paint_voice(p, x0 - 4, top + 34, high + 4, lambda x: self._loud(x0 - x) * min(1, (x0 - x) / 30), self.shift, 21, sun)
        g = QLinearGradient(0, 0, x0 * .9, 0)       # the voice comes out of nothing at the left
        c = T.c("raised")
        for at, a in ((0, 1), (.25, .8), (.6, .35), (1, 0)):
            c.setAlphaF(a)
            g.setColorAt(at, c)
        p.fillRect(QRectF(0, top + 6, x0 * .9, ground - top - 7), g)

    def _mark(self, p, x, ground, color):
        p.setPen(QPen(color, 2.6, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(x - 7, ground), QPointF(x + 7, ground))

    def _landing(self, p, w, x0, high, ground, x1, x2, sun):
        low = ground - 7

        def y(x, end):
            u = max(0.0, min(1.0, (x - x0) / (end - x0)))
            return high + (low - high) * (u * u * .55 + u * .45)

        def path(a, end):
            out = QPainterPath(QPointF(a, y(a, end)))
            n = max(2, int((end - a) / 5))
            for i in range(1, n + 1):
                q = a + (end - a) * i / n
                out.lineTo(q, y(q, end))
            return out
        u = max(0.0, min(1.0, self.down / self.total))
        gx = x0 + (x1 - x0) * u
        pale = QColor(sun)
        if x2:
            pale.setAlphaF(.38)
            paint_dots(p, path(x0 + 20, x2), pale, 8)
            pale.setAlphaF(.5)
            self._mark(p, x2, ground, pale)
        if u < .97 and x1 - gx > 24:
            pale.setAlphaF(.8)
            paint_dots(p, path(gx + 18, x1), pale)
        self._mark(p, x1, ground, sun)
        if gx - x0 > 3:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(sun, 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            tail_ = QPainterPath(QPointF(x0 - 5, y(x0, x1) + 4))
            end = gx - 9
            q = x0 - 5
            while q < end:
                q = min(end, q + 5)
                tail_.lineTo(q, y(q, x1) + 4 - 1.5 * max(0, (q - x0) / (x1 - x0)))
            p.drawPath(tail_)
        icons.paint_wing(p, gx, y(gx, x1), 27, sun, (0 if not u else 8 + 14 * u) - (16 * (u - .9) / .1 if u > .9 else 0))
        # what the two marks mean
        big, small = T.font("metaStrong"), T.font("small", 400)
        fb, fs = QFontMetricsF(big), QFontMetricsF(small)
        flying = 0 < u < 1
        a = f"{spent(max(.1, self.total - self.down)) if flying else spent(self.total)} тишина"
        a2 = "спирам и почвам работа"
        wa = max(fb.horizontalAdvance(a), fs.horizontalAdvance(a2)) + 1
        xa = max(18.0, min(x1 + 8 - wa, w - 18 - wa))
        rows = [(xa, wa, Qt.AlignRight if xa > 18 else Qt.AlignLeft, a, a2, "sunText", "t2")]
        if x2:
            b = f"до {spent(longest(self.total))}"
            for b2 in ("ако спреш на „и…“, „после…“", "ако спреш на „и…“", "след „и…“"):
                wb = max(fb.horizontalAdvance(b), fs.horizontalAdvance(b2)) + 1
                xb = min(max(x2 - 8, xa + wa + 20), w - 18 - wb)
                if xb >= xa + wa + 16:
                    rows.append((xb, wb, Qt.AlignLeft, b, b2, "t2", "t3"))
                    break
        for x, wide, al, one, two, c1, c2 in rows:
            for text, f, c, dy in ((one, big, c1, 0), (two, small, c2, T.px(17))):
                p.setFont(f)
                p.setPen(T.c(c))
                p.drawText(QRectF(x, ground + 9 + dy, wide, T.px(17)), int(al | Qt.AlignVCenter), text)

    def _by_hand(self, p, w, x0, high, ground, sun):
        pale = QColor(sun)
        pale.setAlphaF(.7)
        path = QPainterPath(QPointF(x0 + 20, high))
        path.cubicTo(x0 + (w - x0) * .4, high - 8, x0 + (w - x0) * .7, high - 4, w - 24, high - 3)
        paint_dots(p, path, pale, 8)
        icons.paint_wing(p, x0, high, 27, sun, 2)
        p.setFont(T.font("metaStrong"))
        p.setPen(T.c("sunText"))
        cy = ground + 12 + T.px(12)
        text = "Слушам, докато натиснеш"
        tw = QFontMetricsF(p.font()).horizontalAdvance(text)
        p.drawText(QRectF(18, cy - T.px(12), tw + 2, T.px(24)), int(Qt.AlignVCenter | Qt.AlignLeft), text)
        x = paint_keys(p, split_keys(plat.TALK_KEY), 18 + tw + 9, cy, T.c("hover"), T.c("t1"))
        p.setFont(T.font("meta"))
        p.setPen(T.c("t2"))
        p.drawText(QRectF(x + 9, cy - T.px(12), w - x - 20, T.px(24)), int(Qt.AlignVCenter | Qt.AlignLeft), "пак.")


class ListenPage(Page):
    title, text = "Слушане", "Кога да спра да слушам и какво да правя след това."

    def build(self):
        self.picture = self.add(SilencePicture(self))
        self.col.addSpacing(8)
        self.stop_row = self.segments(
            "Спирай, след като замълча", "", "silence_stop",
            [("Само ръчно", 0.0), ("1 s", 1.0), ("1,5 s", 1.5), ("2,5 s", 2.5), ("4 s", 4.0), ("6 s", 6.0)],
            label=spent, then=self._silence, read=lambda: number(self.s.silence_stop))
        self.switch("Слушай пак след отговор", "8 секунди за следващото, без да натискаш нищо.", "follow_up")
        self.switch("Започвай, докато още говоря", "Действам на всяка фраза. По-бързо е, но не можеш да се поправиш.",
                    "voice_stream")
        self.select("Език", "„Само английски“ помага, ако диктуваш цели изречения на английски.", "voice_language",
                    [("Български с английски думи", "bg"), ("Само английски", "en"),
                     ("Сам познавай", "", "По-слабо, когато смесваш двата езика")], "speech")
        self.select("Изчакай, преди да пратя съобщение",
                    "Ако още диктуваш чат или имейл, пращам го чак след толкова тишина.", "send_pause",
                    [("2 s", 2.0), ("3 s", 3.0), ("4 s", 4.0), ("6 s", 6.0), ("10 s", 10.0)], label=spent,
                    read=lambda: number(self.s.send_pause) or 6.0)      # 0 in the file means 6 to who reads it

    def _silence(self, v: float):
        self.stop_row.set_desc("Не спирам сам: слушам, докато натиснеш пак." if not v else
                               f"Спреш ли по средата („и…“, „после…“), чакам до {spent(longest(v))}.")
        if v != self.picture.total or self.picture.mode == "still":
            self.picture.set_silence(v, play=v != self.picture.total)


# ---------------------------------------------------------------- their voice
class VoiceCard(QWidget):
    """Does it know their voice, and the button to teach it."""

    def __init__(self, host):
        super().__init__()
        self.known = False
        self.title = Para(role="lead")
        self.para = Para(role="meta", color="t2")
        self.button = Button("", "primary", click=lambda: host.open_voice())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 16, 66)
        top, words = QHBoxLayout(), QVBoxLayout()
        top.setSpacing(20)
        words.setSpacing(3)
        words.addWidget(self.title)
        words.addWidget(self.para)
        top.addLayout(words, 1)
        top.addWidget(self.button, 0, Qt.AlignVCenter)
        lay.addLayout(top)
        follow_theme(self)

    def set(self, known: bool, n: int):
        self.known = known
        if known:
            self.title.set("Познавам гласа ти")
            self.para.set((f"Записан от {n} {'изречение' if n == 1 else 'изречения'}. " if n else "") +
                          "Прочети още, ако бъркам думи или те пропускам.")
            self.button.set("Запиши още", "mic", "ghost")
        else:
            self.title.set("Още не познавам гласа ти")
            self.para.set("Прочети ми 4 изречения, около минута. После пропускам чуждите гласове и пиша думите ти вярно.")
            self.button.set("Настрой гласа ми", "mic", "primary")
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setClipPath(rounded(QRectF(self.rect()), 16))
        p.fillRect(self.rect(), T.c("raised"))
        paint_seat(p, self.button)
        w, y = self.width(), self.height() - 34
        sun = T.c("sun")
        end = w - 44
        if self.known:
            paint_voice(p, end - 10, y, y - 1, lambda x: murmur(x / 105) * min(1, (end - x) / 60) * .9, 0, 19, sun)
        else:
            path = QPainterPath(QPointF(66, y + 6))
            path.cubicTo(w * .3, y + 2, w * .5, y - 12, w - 40, y - 12)
            c = QColor(sun)
            c.setAlphaF(.55)
            paint_dots(p, path, c, 9)
        g = QLinearGradient(0, 0, w * .35, 0)
        c = T.c("raised")
        for at, a in ((0, 1), (.3, .75), (1, 0)):
            c.setAlphaF(a)
            g.setColorAt(at, c)
        if self.known:
            p.fillRect(QRectF(0, y - 26, w * .35, 52), g)
            icons.paint_wing(p, end, y - 5, 27, sun, 2)
        else:
            icons.paint_wing(p, 42, y + 3, 27, sun, 6)


class VoicePage(Page):
    title, text = "Моят глас", "За да чувам теб, а не телевизора."

    def build(self):
        self.card = self.add(VoiceCard(self.host))
        self.col.addSpacing(8)
        self.only = self.switch("Слушай само мен", "", "only_my_voice", "speech")
        self.words = WordsEditor(self.host, self)
        self.add(Row("Моите думи", "Имена, които да пиша вярно.", below=self.words))
        self.fixes = FixesEditor(self.host, 4, self)
        self.add(Row("Поправки", "Чуя ли едното, пиша другото.", below=self.fixes))
        self.privacy = self.add(Para(role="small", color="t3"), 14)
        self.known = None

    def load(self):
        self.known = None
        super().load()

    def focusNextPrevChild(self, on: bool) -> bool:
        """The two lists make their chips and lines as they go: put Tab back in the order the eye follows."""
        there = []
        for w in self.findChildren(QWidget):
            if w.focusPolicy() & Qt.TabFocus and w.isVisibleTo(self):
                at = w.mapTo(self, w.rect().center())
                there.append((at.y(), at.x(), w))
        rows: list[list] = []
        for y, x, w in sorted(there, key=lambda t: t[0]):
            if not rows or y - rows[-1][0][0] > 10:
                rows.append([])
            rows[-1].append((y, x, w))
        line = [w for row in rows for _, _, w in sorted(row, key=lambda t: t[1])]
        for a, b in zip(line, line[1:]):
            QWidget.setTabOrder(a, b)
        return super().focusNextPrevChild(on)

    def tick(self):
        known = voice.has_profile()
        n = sentences_read() if known else 0
        if (known, n) != self.known:        # recorded meanwhile, in the voice window
            self.known = (known, n)
            self.card.set(known, n)
            self.only.control.setEnabled(known)
            self.only.set_desc("Пропускам чужди гласове. Важи веднага." if known else
                               "Включва се, щом запиша гласа ти. Дотогава чувам всички.")
        self.privacy.set("Записите стоят само на този компютър." if self.s.speech_service == "local" else
                         "Записите стоят на този компютър. За да стане на текст, прочетеното минава през същото "
                         "разпознаване като диктовката.")


# ---------------------------------------------------------------- keys to services
class Stored(QWidget):
    """A saved key: dots and its last three characters, never the key."""

    def __init__(self, name: str):
        super().__init__()
        self.name, self.end = name, ""
        self.setMinimumWidth(100)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        follow_theme(self)

    def set(self, end: str):
        self.end = end
        self.setAccessibleName(f"Ключът за {self.name} е запазен" + (f", завършва на {end}" if end else ""))
        self.update()

    def sizeHint(self):
        return QSize(180, T.px(36))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(T.c("raised"))
        p.drawRoundedRect(QRectF(self.rect()), 10, 10)
        cy = self.height() / 2
        icons.paint(p, "key", "t3", 21, cy, 18)
        p.setFont(T.font("ui", tnum=True))
        wide = QFontMetricsF(p.font()).horizontalAdvance(self.end)
        n = max(3, min(14, int((self.width() - 38 - wide - 20) / 9)))
        p.setPen(Qt.NoPen)
        p.setBrush(T.c("t2"))
        for i in range(n):
            p.drawEllipse(QPointF(41 + i * 9, cy), 2.1, 2.1)
        p.setPen(T.c("t1"))
        p.drawText(QRectF(41 + n * 9 + 1, 0, wide + 4, self.height()), int(Qt.AlignVCenter | Qt.AlignLeft), self.end)


class KeyRow(QWidget):
    """One key: put it in, try it, change it, remove it. The key itself stays in the field only until
    it is saved; a saved one is read in a thread and only its end comes back."""
    changed = Signal()              # there is a key now, or no more

    def __init__(self, page: Page, secret: Secret, test, placeholder: str, name: str, gone: str,
                 account: Field | None = None):
        """test(key), or test(account, key): from keytest, called in a thread. gone: what happens without this key."""
        super().__init__()
        self.page, self.secret, self.test, self.gone, self.account = page, secret, test, gone, account
        self.have: bool | None = None       # None: not known yet
        self.shut = False                   # it cannot be known: the wallet stays closed
        self.env = False
        self.mode = "read"                  # read, have, edit, test (trying it), sure (really remove it?)
        self.field = Field(placeholder, secret=True, name=name)
        self.field.dots = "QLineEdit { lineedit-password-character: 8226; }"    # small ones, as in Stored
        self.field._dress()
        self.box = Stored(secret.name)
        self.note = Note()
        self.save = Button("Провери и запази", click=self._try_new)
        self.force = Button("Запази без проверка", "ghost", click=lambda: self._store(self.field.text().strip(), ""))
        self.back = Button("Откажи", "ghost", click=self.cancel)
        self.try_ = Button("Провери", click=self._try_saved)
        self.swap = Button("Смени", "ghost", click=self.edit)
        self.drop = Button("Махни", "ghost", click=self._ask_drop)
        self.yes = Button("Да, махни го", click=self._drop)
        for b, what in ((self.try_, "Провери ключа за"), (self.swap, "Смени ключа за"), (self.drop, "Махни ключа за")):
            b.setAccessibleName(f"{what} {secret.name}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.beside = False             # the account in the same line as the key
        if account is not None:
            lay.addWidget(account)
            account.returnPressed.connect(self.field.setFocus)
        row = self.row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.field, 1)
        row.addWidget(self.box, 1)
        for b in (self.save, self.force, self.try_, self.swap, self.drop, self.yes, self.back):
            b.size_px = 34
            row.addWidget(b)
        lay.addLayout(row)
        lay.addWidget(self.note)
        self.field.returnPressed.connect(self._try_new)
        self.field.textChanged.connect(self._typed)
        EscTo(self.field, self.cancel)
        self._show()
        follow_theme(self, self._fit)

    def _fit(self):
        beside = self.width() >= T.px(530)
        if self.account is None or beside == self.beside:
            return
        self.beside = beside
        if beside:
            self.layout().removeWidget(self.account)
            self.row.insertWidget(0, self.account, 1)
        else:
            self.row.removeWidget(self.account)
            self.layout().insertWidget(0, self.account)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    # -- what is shown -----------------------------------------------------
    def _show(self):
        m, busy = self.mode, self.mode == "test"
        have = bool(self.have) and m != "edit" and not (busy and self.new)
        self.box.setVisible(have)
        self.field.setVisible(not have)
        self.field.setEnabled(m != "read")
        self.field.setReadOnly(busy)        # not disabled: the keyboard stays where it is
        self.save.setVisible(not have)
        self.save.setEnabled(m == "edit" and bool(self.field.text().strip()))
        self.force.setVisible(False)
        self.back.setVisible(m == "sure" or m == "edit" and bool(self.have))
        self.try_.setVisible(have and m != "sure")
        self.try_.setEnabled(not busy)
        for b in (self.swap, self.drop):
            b.setVisible(have and m != "sure" and not self.env)
            b.setEnabled(not busy)
        self.yes.setVisible(m == "sure")

    new = False                     # a key from the field is being tried, not the saved one

    def _to(self, mode: str):
        focus = self.isAncestorOf(self.focusWidget()) if self.focusWidget() else False
        self.mode = mode
        self._show()
        if focus and mode in ("have", "sure"):
            (self.back if mode == "sure" else self.try_).setFocus()

    def _typed(self):
        self.save.setEnabled(self.mode == "edit" and bool(self.field.text().strip()))
        if self.mode == "edit":
            self.force.hide()
            self.note.set("info")

    # -- read --------------------------------------------------------------
    def load(self):
        """Look whether there is a key (the keyring can be slow to answer)."""
        if self.mode in ("read", "have") or self.mode == "edit" and not self.field.text():
            self.page.win.away(lambda: self._look(self.secret), self._looked)

    def none(self) -> str:
        """Why there is no key."""
        return f"{STORE} не се отваря" if self.shut else "няма ключ"

    def follow(self):
        """Once a second: when the wallet opens, it can be seen whether there is a key."""
        shut, self.shut = self.shut, self.secret.user in config.unread
        if shut and not self.shut:
            self.load()

    @staticmethod
    def _look(secret: Secret) -> tuple[bool, str]:
        key = secret.stored()
        return bool(key), tail(key)

    def _looked(self, out):
        if self.mode not in ("read", "have", "edit") or self.field.text():
            return
        have, end = out if isinstance(out, tuple) else (False, "")
        self.env = bool(os.environ.get(self.secret.env))
        was, self.have = self.have, have
        self.box.set(end)
        self._to("have" if have else "edit")
        if have and self.env:
            self.note.set("info", f"Идва от променливата {self.secret.env} и се сменя там.")
        if was != have:
            self.changed.emit()

    # -- put in and try ----------------------------------------------------
    def edit(self):
        self._to("edit")
        self.note.set("info")
        self.field.setFocus()

    def cancel(self) -> bool:
        """Back to the saved key. False: there is none, so Esc means the window."""
        if not self.have or self.mode not in ("edit", "sure"):
            return False
        self.mode = "have"
        self.field.empty()
        self.note.set("info")
        self._to("have")
        self.try_.setFocus()
        return True

    def _try_new(self):
        key = self.field.text().strip()
        if key and self.mode == "edit":
            self._try(key)

    def _try_saved(self):
        self._try("")

    def _try(self, new: str):
        self.new = bool(new)
        self.mode = "test"
        self._show()
        self.note.set("wait", "Проверявам…")
        secret, test, more = self.secret, self.test, ()
        if self.account is not None:
            self.account.editingFinished.emit()         # saved, and cut out of a pasted address
            more = (self.account.text(),)
        self.page.win.away(lambda: test(*more, new or secret.stored()), lambda r: self._tried(r, new))

    def _tried(self, r, new: str):
        if not shiboken6.isValid(self) or self.mode != "test":
            return
        if isinstance(r, Exception):
            r = keytest.Result(False, "other", "Проверката не стана", 0.0)
        if new and r.valid:
            self._store(new, r.message, "ok" if r.ok else "warn")
            return
        self._to("edit" if new else "have")
        self.note.set({"ok": "ok", "limit": "warn", "network": "warn"}.get(r.kind, "bad"), self._words(r, bool(new)))
        if r.kind in ("empty", "account") and self.account is not None:
            self.account.setFocus()
        elif new:
            self.force.setVisible(r.kind in ("network", "other", "access"))
            self.field.setFocus()

    def _words(self, r, new: bool) -> str:
        more = {"key": "Копирай го пак, целия." if new else "Смени го с нов.",
                "limit": "Ключът е наред, поема следващият." if self.secret.what == "speech" else "Ключът е наред.",
                "network": "Провери интернета.",
                "account": "Намира се до токена, в Workers AI."}.get(r.kind, "")
        return f"{r.message}. {more}".strip()

    def _store(self, key: str, message: str, tone: str = "ok"):
        if not key:
            return
        self.new, self.mode = True, "test"
        self._show()
        secret = self.secret
        self.page.win.away(lambda: secret.save(key), lambda where: self._stored(where, tail(key), message, tone))

    def _stored(self, where, end: str, message: str, tone: str):
        if not shiboken6.isValid(self):
            return
        if isinstance(where, Exception):
            self._to("edit")
            self.note.set("bad", "Не мога да запазя ключа.")
            return
        self.have, self.mode, self.new = True, "have", False
        self.box.set(end)
        self.field.empty()
        self._to("have")
        self.try_.setFocus()
        self.note.set(tone if message else "info", f"{message}. " if message else "Запазен, без проверка. ",
                      f"Пазя го в {STORE}." if where == "keyring" else
                      f"Пазя го във файл, който само ти четеш: {STORE} не отговаря.")
        self.changed.emit()
        self.page.host.changed(self.secret.what)

    # -- remove ------------------------------------------------------------
    def _ask_drop(self):
        self._to("sure")
        self.note.set("warn", self.gone)
        self.back.setFocus()

    def _drop(self):
        self.mode, self.new = "test", False
        self._show()
        self.page.win.away(self.secret.forget, self._dropped)

    def _dropped(self, gone):
        if gone is not True:
            self._to("have")
            self.note.set("bad", f"Ключът не се махна: {STORE} не отговаря.")
            return
        self.have = False
        self._to("edit")
        self.field.setFocus()
        self.note.set("info", "Махнах го от този компютър.")
        self.changed.emit()
        self.page.host.changed(self.secret.what)


# ---------------------------------------------------------------- recognition
class Step(QWidget):
    """One service on the way from voice to text: its point on the line, its name, how it is."""
    X = 9

    def __init__(self, name: str, text: str, last: bool = False):
        super().__init__()
        self.dot, self.solid, self.up, self.last = "off", False, None, last     # up: how the line comes in (None: it starts)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(34, 6, 0, 18 if not last else 6)
        self.lay.setSpacing(0)
        self.head = QHBoxLayout()
        self.head.setSpacing(10)
        self.name = Line(name, "strong")
        self.state = Line("", "meta", "t3")
        self.head.addWidget(self.name)
        self.head.addWidget(self.state, 1)
        self.para = Para(text, role="meta", color="t2")
        words = QVBoxLayout()
        words.setSpacing(1)
        words.addLayout(self.head)
        words.addWidget(self.para)
        self.side = QHBoxLayout()
        self.side.setSpacing(16)
        self.side.addLayout(words, 1)
        self.lay.addLayout(self.side)
        self.fade = QGraphicsOpacityEffect(self)
        self.fade.setOpacity(.5)
        self.fade.setEnabled(False)
        self.setGraphicsEffect(self.fade)
        follow_theme(self)

    def set(self, dot: str, state: str, tone: str, solid: bool, up: bool | None):
        """dot: now (it is the one in use), ok, warn, off. solid: the way goes on; up: from the one above."""
        self.dot, self.solid, self.up = dot, solid, up
        self.state.set(state, tone)
        self.setAccessibleName(f"{self.name.text()}: {state}")
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        y = self.name.mapTo(self, self.name.rect().center()).y() + .5
        air = T.c("air")
        for a, b, solid in ((0, y - 11, self.up), (y + 11, self.height(), None if self.last else self.solid)):
            if solid is None:
                continue
            p.setPen(QPen(air, 2) if solid else QPen(T.c("t3"), 1.6, Qt.CustomDashLine, Qt.RoundCap))
            if not solid:
                pen = p.pen()
                pen.setDashPattern([.1, 3.6])
                p.setPen(pen)
            p.drawLine(QPointF(self.X, a), QPointF(self.X, b))
        if self.dot == "now":
            icons.paint_wing(p, self.X + 1, y, 23, air, 4)
        elif self.dot == "ok":
            p.setPen(Qt.NoPen)
            p.setBrush(air)
            p.drawEllipse(QPointF(self.X, y), 4.4, 4.4)
        else:
            p.setPen(QPen(T.c("warn" if self.dot == "warn" else "t3"), 1.8))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(self.X, y), 4.2, 4.2)


class SpeechPage(Page):
    title, text = "Разпознаване", "Кой превръща гласа ти в текст. Ако единият не може, поема следващият."

    def build(self):
        self.cloud = ChoiceCard("В облака", "Най-точно за български. Гласът ти отива в Groq, а при нужда в Cloudflare.",
                                "cloud", click=lambda: self._where("groq"))
        self.local = ChoiceCard("Само тук", "Нищо не напуска компютъра. По\u2011бавно и с повече грешки.", "computer",
                                click=lambda: self._where("local"))
        self.add(Cards(self.cloud, self.local))
        self.col.addSpacing(20)

        self.groq = Step("Groq", "Чува най-добре. Безплатно до около 200 фрази на ден.")
        self.groq_key = KeyRow(self, GROQ, lambda k: keytest.groq(k, self.s.groq_model), "gsk_…", "Ключ за Groq",
                               "Без него бъркам повече. Да го махна ли?")
        self.groq_link = Button("Вземи ключ", "ghost", "out", click=lambda: browse(GROQ_KEYS))
        self.groq_model = Select([("Най-точен (large-v3)", "whisper-large-v3"),
                                  ("По-бърз (turbo)", "whisper-large-v3-turbo")],
                                 self.s.groq_model, "Модел в Groq", lambda v: self.put("groq_model", v, "speech"))

        self.cf = Step("Cloudflare", "Поема след лимита на Groq. Около 3 часа реч на ден, безплатно.")
        self.account = Field("Account ID", name="Account ID в Cloudflare")
        self.account.editingFinished.connect(self._account)
        self.cf_key = KeyRow(self, CLOUDFLARE, keytest.cloudflare, "Токен за Workers AI", "Токен за Workers AI в Cloudflare",
                             "Без него след лимита на Groq разпознавам тук. Да го махна ли?", self.account)
        self.cf_link = Button("Вземи ключ", "ghost", "out", click=lambda: browse(CLOUDFLARE_KEYS))
        self.cf_link.setAccessibleName("Вземи ключ за Cloudflare")
        self.cf_link.setToolTip("В Cloudflare: AI → Workers AI → Use REST API. Там са и Account ID, и токенът.")
        self.groq_link.setAccessibleName("Вземи ключ за Groq")

        self.here = Step("Този компютър", "Работи и без интернет. Моделът се сваля веднъж.", last=True)
        sizes = [("Най-малък (tiny), 75 MB", "tiny"), ("Малък (base), 145 MB", "base"),
                 ("Среден (small), 480 MB", "small", "Препоръчан"),
                 ("Голям (medium), 1,5 GB", "medium", "По-точен, но бавен без силен процесор")]
        self.whisper = Select(sizes, self.s.whisper_model, "Модел на този компютър",
                              lambda v: self.put("whisper_model", v, "speech") and self.tick())

        for step, body, side in ((self.groq, self.groq_key, (self.groq_link, self.groq_model)),
                                 (self.cf, self.cf_key, (self.cf_link,)), (self.here, None, (self.whisper,))):
            for w in side:
                step.side.addWidget(w, 0, Qt.AlignTop)
            if body:
                step.lay.addSpacing(10)
                step.lay.addWidget(body)
            self.add(step)
        for k in (self.groq_key, self.cf_key):
            k.changed.connect(self.tick)
        self.add(Para(f"Ключовете стоят в {STORE}, не в настройките.", role="small", color="t3"), 14)

    def load(self):
        s = self.s
        self.groq_model.set_options(with_own(self.groq_model.options, s.groq_model), s.groq_model)
        self.whisper.set_options(with_own(self.whisper.options, s.whisper_model), s.whisper_model)
        if not self.account.hasFocus():
            self._account_text(s.cloudflare_account)
        self.groq_key.load()
        self.cf_key.load()
        super().load()

    def _where(self, v: str):
        self.put("speech_service", v, "speech")
        self.tick()

    def _account(self):
        """Saved when they leave the field; empty takes it away."""
        a = keytest.account_id(self.account.text())
        self._account_text(a)
        if self.put("cloudflare_account", a, "speech"):
            self.tick()

    def _account_text(self, a: str):
        self.account.setText(a)
        self.account.setCursorPosition(0)           # show how it begins, not how it ends

    def tick(self):
        """What each of the three does now. The one in use has the wing."""
        super().tick()
        s, lis = self.s, self.host.listener
        self.groq_key.follow()
        self.cf_key.follow()
        cloud = s.speech_service != "local"
        self.local.setChecked(not cloud)
        self.cloud.setChecked(cloud)
        engine = _engine(lis)
        error = (getattr(lis, "cloud_error", "") or "").lower()
        limit = "groq лимитът" in error
        g, c = self.groq_key.have, self.cf_key.have and bool(s.cloudflare_account)
        first = "groq" if g and not limit else "cloudflare" if c else "local"
        now = engine.split("/")[0].split(":")[0] if cloud and engine else first if cloud else "local"
        if now == "groq" and not g or now == "cloudflare" and not c:
            now = first                     # the listener is being built again
        self.groq_link.setVisible(g is False)
        self.groq_model.setVisible(bool(g))
        self.cf_link.setVisible(self.cf_key.have is False or not s.cloudflare_account)
        for step in (self.groq, self.cf):
            step.fade.setEnabled(not cloud)
        if g is None:
            self.groq.set("off", "гледам за ключ…", "t3", True, None)
        elif not g:
            self.groq.set("warn" if cloud else "off", self.groq_key.none(), "warn" if cloud else "t3", False, None)
        elif limit and cloud:
            self.groq.set("warn", "лимитът свърши за момента", "warn", bool(c), None)
        else:
            self.groq.set("now" if now == "groq" and cloud else "ok", _state(now == "groq", cloud),
                          _tone(now == "groq", cloud), bool(c) and cloud, None)
        if self.cf_key.have is None:
            self.cf.set("off", "", "t3", True, bool(g) and cloud)
        elif not c:
            missing = self.cf_key.none() if not self.cf_key.have else "липсва Account ID"
            self.cf.set("warn" if cloud else "off", missing, "warn" if cloud else "t3", False, False)
        else:
            self.cf.set("now" if now == "cloudflare" and cloud else "ok",
                        _state(now == "cloudflare", cloud, "готов да поеме"),
                        _tone(now == "cloudflare", cloud), cloud, bool(g) and cloud)
        ready = getattr(lis, "_model", None) is not None and str(getattr(lis, "model_size", "")) == s.whisper_model
        if ready:
            state = "разпознава сега" if now == "local" else "готов да поеме"
        else:
            here, lock = checks.have_model(s.whisper_model), getattr(lis, "_model_lock", None)
            if lock is None or lock.locked():
                state = "зарежда се…" if here else "сваля се…"
            else:
                state = "ще се зареди при нужда" if here else "не е свален"
        self.here.set("now" if now == "local" else "ok", state, "ok" if ready and now == "local" else "t3", False,
                      bool(c) and cloud)


def _engine(listener) -> str:
    try:
        return str(listener.engine_now() or "")
    except Exception:               # it is being built again
        return ""


def _state(now: bool, cloud: bool, idle: str = "ключът е запазен") -> str:
    return "изключено" if not cloud else "разпознава сега" if now else idle


def _tone(now: bool, cloud: bool) -> str:
    return "ok" if now and cloud else "t3"


# ---------------------------------------------------------------- thinking
class ModelPicker(QWidget):
    """A list of models whose last choice opens a field for any other name."""
    changed = Signal(str)

    def __init__(self, name: str, empty: str = ""):
        """empty: what an empty name means (the plan's own); without it an empty name is not taken."""
        super().__init__()
        self.empty = empty
        self.options: list[tuple] = []
        self.list = Select([], "", name, self._chosen)
        self.field = Field("Име на модела", name=f"{name}: друго име", height=34)
        self.field.setMinimumWidth(190)
        self.field.setToolTip("Enter запазва, Esc отказва")
        self.ok = Button("Готово", size=34, click=self.commit)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        for w in (self.list, self.field, self.ok):
            lay.addWidget(w)
        self.setAccessibleName(name)
        self.field.editingFinished.connect(self.commit)
        EscTo(self.field, self.cancel)
        self._typing(False)

    def _typing(self, on: bool):
        self.list.setVisible(not on)
        self.field.setVisible(on)
        self.ok.setVisible(on)
        self.updateGeometry()

    def set(self, options: list[tuple], value: str):
        """Other models (another way to reach Claude), or another choice."""
        self.options = options
        if self.field.isHidden():
            self.list.set_options([*with_own(options, value), ("Друг…", OTHER, "Напиши името му")])
            self.list.set_value(value)

    def _chosen(self, v):
        if v is not OTHER:
            self.now = v
            self.changed.emit(v)
            return
        self.list.set_value(self.now)
        self._typing(True)
        self.field.setText("" if any(o[1] == self.now for o in self.options) else self.now)
        self.field.setFocus()

    now = ""

    def show_value(self, options: list[tuple], value: str):
        self.now = value
        self.set(options, value)

    def commit(self):
        if self.field.isHidden():
            return
        v = self.field.text().strip()
        focus = self.field.hasFocus() or self.ok.hasFocus()
        self._typing(False)
        if v and v != self.now:
            self.now = v
            self.changed.emit(v)
        self.set(self.options, self.now)
        if focus:
            self.list.setFocus()

    def cancel(self) -> bool:
        if self.field.isHidden():
            return False
        self.field.clear()
        self.commit()
        return True


EFFORT = {"low": "Леко", "medium": "Средно", "high": "Силно", "xhigh": "Много", "max": "Докрай"}


class ThinkPage(Page):
    title, text = "Мислене", "Кой Claude работи за теб и колко да се старае."
    agents = True
    PLAN = [("Избраният в плана ти", ""), ("Opus", "opus", "Най-умният"), ("Sonnet", "sonnet", "По-бърз, харчи по-малко"),
            ("Haiku", "haiku", "Най-бързият")]
    API = [("Opus 5.5", "claude-opus-5-5", "claude-opus-5-5, най-умният"),
           ("Sonnet 5.5", "claude-sonnet-5-5", "claude-sonnet-5-5, по-бърз и по-евтин"),
           ("Haiku 5.5", "claude-haiku-5-5", "claude-haiku-5-5, най-бързият")]

    def build(self):
        self.plan = ChoiceCard("Claude абонамент", "През Claude Code. Лимитът е общ с claude.ai.", "bubble",
                               click=lambda: self._backend("subscription"))
        self.api = ChoiceCard("API ключ", "Плащаш, колкото ползваш, от кредита си в Anthropic.", "key",
                              click=lambda: self._backend("api"))
        self.add(Cards(self.plan, self.api))
        self.login = self.add(Strip(), 12)
        self.asked = ""                 # "term": a terminal was opened for the login; "copied": there is none
        self.was_api = None
        self.there = self.logged = True     # Claude Code is installed; they are logged in (looked up in a thread)
        self.looking, self.beats = False, 0
        self.key = KeyRow(self, ANTHROPIC, keytest.anthropic, "sk-ant-…", "Ключ за Anthropic",
                          "Без него с API ключ няма да мога да мисля. Да го махна ли?")
        self.key.changed.connect(self.tick)
        link = Button("Вземи ключ", "ghost", "out", click=lambda: browse(ANTHROPIC_KEYS))
        link.setAccessibleName("Вземи ключ за Anthropic")
        self.key_row = self.add(Row("Ключ за Anthropic", f"Стои в {STORE}. Кредит се зарежда в Anthropic, раздел Billing.",
                                    link, self.key), 8)
        self.col.addSpacing(8)
        self.model = ModelPicker("Модел")
        self.model.changed.connect(self._model)
        self.add(FitRow("Модел", "Остави го така, ако не знаеш кой да избереш.", self.model))
        self.mode_row = self.segments("Колко да мисля", "", "think_mode",
                                      [("Сам преценявай", "auto"), ("Бързо", "quick"), ("Задълбочено", "deep")], "agents",
                                      then=self._mode)
        self.segments("Усилие за кратки команди", "„натисни Save“, „отвори таба с ChatGPT“", "effort",
                      self._efforts("low", "medium", "high"), "agents", lambda v: EFFORT.get(v, str(v)))
        self.segments("Усилие за задачи", "„провери…“, „намери…“, „попълни…“", "deep_effort",
                      self._efforts("medium", "high", "xhigh", "max"), "agents", lambda v: EFFORT.get(v, str(v)))
        self.add(Para("Повече усилие е по-бавно и харчи повече от лимита. Готовите команди, като „отвори Gmail“ "
                      "и „нов таб“, стават веднага и без Claude.", role="meta", color="t3"), 12)

    @staticmethod
    def _efforts(*names) -> list[tuple]:
        return [(EFFORT[n], n, n) for n in names]

    def load(self):
        self.key.load()
        self.beats = 0
        super().load()
        self._models()

    def _models(self):
        api = self.was_api = self.s.effective_backend() == "api"
        self.model.show_value(self.API if api else self.PLAN, self.s.model if api else self.s.code_model)

    def _model(self, v: str):
        self.put("model" if self.s.effective_backend() == "api" else "code_model", v, "agents")

    def _mode(self, v: str):
        self.mode_row.set_desc({"quick": "Винаги бързо, и за дългите задачи.",
                                "deep": "Винаги задълбочено, и за кратките команди."}.get(
            v, "Сам преценявам: кратките команди бързо, задачите с цел задълбочено."))

    def _backend(self, v: str):
        # Chosen by itself until now: remember it, but there is nothing to restart.
        self.put("backend", v, "" if self.s.effective_backend() == v else "agents")
        self._models()
        self.tick()

    def tick(self):
        super().tick()
        api = self.s.effective_backend() == "api"
        (self.api if api else self.plan).setChecked(True)
        if api != self.was_api:                 # they signed in somewhere else
            self._models()
        self.key.follow()
        k, none = self.key.have, self.key.none()
        self.api.set_state("" if k is None else "Ключът е запазен" if k else none[0].upper() + none[1:],
                           "ok" if k else "warn" if api else "t3")
        self.key_row.setVisible(api)
        self._show_login()
        self.beats += 1
        if not self.looking and (self.asked or self.beats % 5 == 1):
            self.looking = True             # on a Mac it asks the keychain, which can take a while
            self.win.away(lambda: (claude_code.claude_path() is not None, claude_code.logged_in()), self._looked)

    def _looked(self, out):
        self.looking = False
        if isinstance(out, tuple):
            self.there, self.logged = out
            self._show_login()

    def _show_login(self):
        there, logged, api = self.there, self.logged, self.s.effective_backend() == "api"
        self.plan.set_state("Влязъл си" if logged else "Не си влязъл" if there else "Claude Code го няма",
                            "ok" if logged else "warn")
        self.login.setVisible(not api and not logged)
        if api or logged:
            self.asked = ""
        elif not there:
            self.login.set("Claude Code го няма на този компютър. Без него стават само готовите команди.",
                           "Как се инсталира",
                           lambda: checks.go(self.host, "install"))
        elif self.asked == "copied":
            self.login.set("Не намерих терминал. Копирах командата „claude auth login“: пусни я и влез.", "Пак", self._login)
        elif self.asked:
            self.login.set("Отворих терминал. Влез там с акаунта си, тук ще се обнови само.", "Пак", self._login)
        else:
            self.login.set("Влез веднъж с акаунта си в Claude. Без него стават само готовите команди.", "Влез", self._login)

    def _login(self):
        self.asked = "term" if checks.go(self.host, "login") else "copied"
        if self.asked == "copied":
            QGuiApplication.clipboard().setText("claude auth login")
        self.tick()


# ---------------------------------------------------------------- answers and consent
class WorkPicture(QWidget):
    """How the bar looks while it works, with these two switches."""
    TASK, STEPS = "Търся влак до Пловдив", ("Отварям bdz.bg", "Чета часовете за утре")

    def __init__(self):
        super().__init__()
        self.steps, self.small = True, True
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        follow_theme(self, self._dress)
        self._dress()

    def _dress(self):
        self.setFixedHeight(40 + self._tall(True))
        self.update()

    def set(self, steps: bool, small: bool):
        self.steps, self.small = steps, small
        self.setAccessibleName(("Стъпките се виждат" if steps else "Стъпките са скрити")
                               + (", след 30 s лентата се смалява" if small else ""))
        self.update()

    @staticmethod
    def _tall(steps: bool) -> int:
        return 12 + T.px(18) + 28 + (2 * T.px(22) + 8 if steps else 0)

    def _card(self, p, r: QRectF, radius: float):
        p.setPen(QPen(T.c("edge"), 1))
        p.setBrush(T.c("card"))
        p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), radius, radius)

    def _text(self, p, text, x, y, w, h, role, color, weight=None, align=Qt.AlignLeft):
        p.setFont(T.font(role, weight))
        p.setPen(T.c(color))
        p.drawText(QRectF(x, y, w, h), int(align | Qt.AlignVCenter), p.fontMetrics().elidedText(text, Qt.ElideRight, int(w)))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h, air = self.width(), self.height(), T.c("air")
        p.setPen(Qt.NoPen)
        p.setBrush(T.c("raised"))
        p.drawRoundedRect(QRectF(self.rect()), 16, 16)
        tall = self._tall(self.steps)
        r = QRectF(20, (h - tall) / 2, w * .54 if self.small else w - 40, tall)
        self._card(p, r, 13)
        self._text(p, self.TASK, r.left() + 16, r.top() + 11, r.width() - 80, T.px(18), "meta", "t1", 600)
        self._text(p, "0:24", r.right() - 62, r.top() + 11, 48, T.px(18), "time", "t3", None, Qt.AlignRight)
        y = round(r.top() + 11 + T.px(18) + 13) + .5
        x1 = r.left() + r.width() * .64
        p.setPen(QPen(T.c("hair"), 1))
        p.drawLine(QPointF(x1 + 14, y), QPointF(r.right() - 1, y))
        if self.steps:          # the line turns down and becomes the list of steps
            x, low = r.left() + 22, r.bottom() - 8 - T.px(11)
            path = QPainterPath(QPointF(x1 - 8, y))
            path.lineTo(x + 10, y)
            path.quadTo(x, y, x, y + 10)
            path.lineTo(x, low)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(air, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(path)
            for i, t in enumerate(self.STEPS):
                cy = low - (1 - i) * T.px(22)
                p.setPen(QPen(T.c("card"), 1.5))
                p.setBrush(air)
                p.drawEllipse(QPointF(x, cy), 3.8, 3.8)
                self._text(p, t, x + 16, cy - T.px(11), r.width() - 54, T.px(22), "small", "t2", 400)
        else:
            p.setPen(QPen(air, 2, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(r.left() + 16, y), QPointF(x1 - 8, y))
            for k in (.3, .62):
                p.setPen(QPen(T.c("card"), 1.5))
                p.setBrush(air)
                p.drawEllipse(QPointF(r.left() + 16 + (x1 - r.left() - 24) * k, y), 3.8, 3.8)
        icons.paint_wing(p, x1, y - 1, 21, air, 14)
        if not self.small:
            return
        c = QRectF(r.right() + 52, h / 2 - T.px(17), w - 20 - r.right() - 52, T.px(34))
        self._card(p, c, T.px(17))
        icons.paint_wing(p, c.left() + 21, c.center().y(), 19, air, 10)
        self._text(p, self.TASK, c.left() + 36, c.top(), c.width() - 66, c.height(), "small", "t1", 600)
        icons.paint(p, "stop", "t2", c.right() - 18, c.center().y(), 14)
        a = r.right() + 10
        path = QPainterPath(QPointF(a, h / 2))
        path.lineTo(c.left() - 16, h / 2)
        paint_dots(p, path, T.c("t3"), 6, 1)
        icons.paint(p, "right", "t3", c.left() - 13, h / 2 + .5, 16)
        self._text(p, "след 30 s", c.left(), c.top() - T.px(22), c.width(), T.px(18), "small", "t3", 400, Qt.AlignHCenter)


class ReplyPage(Page):
    title, text = "Отговори", "Какво показвам, докато работя и след като свърша."

    def build(self):
        self.hide_row = self.segments("Скривай отговора", "", "reply_hide",
                                      [("Никога", 0.0), ("30 s", 30.0), ("1 мин", 60.0), ("2 мин", 120.0)],
                                      label=spent, then=self._hide, read=lambda: number(self.s.reply_hide))
        self.switch("Отговаряй и на глас", "Докато чета, микрофонът чака.", "speak_replies")
        self.add(Group("Докато работя"))
        self.picture = self.add(WorkPicture(), 10)
        self.col.addSpacing(4)
        for title, desc, name in (
                ("Показвай стъпките", "Изключено: лентата стои свита, а стъпките се отварят със стрелката.", "details_open"),
                ("Смалявай се при дълга задача", "Когато стъпките са скрити, оставям само какво правя и „Спри“. "
                 "Посочиш ли ме, пак се отварям.", "auto_shrink")):
            self.switch(title, desc, name).control.clicked.connect(lambda *_: self._draw())
        self.fresh.append(self._draw)

    def _draw(self):
        steps = bool(self.get("details_open"))
        self.picture.set(steps, bool(self.get("auto_shrink")) and not steps)       # with the steps open it stays as it is

    def _hide(self, v: float):
        self.hide_row.set_desc("Стои, докато не го затвориш. Само краткото „Готово“ си отива само." if not v else
                               "Дългите стоят повече. Всеки остава и в Историята.")


class ConsentPicture(QWidget):
    """What happens before a message goes out: a question with two ways, or straight on."""

    def __init__(self):
        super().__init__()
        self.ask = False
        self.line = AirLine(self, "flat", "raised")
        self.line.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.title = Line("", "strong", "t1", self)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        follow_theme(self, self._dress)
        self._dress()

    def _dress(self):
        self.setFixedHeight(14 + T.px(21) + 8 + 2 * T.px(32) + 12 + 18)
        self._place()
        self.update()

    def set(self, ask: bool):
        self.ask = ask
        self.title.set("Да изпратя ли „Закъснявам с 10 минути“ на Мария?" if ask else
                       "Изпратих „Закъснявам с 10 минути“ на Мария.")
        self.setAccessibleName("Първо питам: да или не" if ask else "Правя го направо")
        self._place()
        self.update()

    def _pills(self) -> list[tuple]:
        """(rect, text, fill, ink) of the two answers."""
        fm, h = T.fm("button", 600), T.px(32)
        w = max(fm.horizontalAdvance(t) for t in ("Да, изпрати", "Не, спри")) + 30
        x, y = self.width() - w - 24, 14 + T.px(21) + 8
        return [(QRectF(x, y, w, h), "Да, изпрати", "sunFill", "onSun"),
                (QRectF(x, y + h + 12, w, h), "Не, спри", "hover", "t1")]

    def _place(self):
        top = 14 + T.px(21)
        self.title.setGeometry(20, 14, self.width() - 40, T.px(21))
        a, b = (r.center().y() for r, *_ in self._pills())
        if self.ask:
            self.line.ends = (self._pills()[0][0].left() - 6, a - top, b - top)
            self.line.set_mode("fork", self.height() - top - 17)
        else:
            self.line.set_done(12, [(3.4, "read", ""), (6.2, "did", ""), (9.4, "did", "")])
            self.line.set_mode("flat", self.height() - top - 17)
        self.line.setGeometry(0, top, self.width(), self.line.height())

    def resizeEvent(self, e):
        self._place()
        super().resizeEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(T.c("raised"))
        p.drawRoundedRect(QRectF(self.rect()), 16, 16)
        if self.ask:
            p.setFont(T.font("button", 600))
            for r, text, fill, ink in self._pills():
                p.setPen(Qt.NoPen)
                p.setBrush(T.c(fill))
                p.drawRoundedRect(r, 10, 10)
                p.setPen(T.c(ink))
                p.drawText(r, Qt.AlignCenter, text)


class Item(QWidget):
    """An icon and a line of text."""

    def __init__(self, icon: str, text: str):
        super().__init__()
        self.icon_name = icon
        lay = QHBoxLayout(self)
        lay.setContentsMargins(28, 0, 0, 0)
        lay.addWidget(Para(text, color="t1"))
        follow_theme(self)

    def paintEvent(self, _):
        icons.paint(QPainter(self), self.icon_name, "t2", 9, T.line("ui") / 2, 18)


class ConsentPage(Page):
    title, text = "Съгласие", "Кога да те питам, преди да действам."
    agents = True
    RISKY = (("send", "Съобщения, имейли и публикации"), ("bin", "Изтриване"), ("page", "Покупки и изпращане на формуляри"),
             ("close", "Затваряне на нещо незапазено"), ("settings", "Промени в настройките на компютъра"))

    def build(self):
        self.picture = self.add(ConsentPicture())
        self.col.addSpacing(8)
        self.row = self.switch("Питай, преди да изпратя, изтрия, купя или затворя", "", "confirm_risky", "agents")
        self.row.control.clicked.connect(lambda *_: self._say())
        self.fresh.append(self._say)
        what = QWidget()
        lay = QVBoxLayout(what)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(7)
        for icon, text in self.RISKY:
            lay.addWidget(Item(icon, text))
        self.add(Group("За какво става дума", what))
        self.add(Para("За чернови не питам. А „Спри“ в лентата и думата „стоп“ спират веднага всичко.",
                      role="meta", color="t3"), 16)

    def _say(self):
        ask = bool(self.s.confirm_risky)
        self.picture.set(ask)
        self.row.set_desc("Спирам и чакам да кажеш „да“, с глас или с бутона." if ask else
                          "Изключено: правя направо каквото си поискал.")


# ---------------------------------------------------------------- looks
class ThemeTile(_Press):
    """One look, shown on a small bar."""

    def __init__(self, text: str, value: str, click):
        super().__init__()
        self.value = value
        self.setText(text)
        self.setCheckable(True)
        self.setAccessibleName(text)
        pol = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setSizePolicy(pol)
        self.clicked.connect(lambda *_: click(value))

    def nextCheckState(self):
        self.setChecked(True)

    def heightForWidth(self, w: int) -> int:
        return 92 + 6 + T.px(24)

    def sizeHint(self):
        return QSize(180, self.heightForWidth(180))

    def _bar(self, p: QPainter, r: QRectF, look: dict):
        """A desk with a small bar on it, in one look."""
        c = lambda name: QColor(look[name]) if isinstance(look[name], str) else QColor(*look[name])
        p.fillRect(r, c("hover"))
        b = QRectF(self.width() * .14, 22, self.width() * .72, 48)
        p.setPen(QPen(c("edge"), 1))
        p.setBrush(c("card"))
        p.drawRoundedRect(b, 11, 11)
        p.setPen(Qt.NoPen)
        for x, y, w, name, h in ((14, 12, .34, "t1", 5), (14, 23, .22, "t3", 4)):
            p.setBrush(c(name))
            p.drawRoundedRect(QRectF(b.left() + x, b.top() + y, b.width() * w, h), h / 2, h / 2)
        y = b.bottom() - 10.5
        p.setPen(QPen(c("hair"), 1))
        p.drawLine(QPointF(b.left(), y), QPointF(b.right(), y))
        p.setPen(QPen(c("air"), 1.8))
        x = b.left() + b.width() * .62
        p.drawLine(QPointF(b.left() + 8, y), QPointF(x - 6, y))
        icons.paint_wing(p, x, y - 1, 17, c("air"), 14)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on = self.isChecked()
        on_edge = on or self.ring
        r = QRectF(4, 4, self.width() - 8, 84) if on_edge else QRectF(0, 0, self.width(), 92)
        p.save()
        p.setClipPath(rounded(r, 11 if on_edge else 14))
        if self.value == "system":
            self._bar(p, r, DARK)
            half = QPainterPath(QPointF(r.center().x() + 14, r.top()))
            for x, y in ((r.right(), r.top()), (r.right(), r.bottom()), (r.center().x() - 14, r.bottom())):
                half.lineTo(x, y)
            half.closeSubpath()
            p.setClipPath(half, Qt.IntersectClip)
            self._bar(p, r, LIGHT)
        else:
            self._bar(p, r, DARK if self.value == "dark" else LIGHT)
        p.restore()
        p.setBrush(Qt.NoBrush)
        if on_edge:
            p.setPen(QPen(T.c("air"), 2))
            p.drawRoundedRect(QRectF(1, 1, self.width() - 2, 90), 14, 14)
        elif self.underMouse():
            p.setPen(QPen(T.c("t3"), 1))
            p.drawRoundedRect(QRectF(1.5, 1.5, self.width() - 3, 89), 13.5, 13.5)
        p.setFont(T.font("button", 600 if on else 500))
        p.setPen(T.c("t1" if on or self.underMouse() else "t2"))
        p.drawText(QRectF(0, 97, self.width(), T.px(24)), Qt.AlignCenter, self.text())


class LookPage(Page):
    title, text = "Вид", "Как изглеждам и къде стоя."

    def build(self):
        self.tiles = [ThemeTile(t, v, self._theme) for t, v in
                      (("Като системата", "system"), ("Тъмна", "dark"), ("Светла", "light"))]
        self.add(Cards(*self.tiles))
        self.fresh.append(self._show_theme)
        self.col.addSpacing(8)
        self.segments("Размер на текста", "Важи за лентата и за всички прозорци.", "text_scale",
                      [("100%", 1.0), ("115%", 1.15), ("130%", 1.3)], "look", lambda v: f"{number(v) * 100:.0f}%")
        self.switch("По-малко движение", "Без летене и вълни. Състоянието пак личи по цвета и текста.", "less_motion",
                    "look")
        self.add(Group("Лентата"))
        self.switch("Подсказки, докато пишеш", "Идеи според прозореца, в който си, и последните ти заявки.", "suggestions")
        self.add(FitRow("Място", "Влачи я с мишката, където ти е удобно. Ще я помня.",
                        Button("Върни я в центъра", icon="center", size=34, click=lambda: self.host.reset_bar_position())))

    def _show_theme(self):
        next((t for t in self.tiles if t.value == self.get("theme")), self.tiles[0]).setChecked(True)

    def _theme(self, v: str):
        self.put("theme", v, "look")


# ---------------------------------------------------------------- shortcuts
class Combo(QWidget):
    """A shortcut and whether it is ours."""

    def __init__(self, label: str):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        self.state = Line("", "meta")
        self.caps = Caps(label)
        lay.addWidget(self.state)
        lay.addWidget(self.caps)
        self.setAccessibleName(label)

    def turn(self, under: bool):
        """The keys first when they stand under the text, last when they stand at the right edge."""
        self.layout().setDirection(QHBoxLayout.RightToLeft if under else QHBoxLayout.LeftToRight)

    def set(self, ok: bool, label: str):
        self.state.set("работи" if ok else "зает", "ok" if ok else "warn")
        self.caps.set_label(label)
        self.setAccessibleName(label)


def _allowed() -> bool:
    from .. import macperm
    return macperm.accessibility()


class KeysPage(Page):
    title, text = "Клавиши", "Работят навсякъде, и когато лентата е скрита."
    INSIDE = (("Enter", "Изпрати"), ("↑+↓", "Избери подсказка"), ("Tab", "Сложи подсказката в полето, за да я допълниш"),
              ("Esc", "Скрий лентата, работата продължава"))

    def build(self):
        self.lost, self.beats = False, 0         # the system settings were not found
        self.taken = Strip()
        self.taken_box = self.add(Group("", self.taken))
        self.taken_box.lay.setContentsMargins(0, 0, 0, 10)
        self.combos = {"talk": Combo(plat.TALK_KEY), "toggle": Combo(plat.TOGGLE_KEY)}
        self.add(FitRow("Говори", "Пуска микрофона. Натисни пак, за да спре веднага.", self.combos["talk"]))
        self.add(FitRow("Пиши", "Показва лентата с поле за писане. Натисни пак, за да я скриеш.", self.combos["toggle"]))
        if not MAC:
            self.add(FitRow("Други клавиши", "Системни настройки → Клавишни комбинации → Airglide. "
                            "Смениш ли ги там, важат твоите.",
                            Button("Смени ги", icon="out", size=34, click=self._change)))
        inside = QWidget()
        lay = QVBoxLayout(inside)
        lay.setContentsMargins(0, 8, 0, 4)
        lay.setSpacing(4)
        widest = 0
        rows = [(Keys(k), t) for k, t in self.INSIDE]
        for k, t in rows:
            row = QHBoxLayout()
            row.setSpacing(16)
            slot = QHBoxLayout()
            slot.setContentsMargins(0, 0, 0, 0)
            slot.addWidget(k)
            slot.addStretch(1)
            hold = QWidget()
            hold.setLayout(slot)
            widest = max(widest, k.sizeHint().width())
            row.addWidget(hold)
            row.addWidget(Para(t, color="t1"), 1)
            lay.addLayout(row)
        self.slots, self.caps = [lay.itemAt(i).layout().itemAt(0).widget() for i in range(len(rows))], [k for k, _ in rows]
        self.add(Group("В лентата, докато пишеш", inside))
        self.add(Group("Ако забравиш"))
        self.add(FitRow("Какво мога да кажа", "Примери, които можеш да натиснеш и да пробваш.",
                        Button("Виж примерите", size=34, click=lambda: self.host.open_help())))
        self.add(FitRow("Първите стъпки", "Влизането в Claude, гласът и първата команда, отначало.",
                        Button("Покажи началото пак", size=34, click=lambda: self.host.open_welcome())))
        follow_theme(self, self._even)
        self._even()

    def _even(self):
        """The keys in one column, as wide as the widest."""
        w = max(k.sizeHint().width() for k in self.caps)
        for s in self.slots:
            s.setFixedWidth(w)

    def tick(self):
        self.beats += 1
        if self.beats % 3 == 1 and hasattr(self.host, "read_keys"):
            self.win.away(self.host.read_keys, lambda _: None)       # they may be changing them right now
        ok, keys = self.host.shortcuts_ok or {}, {"talk": plat.TALK_KEY, "toggle": plat.TOGGLE_KEY}
        for name, c in self.combos.items():
            c.set(bool(ok.get(name)), keys[name])
        if self.lost:
            return
        bad = [k for name, k in keys.items() if not ok.get(name)]
        self.taken_box.setVisible(bool(bad))
        if bad and MAC and _allowed():
            self.taken.set(checks.MAC_AGAIN)
        elif bad and MAC:
            self.taken.set("Клавишите чакат разрешение „Accessibility“ от macOS.", "Провери",
                           lambda: self.win.show_page("check"))
        elif bad:
            way = "Дотогава говори с микрофона в лентата." if ok.get("toggle") else \
                "Дотогава отваряй лентата от иконата до часовника."
            self.taken.set(f"{' и '.join(bad)} {'са заети' if len(bad) > 1 else 'е зает'} от друга програма. {way}",
                           "Избери друг", self._change)

    def _change(self):
        self.lost = not open_shortcuts()
        if self.lost:
            self.taken_box.show()
            self.taken.set("Не намерих Системни настройки. Отвори ги сам и потърси Airglide в клавишните комбинации.")


# ---------------------------------------------------------------- the check-up
class CheckHost(Page):
    """The check-up in the frame of a page."""

    def build(self):
        self.check = CheckPage(self.host, self)
        self.check.problems.connect(lambda n: self.win.nav.items["check"].set_count(n))
        self.add(self.check)


KINDS = {"listen": ListenPage, "voice": VoicePage, "speech": SpeechPage, "think": ThinkPage, "reply": ReplyPage,
         "consent": ConsentPage, "look": LookPage, "keys": KeysPage, "check": CheckHost}


class SettingsWindow(Window):
    def __init__(self, host):
        super().__init__("Airglide: настройки", "settings", (900, 680), (780, 560), host.settings)
        self.host = host
        self.away = Away(self)
        self.page = ""
        self.pages: dict[str, Page] = {}        # built when they are first opened
        self.nav = Nav()
        self.nav.picked.connect(self.show_page)
        self.stack = QStackedWidget()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.nav)
        lay.addWidget(self.stack, 1)
        self.beat = QTimer(self)
        self.beat.timeout.connect(self._tick)
        self.show_page("listen")

    def show_page(self, page: str) -> None:
        """Open one page: listen, voice, speech, think, reply, consent, look, keys, check."""
        if page not in KINDS:
            return
        old = self.pages.get(self.page)
        if old is not None and page != self.page:
            old.leave()
        new = page not in self.pages
        if new:
            self.pages[page] = KINDS[page](self)
            self.stack.addWidget(PageScroll(self.pages[page]))
        w = self.pages[page]
        if page != self.page:
            self.page = page
            area = self.stack.widget(list(self.pages).index(page))
            self.stack.setCurrentWidget(area)
            area.verticalScrollBar().setValue(0)
        self.nav.select(page)
        if page == "check" and (new or not self.isVisible()):
            w.check.start()                     # opened again on purpose: what was true then may not be now
        elif not new:
            w.tick()

    def refresh(self) -> None:
        """Settings were changed somewhere else: show them."""
        for p in self.pages.values():
            p.load()

    def _tick(self):
        self.pages[self.page].tick()

    def showEvent(self, e):
        super().showEvent(e)
        self.beat.start(1000)
        if not e.spontaneous():
            self.refresh()
            if self.focusWidget() is None:
                self.nav.items[self.page].setFocus()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.beat.stop()
        if not e.spontaneous():
            self.pages[self.page].leave()
