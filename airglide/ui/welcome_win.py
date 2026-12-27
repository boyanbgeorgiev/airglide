"""The first-run window: who I am, and the three things that make me useful, live.

At the top the sky of the app icon with the wing on its way; each step done is a point it passed.
Under it the steps: sign in to Claude, a free Groq key, the first command (on a Mac the permissions
come first). One is open at a time, the next opens by itself, and all of it can be left for later.
"""
from __future__ import annotations

import math
import re
import shutil
import subprocess
import threading
import traceback

from PySide6.QtCore import (Property, QEasingCurve, QPointF, QPropertyAnimation, QRectF, QSize, Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import (QColor, QDesktopServices, QFontMetricsF, QLinearGradient, QPainter, QPainterPath, QPen,
                           QRadialGradient)
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from .. import claude_code, config, keytest
from .. import plat
from ..plat import MAC
from . import icons
from .theme import T, mix
from .voice_win import Note, dictating
from .widgets import (Button, Copy, Dot, Field, Line, Para, Row, Scroll, Window, _Press, follow_theme, ms, split_keys)

GROQ_KEYS = "https://console.groq.com/keys"
CLAUDE_KEYS = "https://console.anthropic.com/settings/keys"
CLAUDE_CODE = "https://claude.com/claude-code"
INSTALL = "curl -fsSL https://claude.ai/install.sh | bash"
EXAMPLES = (("отвори YouTube", "bolt", "веднага"), ("15% от 240", "bolt", "веднага"),
            ("намери влак до Пловдив за утре", "loop", "с Claude"))
LOOK_MS = 2000                       # how often to see whether they signed in
SKY = ((0, "#1D3040"), (.62, "#4E7288"), (.86, "#F0A583"), (1, "#FFC7A6"))     # as in the app icon
WHITE, WARM = QColor("#FFFFFF"), QColor("#FFC7A6")
TERMINALS = (("konsole", "-e"), ("ptyxis", "--"), ("gnome-terminal", "--"), ("ghostty", "-e"), ("kitty",), ("alacritty", "-e"),
             ("foot",), ("wezterm", "start", "--"), ("kgx", "-e"), ("xfce4-terminal", "-x"), ("x-terminal-emulator", "-e"),
             ("xterm", "-e"))


# ---------------------------------------------------------------- the logic, without widgets
def open_terminal(program: str) -> bool:
    """A terminal window with this program running in it. False when there is no terminal."""
    if MAC:
        subprocess.Popen(["open", "-a", "Terminal", program])
        return True
    for name, *args in TERMINALS:
        if path := shutil.which(name):
            subprocess.Popen([path, *args, program], start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    return False


def which_claude(backend: str, logged_in: bool, api_key: bool) -> str:
    """How Claude is reached now: "subscription", "api" or "" (not at all)."""
    if backend == "api":
        return "api" if api_key else ""
    if logged_in:
        return "subscription"
    return "api" if api_key and not backend else ""


def looks_whole(key: str) -> bool:
    """A pasted Groq key that is all there: worth testing without being asked."""
    return bool(re.fullmatch(r"gsk_[A-Za-z0-9]{48,60}", (key or "").strip()))


def key_answer(result) -> tuple[str, str, bool]:
    """(tone, what to say, may it be saved all the same) for an answer of airglide.keytest."""
    kind, message = result.kind, result.message
    if kind == "limit":
        return "ok", f"Ключът е добър. {message}.", True
    if kind == "network":
        return "warn", f"{message}. Провери интернета и опитай пак.", True
    if kind == "key":
        return "bad", "Ключът не става. Копирай го пак, целия.", False
    if kind == "empty":
        return "warn", "Постави ключа в полето.", False
    return ("ok" if kind == "ok" else "warn"), f"{message}.", kind == "ok" or kind == "other"


# ---------------------------------------------------------------- the sky
class Hero(QWidget):
    """Dusk, as in the app icon: the same in dark and light, only the ground is the window's."""

    def __init__(self, steps: int, parent=None):
        super().__init__(parent)
        self.states = ["todo"] * steps
        self.title, self.text, self.warm = "", "", False
        self._at, self._to = 0.0, 0.0
        self._path: QPainterPath | None = None
        self._stops: list[float] = []
        self._anim = QPropertyAnimation(self, b"flight", self)
        self._anim.setEasingCurve(QEasingCurve.InOutCubic)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        follow_theme(self, self._dress)
        self._dress()

    def fit(self, window_height: int):
        """A third of the window, so the steps keep their room."""
        self.setFixedHeight(max(T.px(150) + 28, min(round(232 + 60 * (T.scale - 1)), int(window_height * .37))))

    def _dress(self):
        self.fit(self.window().height())
        self.update()

    def set(self, title: str, text: str):
        self.title, self.text = title, text
        self.setAccessibleName(f"{title}. {text}")
        self.update()

    def _get(self):
        return self._at

    def _set(self, v):
        self._at = v
        self.update()

    flight = Property(float, _get, _set)

    def fly(self, stop: int, states: list[str]):
        """To a stop on the way: 0.. = the steps, one more = done with all of them."""
        self.states = states
        self._route()
        to = self._stops[min(stop, len(self._stops) - 1)]
        if to != self._to:
            self._to = to
            self._anim.stop()
            if self.isVisible() and not T.calm:
                self._anim.setDuration(1500 if self._at == 0 else ms(900))
                self._anim.setStartValue(self._at)
                self._anim.setEndValue(to)
                self._anim.start()
            else:
                self._at = to
        self.update()

    def set_warm(self, on: bool):
        if on != self.warm:
            self.warm = on
            self.update()

    def showEvent(self, e):
        super().showEvent(e)
        if self._to and not e.spontaneous() and not T.calm:       # it comes in from the left, once per opening
            to, self._at, self._to = self._to, 0.0, 0.0
            self._route()
            self.fly(min(range(len(self._stops)), key=lambda i: abs(self._stops[i] - to)), self.states)

    def _route(self):
        w, h = self.width(), self.height()
        if self._path is not None and self._for == (w, h, len(self.states)):
            return
        old, at = self._stops, self._to
        p = QPainterPath(QPointF(-24, h * .80))
        p.cubicTo(w * .20, h * .90, w * .42, h * .88, w * .60, h * .64)
        p.cubicTo(w * .74, h * .455, w * .86, h * .30, w + 40, h * .16)
        self._path, self._for = p, (w, h, len(self.states))

        def percent(x):                  # the route only goes right, so halving finds it
            a, b = 0.0, 1.0
            for _ in range(22):
                m = (a + b) / 2
                a, b = (m, b) if p.pointAtPercent(m).x() < x else (a, m)
            return a
        n = len(self.states)
        self._stops = [percent(w * (.43 + .36 * i / max(1, n - 1))) for i in range(n)] + [percent(w * .915)]
        if at in old:                    # the window changed its size: stay at the same stop
            self._to = self._stops[old.index(at)]
            if self._anim.state() == QPropertyAnimation.Stopped:
                self._at = self._to
            else:
                self._anim.setEndValue(self._to)

    def resizeEvent(self, e):
        self._route()
        super().resizeEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        self._route()
        w, h = self.width(), self.height()
        self._sky(p, w, h)
        self._trail(p)
        x, tw = 40, min(w * .60, T.px(440))
        f = T.font("display")
        p.setFont(f)
        p.setPen(WHITE)
        p.drawText(QRectF(x, 34, w - 2 * x, T.line("display")), Qt.AlignVCenter | Qt.AlignLeft, self.title)
        p.setFont(T.font("body"))
        p.setPen(QColor(255, 255, 255, 217))
        p.drawText(QRectF(x, 34 + T.line("display") + 6, tw, 3 * T.line("body")), Qt.AlignTop | Qt.AlignLeft | Qt.TextWordWrap,
                   self.text)

    def _sky(self, p, w, h):
        g = QLinearGradient(0, 0, 0, h)
        for at, c in SKY:
            g.setColorAt(at, QColor(c))
        p.fillRect(self.rect(), g)
        sun = QRadialGradient(QPointF(w * .80, h * 1.0), h * .72)
        for at, a in ((0, .70), (.25, .34), (.6, .08), (1, 0)):
            sun.setColorAt(at, QColor.fromRgbF(1, .88, .76, a))
        p.fillRect(self.rect(), sun)
        p.setPen(Qt.NoPen)
        for i in range(22):              # a few stars, always the same ones
            sx, sy = (i * 0.61803 + .07) % 1, (i * i * 0.0917 + .11) % 1
            p.setBrush(QColor(255, 255, 255, int(130 * (1 - sy) * (.35 + .65 * ((i * 7) % 5) / 4))))
            p.drawEllipse(QPointF(sx * w, 6 + sy * h * .42), *(2 * [.7 + .5 * (i % 3) / 2]))
        for cx, cy, cw, ch, a in ((.70, .79, .34, 5, .20), (.86, .73, .22, 3.4, .16), (.20, .84, .30, 4, .13), (.52, .86, .26, 3, .16)):
            cloud = QLinearGradient((cx - cw / 2) * w, 0, (cx + cw / 2) * w, 0)
            for at, k in ((0, 0), (.4, a), (.7, a * .8), (1, 0)):
                cloud.setColorAt(at, QColor.fromRgbF(1, .93, .87, k))
            p.setBrush(cloud)
            p.drawEllipse(QPointF(cx * w, cy * h), cw * w / 2, ch)
        ground = T.c("win")
        for k, base, a, phase in ((.42, 15, 7.0, .4), (1, 6, 5.0, 2.2)):      # two hills that lead into the window
            c = mix(QColor(SKY[2][1]), ground, .55) if k < 1 else ground
            hill = QPainterPath(QPointF(0, h + 1))
            for i in range(41):
                hx = w * i / 40
                hill.lineTo(hx, h - base - a * math.sin(hx / w * 5.2 + phase))
            hill.lineTo(w, h + 1)
            p.setBrush(c)
            p.setPen(Qt.NoPen)
            p.drawPath(hill)

    def _trail(self, p):
        route, at = self._path, self._at
        here = route.pointAtPercent(at)
        ink = WARM if self.warm else WHITE
        p.setBrush(Qt.NoBrush)
        flown, d, n = QPainterPath(route.pointAtPercent(0)), 0.0, max(2, int(at * 90))
        for i in range(1, n + 1):
            flown.lineTo(route.pointAtPercent(at * i / n))
        g = QLinearGradient(0, 0, max(1.0, here.x()), 0)
        for k, a in ((0, .0), (.35, .35), (1, 1)):
            c = QColor(ink)
            c.setAlphaF(a)
            g.setColorAt(k, c)
        p.setPen(QPen(g, 2.4, Qt.SolidLine, Qt.FlatCap, Qt.RoundJoin))
        p.drawPath(flown)
        p.setPen(Qt.NoPen)
        d = at + .045
        while d < 1:                     # the way ahead
            p.setBrush(QColor(255, 255, 255, int(150 * (1 - .6 * (d - at) / max(.01, 1 - at)))))
            p.drawEllipse(route.pointAtPercent(d), 1.05, 1.05)
            d += .0125
        for i, state in enumerate(self.states):
            q = route.pointAtPercent(self._stops[i])
            if abs(q.x() - here.x()) < 26:
                continue                 # the wing is there
            if state == "done":
                p.setPen(Qt.NoPen)
                p.setBrush(WHITE)
                p.drawEllipse(q, 4.6, 4.6)
            else:
                p.setPen(QPen(QColor(255, 255, 255, 210), 1.8))
                p.setBrush(QColor("#46687D"))
                p.drawEllipse(q, 3.8, 3.8)
        slope = route.angleAtPercent(min(.999, at))
        slope = slope - 360 if slope > 180 else slope
        icons.paint_wing(p, here.x() + 8, here.y() - 6, 46, ink, 4 - slope * .5)


# ---------------------------------------------------------------- a step
class _Head(_Press):
    """The name of a step and how it stands. Opens it."""

    def __init__(self, step):
        super().__init__(step)
        self.step = step
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def sizeHint(self):
        return QSize(300, T.px(26) if self.step.open else T.px(34))

    minimumSizeHint = sizeHint

    def paintEvent(self, _):
        s, p = self.step, QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        if self.ring:
            self.paint_ring(p, 9)
        f = T.font("lead" if s.open else "label")
        p.setFont(f)
        hot = self.underMouse() and self.isEnabled()
        p.setPen(T.c("t1" if s.open or s.state == "done" or hot else "t2"))
        w = QFontMetricsF(f).horizontalAdvance(s.title)
        p.drawText(r.adjusted(8, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, s.title)
        if not s.open and s.fact:
            p.setFont(T.font("meta"))
            p.setPen(T.c("t3"))
            room = r.adjusted(8 + w + 12, 0, -8, 0)
            p.drawText(room, Qt.AlignVCenter | Qt.AlignLeft, p.fontMetrics().elidedText(s.fact, Qt.ElideRight, int(room.width())))


class Step(QWidget):
    """One thing to do, on the line that comes down from the sky."""
    opened = Signal(object)
    LEFT = 72

    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.name, self.title, self.fact = name, "", ""
        self.state = "todo"              # todo, done, skip
        self.open = False
        self.above = self.below = ""     # the state of the neighbours: where the line goes
        self.head = _Head(self)
        self.head.clicked.connect(lambda: self.opened.emit(self))
        self.desc = Para(role="ui", color="t2")
        self.body = QWidget()
        self.lay = QVBoxLayout(self.body)
        self.lay.setContentsMargins(8, 10, 0, 0)
        self.lay.setSpacing(10)
        inner = QVBoxLayout()
        inner.setContentsMargins(8, 2, 0, 0)
        inner.addWidget(self.desc)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(self.LEFT - 8, 4, 40, 4)
        lay.setSpacing(0)
        lay.addWidget(self.head)
        lay.addLayout(inner)
        lay.addWidget(self.body)
        follow_theme(self)
        self.set_open(False)

    def set(self, title: str, desc: str = "", fact: str = "", state: str | None = None):
        """fact: what the closed row says after the name."""
        self.title, self.fact, self.state = title, fact, state or self.state
        self.desc.set(desc)
        self.head.setAccessibleName(". ".join(x for x in (title, fact, {"done": "готово", "skip": "отложено"}.get(self.state, "")) if x))
        self._can_open()
        self.head.updateGeometry()
        self.head.update()
        self.update()

    def _can_open(self):
        can = not self.open and self.state != "done"
        self.head.setEnabled(can)
        self.head.setCursor(Qt.PointingHandCursor if can else Qt.ArrowCursor)

    def set_open(self, on: bool):
        self.open = on
        self._can_open()
        self.desc.setVisible(on)
        self.body.setVisible(on)
        self.layout().setContentsMargins(self.LEFT - 8, 10 if on else 4, 40, 14 if on else 4)
        self.head.updateGeometry()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        x, y = 48, self.head.geometry().center().y() + 1
        for a, b, on in ((0, y - 11, self.above == "done"), (y + 11, self.height(), self.state == "done")):
            if (a == 0 and not self.above) or (a and not self.below):
                continue
            p.setPen(QPen(T.c("air" if on else "hair"), 2 if on else 1.5, Qt.SolidLine, Qt.FlatCap))
            p.drawLine(QPointF(x, a), QPointF(x, b))
        if self.state == "done":
            p.setPen(Qt.NoPen)
            p.setBrush(T.c("airFill"))
            p.drawEllipse(QPointF(x, y), 10, 10)
            icons.paint(p, "check", "onAir", x, y, 16)
        elif self.open:
            p.setPen(QPen(T.c("air"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(x, y), 7, 7)
            p.setPen(Qt.NoPen)
            p.setBrush(T.c("air"))
            p.drawEllipse(QPointF(x, y), 2.8, 2.8)
        else:
            p.setPen(QPen(T.c("t3"), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(x, y), 4, 4)


class KeyCaps(QWidget):
    """The talk key as real keys; they go down while the microphone is on."""

    def __init__(self, label: str, parent=None):
        super().__init__(parent)
        self.keys, self.down = split_keys(label), False
        self.setAccessibleName(label)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        follow_theme(self)

    def press(self, on: bool):
        if on != self.down:
            self.down = on
            self.update()

    def _widths(self):
        fm = QFontMetricsF(T.font("strong"))
        return [max(T.px(44), fm.horizontalAdvance(k) + T.px(26 if k != "Space" else 64)) for k in self.keys]

    def sizeHint(self):
        return QSize(int(sum(self._widths()) + 6 * (len(self.keys) - 1) + 1), T.px(40) + 5)

    minimumSizeHint = sizeHint

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        x, h = 0.0, T.px(40)
        for k, w in zip(self.keys, self._widths()):
            p.setPen(Qt.NoPen)
            p.setBrush(T.c("raised") if T.dark else mix(T.c("hover"), QColor(0, 0, 0), .16))
            p.drawRoundedRect(QRectF(x, 5, w, h), 10, 10)
            top = QRectF(x, 3.5 if self.down else 0, w, h)
            p.setBrush(T.c("sunFill" if self.down else "seg"))
            p.drawRoundedRect(top, 10, 10)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(T.c("edge"), 1))
            p.drawRoundedRect(top.adjusted(.5, .5, -.5, -.5), 9.5, 9.5)
            p.setPen(T.c("onSun" if self.down else "t1"))
            p.setFont(T.font("strong"))
            p.drawText(top, Qt.AlignCenter, k)
            x += w + 6


def _row(*widgets, gap: int = 8) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(gap)
    for w in widgets:
        lay.addWidget(w, 1 if isinstance(w, Field) else 0)
    if not any(isinstance(w, Field) for w in widgets):
        lay.addStretch(1)
    return lay


# ---------------------------------------------------------------- the window
class WelcomeWindow(Window):
    """Shown once on a new install and again from the settings. The controller calls
    first_command_done() when something they said was carried out."""
    _seen = Signal(object)                   # what a look around found (from a thread)
    _tested = Signal(str, object, bool)      # which key, keytest's answer, was it saved

    def __init__(self, host):
        k = 1 + (T.scale - 1) / 2
        super().__init__("Airglide: начало", "welcome", (round(760 * k), round((700 if MAC else 640) * k)), (700, 560))
        self.host = host
        self.found: dict = {}                # logged_in, installed, api_key, groq_key, mac
        self.skipped: set[str] = set()
        self.spoke = False                   # the first command worked
        self.waiting = False                 # a terminal is open for the sign-in
        self.asked: str | None = None        # the step they opened themselves
        self.testing = ""                    # the key being tested: "groq" or "api"
        self.entering_api = False
        self.untested = ""                   # a key that could not be tested, to save as it is
        self._looking = False
        self._build()
        self._seen.connect(self._on_seen)
        self._tested.connect(self._on_tested)
        self.look_timer = QTimer(self)
        self.look_timer.timeout.connect(self.look)
        self.ear_timer = QTimer(self)        # are they talking to the bar now
        self.ear_timer.timeout.connect(self._ear)
        self._show()

    # ------------------------------------------------------------ building
    def _build(self):
        self.steps: dict[str, Step] = {}
        if MAC:
            self.steps["mac"] = self._mac_step()
        self.steps["claude"] = self._claude_step()
        self.steps["groq"] = self._groq_step()
        self.steps["say"] = self._say_step()
        self.hero = Hero(len(self.steps))
        inner = QWidget()
        col = QVBoxLayout(inner)
        col.setContentsMargins(0, 10, 0, 8)
        col.setSpacing(0)
        for s in self.steps.values():
            s.opened.connect(self._open_step)
            col.addWidget(s)
        self.more = QWidget()
        more = QVBoxLayout(self.more)
        more.setContentsMargins(Step.LEFT - 12, 18, 40, 0)
        more.setSpacing(2)
        head = QHBoxLayout()
        head.setContentsMargins(12, 0, 0, 6)
        head.addWidget(Para("Пробвай и това", role="metaStrong", color="t2"))
        more.addLayout(head)
        for text, icon, note in EXAMPLES:
            more.addWidget(Row(f"„{text}“", icon, note, inset=46, click=lambda *_, t=text: self.host.try_it(t)))
        col.addWidget(self.more)
        col.addStretch(1)
        self.later = Para("Можеш да започнеш и сега. Останалото те чака в Настройки.", role="meta", color="t3")
        self.voice = Button("Настрой гласа ми", "ghost", "voice", size=36, click=self.host.open_voice)
        self.help = Button("Какво мога да кажа", "ghost", "help", size=36, click=self.host.open_help)
        self.start = Button("Започвам", "quiet", size=40, click=self.close)
        foot = QHBoxLayout()
        foot.setContentsMargins(30, 10, 40, 20)
        foot.setSpacing(4)
        note = QHBoxLayout()
        note.setContentsMargins(10, 0, 0, 0)
        note.addWidget(self.later, 1, Qt.AlignVCenter)
        foot.addLayout(note, 1)
        foot.addWidget(self.voice)
        foot.addWidget(self.help)
        foot.addStretch(0)
        foot.addSpacing(16)
        foot.addWidget(self.start)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.hero)
        self.scroll = Scroll(inner)
        lay.addWidget(self.scroll, 1)
        lay.addLayout(foot)

    def _claude_step(self) -> Step:
        s = Step("claude")
        self.login = Button("Отвори терминал и влез", "primary", "terminal", size=36, click=self._login)
        self.command = Copy(INSTALL, "Копирай командата", "primary", 36)
        self.how = Button("Как се инсталира", "quiet", "out", size=36, click=lambda: self._go_to(CLAUDE_CODE))
        self.api = Button("Имам API ключ", "ghost", size=36, click=lambda: self._enter_api(True))
        self.login_note = Note(lines=1)
        self.api_field = Field("Постави ключа тук (sk-ant-…)", secret=True, name="API ключ за Claude", height=38)
        self.api_field.returnPressed.connect(lambda: self._test("api"))
        self.api_get = Button("Вземи ключ", "quiet", "out", size=38, click=lambda: self._go_to(CLAUDE_KEYS))
        self.api_ok = Button("Провери и запази", "primary", size=36, click=lambda: self._test("api"))
        self.api_no = Button("Откажи", "ghost", size=36, click=lambda: self._enter_api(False))
        self.api_note = Note(lines=1)
        self.login_box, self.api_box = QWidget(), QWidget()
        a, b = QVBoxLayout(self.login_box), QVBoxLayout(self.api_box)
        for box in (a, b):
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(6)
        a.addLayout(_row(self.login, self.command, self.how, self.api))
        a.addWidget(self.login_note)
        self.login_note.hide()
        b.addLayout(_row(self.api_field, self.api_get))
        b.addWidget(self.api_note)
        b.addSpacing(4)
        b.addLayout(_row(self.api_ok, self.api_no))
        s.lay.addWidget(self.login_box)
        s.lay.addWidget(self.api_box)
        return s

    def _groq_step(self) -> Step:
        s = Step("groq")
        self.groq_field = Field("Постави ключа тук (gsk_…)", secret=True, name="Ключ за Groq", height=38)
        self.groq_field.returnPressed.connect(lambda: self._test("groq"))
        self.groq_field.textChanged.connect(self._groq_typed)
        self.groq_get = Button("Вземи ключ", "quiet", "out", size=38, click=lambda: self._go_to(GROQ_KEYS))
        self.groq_ok = Button("Провери и запази", "primary", size=36, click=lambda: self._test("groq"))
        self.groq_no = Button("Продължи без ключ", "ghost", size=36, click=self._skip_groq)
        self.groq_note = Note(lines=1)
        s.lay.setSpacing(6)
        s.lay.addLayout(_row(self.groq_field, self.groq_get))
        s.lay.addWidget(self.groq_note)
        s.lay.addSpacing(4)
        s.lay.addLayout(_row(self.groq_ok, self.groq_no))
        return s

    def _say_step(self) -> Step:
        s = Step("say")
        self.caps = KeyCaps(plat.TALK_KEY)
        self.say = Line("и кажи „колко е часът“", "speech", "t1")
        self.talk = Button("Говори", "warm", "mic", size=36, click=self.host.talk)
        self.say_side = Line("или натисни тук", "meta", "t3")
        self.say_note = Note(lines=1)
        s.lay.addLayout(_row(self.caps, self.say, gap=14))
        s.lay.addWidget(self.say_note)
        s.lay.addSpacing(4)
        s.lay.addLayout(_row(self.talk, self.say_side, gap=12))
        return s

    def _mac_step(self) -> Step:
        s = Step("mac")
        self.perms = {}
        for key, name, why in (("accessibility", "Достъпност", "да кликам, да пиша и да чувам клавиша"),
                               ("screen", "Запис на екрана", "да виждам какво има на него"),
                               ("mic", "Микрофон", "да те чувам")):
            dot = Dot("wait")
            line = Para((name, "t1", 600), f"  {why}", role="ui", color="t2")
            button = Button("Разреши", "quiet", size=30, click=lambda *_, k=key: self._allow(k))
            button.setAccessibleName(f"Разреши: {name}")
            row = QHBoxLayout()
            row.setSpacing(10)
            row.addWidget(dot, 0, Qt.AlignVCenter)
            row.addWidget(line, 1, Qt.AlignVCenter)
            row.addWidget(button)
            holder = QWidget()                       # as high with the button as without it
            holder.setMinimumHeight(T.px(30))
            row.setContentsMargins(0, 0, 0, 0)
            holder.setLayout(row)
            s.lay.addWidget(holder)
            self.perms[key] = (dot, button)
        return s

    # ------------------------------------------------------------ what is shown
    def _states(self) -> dict[str, str]:
        f = self.found
        out = {"claude": "done" if self.claude() else "todo", "groq": "done" if f.get("groq_key") else "todo",
               "say": "done" if self.spoke else "todo"}
        if "mac" in self.steps:
            out["mac"] = "done" if f.get("mac") and all(v for v in f["mac"].values()) else "todo"
        return {k: "skip" if out[k] == "todo" and k in self.skipped else out[k] for k in self.steps}

    def claude(self) -> str:
        return which_claude(self.host.settings.backend, bool(self.found.get("logged_in")), bool(self.found.get("api_key")))

    def _show(self):
        states = self._states()
        names = list(self.steps)
        todo = [k for k in names if states[k] == "todo"]
        now = self.asked if self.asked and states[self.asked] != "done" else (todo[0] if todo and self.found else "")
        if not self.found:
            now = ""                         # the first look takes a moment: nothing opens and closes at once
        self._claude_texts(states["claude"])
        self._groq_texts(states["groq"])
        self._say_texts(states["say"])
        if "mac" in self.steps:
            self._mac_texts(states["mac"])
        moved = now != self.now
        if moved:
            self.setFocus()                  # what closes now would send the focus wandering
        for i, k in enumerate(names):
            s = self.steps[k]
            s.above = states[names[i - 1]] if i else ""
            s.below = states[names[i + 1]] if i + 1 < len(names) else ""
            if s.open != (k == now):
                s.set_open(k == now)
            s.update()
        ready = bool(self.found) and not todo
        if ready:
            self.hero.set("Готово, можем да летим", f"Натисни {plat.TALK_KEY}, когато ти потрябвам.\nС {plat.TOGGLE_KEY} "
                          "можеш и да ми пишеш.")
        else:
            self.hero.set("Здравей, аз съм Airglide", "Кажи или напиши какво да направя.\nАз го правя в твоите приложения.")
        if self.found:
            self.hero.fly(names.index(now) if now else len(names), [states[k] for k in names])
        self.later.setVisible(not ready)
        self.voice.setVisible(ready)
        self.help.setVisible(ready)
        self.more.setVisible(ready)
        self.start.set(kind="primary" if ready else "quiet")
        self.now = now
        if moved and self.found:
            {"mac": self.start, "claude": self.login if self.login.isVisibleTo(self) else self.command,
             "groq": self.groq_field, "say": self.talk}.get(now, self.start).setFocus()
            QTimer.singleShot(0, self, self._reveal)

    now = ""

    def _reveal(self):
        """The open step in sight, its name first."""
        if s := self.steps.get(self.now):
            self.scroll.ensureWidgetVisible(s, 0, 4)
            self.scroll.ensureWidgetVisible(s.head, 0, 14)

    def _claude_texts(self, state: str):
        s, how = self.steps["claude"], self.claude()
        if state == "done":
            s.set("Claude е готов", "", "ползвам твоя API ключ" if how == "api" else "влязъл си с абонамента си", "done")
            return
        here = bool(self.found.get("installed"))
        s.set("Влез в Claude", "Кратките команди стават и без него. За всичко друго мисли Claude, с твоя абонамент през Claude Code."
              if here or not self.found else
              "За по-сложните задачи ползвам Claude през Claude Code, а него още го няма тук. Пусни командата в терминал.",
              "той мисли по сложните задачи", state)
        self.login_box.setVisible(not self.entering_api)
        self.api_box.setVisible(self.entering_api)
        self.login.setVisible(here)
        if self.found.get("logged_in"):              # signed in, but an API key was chosen and it is gone
            self.login.set("Ползвай абонамента ми", "")
        self.command.setVisible(not here)
        self.how.setVisible(not here)
        if self.waiting and here:
            self.login_note.set("info", "Влез в терминала и се върни. Ще разбера сам.")
        elif not here and self.found:
            self.login_note.set("", (INSTALL, "t3"))
        elif here and self.login_note.para.text() == INSTALL:       # installed meanwhile
            self.login_note.set()
        self.login_note.setVisible(bool(self.login_note.para.text()))
        if not self.api_note.para.text():
            self.api_note.set("", "Плащаш, колкото ползваш, от кредита си в Anthropic.")
        busy = self.testing == "api"
        self.api_field.setReadOnly(busy)             # what is tested is what is saved
        self.api_ok.set("Проверявам" if busy else "Провери и запази")
        self.api_ok.setEnabled(not busy)

    def _groq_texts(self, state: str):
        s = self.steps["groq"]
        if state == "done" and self.host.settings.speech_service == "local":
            s.set("Ключът за Groq е запазен", "", "но сега разпознавам само тук, както избра", "done")
        elif state == "done":
            s.set("Чувам те точно", "", "с Groq, безплатно", "done")
        elif state == "skip" and self.asked != "groq":
            s.set("Без Groq засега", "", "разпознавам тук, с повече грешки", "skip")
        else:
            s.set("Добави безплатен ключ за Groq",
                  "С него те чувам точно на български. Без него разпознавам тук, на компютъра, с повече грешки.",
                  "за да те чувам точно", state)
        busy = self.testing == "groq"
        self.groq_field.setReadOnly(busy)
        self.groq_ok.set("Проверявам" if busy else "Запази без проверка" if self.untested else "Провери и запази")
        self.groq_ok.setEnabled(not busy)
        if not busy and not self.groq_note.para.text():
            self.groq_note.set("", "Влез с Google или с имейл, натисни Create API Key и копирай ключа. Около минута.")

    def _say_texts(self, state: str):
        s = self.steps["say"]
        if state == "done":
            s.set("Първата команда стана", "", "говори ми така, както ти идва", "done")
            return
        s.set("Кажи ми нещо", "Работи от всяко приложение. Спирам да слушам сам, когато замълчиш.", "първата команда", state)
        taken = not self.host.shortcuts_ok.get("talk", True)
        self.say_note.setVisible(taken)
        if taken:
            self.say_note.set("warn", f"{plat.TALK_KEY} е зает от друга програма. Ползвай бутона или избери друг клавиш.",
                              button="Смени го", click=lambda: self.host.open_settings("keys"))

    def _mac_texts(self, state: str):
        s, mac = self.steps["mac"], self.found.get("mac") or {}
        if state == "done":
            s.set("Виждам и мога да кликам", "", "macOS ми разреши", "done")
        else:
            s.set("Разреши ми да виждам и да кликам", "macOS пита веднъж за всяко. Включи Airglide в списъка, който се отваря.",
                  "разрешения от macOS", state)
        for k, (dot, button) in self.perms.items():
            dot.set("ok" if mac.get(k) else "wait")
            button.setVisible(not mac.get(k))

    def _open_step(self, step: Step):
        self.asked = step.name
        self.skipped.discard(step.name)
        if self.steps[step.name].state == "done":
            return
        self._show()

    # ------------------------------------------------------------ looking around
    def look(self, full: bool = False):
        """See (in a thread) whether they signed in, installed or allowed something. full: the keys too."""
        if self._looking:
            return
        self._looking = True
        threading.Thread(target=self._look, args=(full or not self.found,), daemon=True).start()

    def _look(self, full: bool):
        out = {}
        try:
            out["logged_in"], out["installed"] = claude_code.logged_in(), claude_code.claude_path() is not None
            if full:
                out["api_key"], out["groq_key"] = bool(config.get_api_key()), bool(config.get_groq_key())
            if MAC:
                from .. import macperm
                out["mac"] = {"accessibility": macperm.accessibility(), "screen": macperm.screen_recording(),
                              "mic": macperm.microphone() is not False}
                if out["mac"]["accessibility"] and not all(self.host.shortcuts_ok.values()) and hasattr(self.host, "read_keys"):
                    self.host.read_keys()            # the shortcuts were waiting for this
        except Exception:
            traceback.print_exc()
        self._tell(self._seen, out)

    def _tell(self, signal, *a):
        """From a thread: the window may be gone by now."""
        try:
            signal.emit(*a)
        except RuntimeError:
            pass

    def _on_seen(self, out: dict):
        self._looking = False
        first, before, was_in = not self.found, self.claude(), self.found.get("logged_in")
        if not first and all(self.found.get(k) == v for k, v in out.items()):
            return
        self.found = {**self.found, **out}
        if not first and self.found["logged_in"] and not was_in and not self.claude():
            self._use_plan()                         # they chose a key that is not there, and signed in now
        self._show()
        if not first and self.claude() and not before:
            self.waiting = False
            self.host.changed("agents")

    def _ear(self):
        on = self.now == "say" and dictating(self.host)
        if on != self.caps.down:
            self.caps.press(on)
            self.hero.set_warm(on)
            self.say_side.set(*(("Слушам те", "sunText") if on else ("или натисни тук", "t3")), fade=True)

    # ------------------------------------------------------------ what the buttons do
    def _go_to(self, url: str):
        QDesktopServices.openUrl(QUrl(url))

    def _use_plan(self):
        self.host.settings.backend = "subscription"
        self.host.settings.save()

    def _login(self):
        if self.found.get("logged_in"):
            self._use_plan()
            self._show()
            self.host.changed("agents")
            return
        path = claude_code.claude_path()
        if path and open_terminal(path):
            self.waiting = True
            self._show()
        else:
            self.login_note.set("warn", "Не намерих терминал. Отвори го сам и пусни „claude“.")
            self.login_note.show()

    def _enter_api(self, on: bool):
        self.entering_api = on
        self._show()
        (self.api_field if on else self.api).setFocus()

    def _groq_typed(self, text: str):
        self.untested = ""
        self._groq_texts(self.steps["groq"].state)
        if looks_whole(text) and self.testing != "groq":
            self._test("groq")                       # pasted whole: no need to ask them for a click

    def _skip_groq(self):
        self.skipped.add("groq")
        self.asked = None
        self._show()

    def _test(self, which: str):
        """Try the key with one small call, and keep it if it works."""
        field = self.groq_field if which == "groq" else self.api_field
        key = field.text().strip()
        if self.testing:
            return
        note = self.groq_note if which == "groq" else self.api_note
        if not key:
            note.set("warn", "Постави ключа в полето.")
            field.setFocus()
            return
        self.testing = which
        note.set("", "Питам Groq дали го познава." if which == "groq" else "Питам Anthropic дали го познава.")
        self._show()
        threading.Thread(target=self._test_key, args=(which, key, key == self.untested), daemon=True).start()

    def _test_key(self, which: str, key: str, as_it_is: bool):
        saved = False
        try:
            r = keytest.Result(True, "ok", "Запазен", 0.0) if as_it_is else getattr(keytest, "groq" if which == "groq" else "anthropic")(key)
            if r.kind in ("ok", "limit"):
                (config.set_groq_key if which == "groq" else config.set_api_key)(key)
                saved = True
        except Exception as e:
            traceback.print_exc()
            r = keytest.Result(False, "other", f"Ключът не се запази: {e}", 0.0)
        self._tell(self._tested, which, r, saved)

    def _on_tested(self, which: str, result, saved: bool):
        self.testing = ""
        field, note = (self.groq_field, self.groq_note) if which == "groq" else (self.api_field, self.api_note)
        tone, text, may = key_answer(result)
        note.set(tone, text)
        if not saved:
            self.untested = field.text().strip() if may and which == "groq" else ""
            self._show()
            field.setFocus()
            field.selectAll()
            return
        s = self.host.settings
        field.clear()
        self.asked = None
        if which == "groq":
            self.found["groq_key"] = True
            self.skipped.discard("groq")
            s.speech_service = "groq"
        else:
            self.found["api_key"] = True
            self.entering_api = False
            s.backend = "api"
        s.save()
        self._show()
        self.host.changed("speech" if which == "groq" else "agents")

    def _allow(self, which: str):
        from .. import macperm
        try:                                         # its own dialog the first time, the list after that
            asked = {"accessibility": macperm.accessibility, "screen": macperm.screen_recording}.get(which)
            if asked is None or not asked(prompt=True):
                macperm.open_settings(which)
        except Exception:
            traceback.print_exc()
        self.look()

    def first_command_done(self):
        """Something they said was carried out."""
        if self.spoke:
            return
        self.spoke = True
        self.asked = None
        self._ear()
        self._show()

    # ------------------------------------------------------------ opening and closing
    def showEvent(self, e):
        super().showEvent(e)
        if not e.spontaneous():
            self.look(full=True)
            self.look_timer.start(LOOK_MS)
            self.ear_timer.start(150)

    def hideEvent(self, e):
        super().hideEvent(e)
        if not e.spontaneous():
            self.look_timer.stop()
            self.ear_timer.stop()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.hero.fit(self.height())

    def closeEvent(self, e):
        if self._states().get("mac") != "todo":      # macOS closes us itself after a permission: then it goes on next time
            self.host.settings.set_ui("welcomed", True)
        super().closeEvent(e)
