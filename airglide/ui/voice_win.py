"""„Моят глас“: the person reads a few sentences, so Airglide knows their voice and their words.

The sentences are stations on a line and the wing flies from one to the next. What is read stays on
this computer: the recordings and the voice print (airglide/voice.py) made from at least four.
"""
from __future__ import annotations

import difflib
import json
import math
import re
import threading
import time
import traceback
from dataclasses import dataclass, field

from PySide6.QtCore import Property, QEasingCurve, QEvent, QPointF, QPropertyAnimation, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QLinearGradient, QPainter, QPen, QPolygonF, QTextLayout, QTextOption
from PySide6.QtWidgets import QApplication, QGridLayout, QHBoxLayout, QLineEdit, QSizePolicy, QToolTip, QVBoxLayout, QWidget

from .. import voice
from ..speech import Listener, _wav, record_phrase
from . import icons
from .airline import AirLine, breeze
from .theme import T
from .voice_parts import SHARED, FixesEditor, WordsEditor
from .widgets import (Button, Para, Rule, Scroll, SettingRow, Switch, Window, follow_theme, ms)

NEED = 4                # recordings for a voice print
GOOD = .7               # heard this alike or better: go on to the next sentence
QUIET = 1.3             # s of quiet that end a recording
LINE_ZONE = 62          # the height the line gets, whatever it shows
READ_ELSE = .4          # heard less alike than this: they read something else, nothing to learn


# ---------------------------------------------------------------- the logic, without widgets
@dataclass
class Take:
    """One read sentence."""
    pcm: bytes
    expected: str
    heard: str = ""
    share: float = -1.0                 # how much of it was heard right, 0..1; -1 = not checked
    error: str = ""                     # why it was not checked, when the service failed
    learned: dict = field(default_factory=dict)      # mistakes to correct from now on
    known: bool = False                 # it heard mistakes the fixes already correct
    at: float = field(default_factory=time.time)

    @property
    def weak(self) -> bool:
        return 0 <= self.share < GOOD


_NUM = re.compile(r"(?i)(нула|един|една|едно|два|две|три|четири|пет|шест|седем|осем|девет|десет|сто|двеста|триста|"
                  r"хиляд[аи]|\w+стотин|\w+надесет|\w+десет|(първ|втор|трет|четвърт|пет|шест|седм|осм|девет|десет|"
                  r"\w+десет)и|[\d.,:/-]*\d[\d.,:/-]*)")
_EDGE = ".,!?;:„“\"'()"


def _pieces(text: str) -> list[tuple[str, int, int]]:
    """The words with their place in the text. A number, however it is written ("четиристотин и
    двадесет", "420"), becomes one "#": Whisper writes digits, and that is not a mistake."""
    out: list[tuple[str, int, int]] = []
    glue = None                          # an „и“ after a number: part of it if a number follows
    for m in re.finditer(r"\S+", text):
        raw = m.group()
        a = m.start() + len(raw) - len(raw.lstrip(_EDGE))
        b = m.end() - (len(raw) - len(raw.rstrip(_EDGE)))
        if a >= b:
            continue
        w = text[a:b].lower().replace("ё", "е")
        number = bool(_NUM.fullmatch(w))
        if number and out and out[-1][0] == "#":
            out[-1] = ("#", out[-1][1], b)
        elif number and glue is not None:
            out[-2:] = [("#", out[-2][1], b)]
        else:
            out.append(("#" if number else w, a, b))
        glue = True if w == "и" and len(out) > 1 and out[-2][0] == "#" else None
    return out


def compare(expected: str, heard: str) -> tuple[float, list[tuple[int, int]]]:
    """How much of the sentence was heard right (0..1), and where in it the wrong words are."""
    e, h = _pieces(expected), _pieces(heard)
    if not e or not h:
        return 0.0, [(e[0][1], e[-1][2])] if e else []
    sm = difflib.SequenceMatcher(None, [x[0] for x in e], [x[0] for x in h], autojunk=False)
    wrong = [(e[i1][1], e[i2 - 1][2]) for tag, i1, i2, _, _ in sm.get_opcodes() if tag in ("replace", "delete")]
    return max(sm.ratio(), voice.accuracy(expected, heard)), wrong


def enough_at(done, at: int, n: int) -> int:
    """The station where there will be enough for a voice print, if they read on from `at`."""
    order = sorted(done) + [i for i in range(at, n) if i not in done] + [i for i in range(at) if i not in done]
    return order[NEED - 1] if len(order) >= NEED else -1


def count_words(n: int) -> str:
    return "1 изречение" if n == 1 else f"{n} изречения"


def _cut(text: str, n: int = 90) -> str:
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0].rstrip(_EDGE) + "…"


def _said(text: str) -> str:
    return _cut(text).rstrip(".")


def result_text(t: Take, before: bool = False, cloud: bool = True) -> tuple[str, tuple]:
    """(tone, spans for a Para): how a recording went. before: they already moved on to the next."""
    if t.share < 0:
        if t.error:
            return "warn", ("Записах го, но Groq не отговори и не можах да проверя текста.",)
        return "info", ("Записах го. Без Groq не мога да проверя текста.",) if not cloud else ("Записах го.",)
    if not t.heard:
        return "warn", ("Не разбрах думите. Прочети го пак, по-близо до микрофона.",)
    if t.weak:
        return "warn", (f"Чух: „{_said(t.heard)}“. Искаш ли да го прочетеш пак?",)
    if t.share > .995:
        spans = ["Предното чух дума по дума." if before else "Чух го дума по дума."]
    elif before:
        spans = [f"Предното съвпада на {t.share:.0%}."]
    else:
        spans = [f"Чух: „{_said(t.heard)}“. Съвпада на {t.share:.0%}."]
    if len(t.learned) == 1:
        (wrong, right), = t.learned.items()
        spans += [f" Чух „{wrong}“ и научих, че е ", (right, "t1", 600), "."]
    elif t.learned:
        spans.append(" Научих: ")
        for i, (wrong, right) in enumerate(t.learned.items()):
            spans += [", " if i else "", f"„{wrong}“ е ", (right, "t1", 600)]
        spans.append(".")
    elif t.known:
        spans.append(" Тези грешки вече ги поправям.")
    return "ok", tuple(spans)


def dictating(host) -> bool:
    """The bar is using the microphone now."""
    on = getattr(host, "listening", False)
    if callable(on):
        on = on()
    ear = getattr(host, "listener", None)
    return bool(on or getattr(getattr(host, "bar", None), "listening", False) or getattr(ear, "closing", None)
                or getattr(ear, "mid_phrase", False))


class Ear:
    """Follows the voice level as the recorder does, to know how long they have been quiet."""

    def __init__(self):
        self.noise: float | None = None
        self.heard = False
        self.loud_at = 0.0

    def feed(self, level: float, now: float) -> None:
        rms = level * 6000
        if self.noise is None:
            self.noise = min(rms, 600.0)
        elif rms < self.noise:
            self.noise = self.noise * .7 + rms * .3
        else:
            self.noise += (rms - self.noise) * .005
        if rms > max(self.noise * 2.5, 500):
            self.heard, self.loud_at = True, now

    def left(self, now: float) -> float:
        """Seconds until the recording ends by itself."""
        return max(0.0, QUIET - (now - self.loud_at)) if self.heard else QUIET


def raw_text(pcm: bytes, cloud, language: str, words: list[str]) -> tuple[str, str]:
    """(what the service hears, why it failed). Without fixes, with their words in the prompt, and
    without falling back to the model on this computer: its mistakes are not the ones to learn."""
    ear = Listener("small", language, cloud=cloud)
    ear.vocabulary = ", ".join(words)
    ear._local = lambda *_: ""
    return ear.transcribe(pcm), ear.cloud_error


def save_voice(takes: dict[int, Take], stage=lambda _: None) -> None:
    """The voice print and the recordings, in the files recognition reads."""
    if not voice.available():
        raise RuntimeError("липсва частта, която познава гласове. Пусни ./install.sh и опитай пак.")
    if not voice.MODEL_FILE.exists():
        stage("model")
        voice.download_model()
    stage("print")
    embed = voice.Embedder()
    voice.save_profile(voice.build_profile([embed(t.pcm) for t in takes.values()]))
    voice.SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    for i, t in takes.items():           # for checking recognition later, on their voice
        (voice.SAMPLES_DIR / f"{i:02d}.wav").write_bytes(_wav(t.pcm))
        (voice.SAMPLES_DIR / f"{i:02d}.json").write_text(json.dumps(
            {"expected": t.expected, "heard": t.heard}, ensure_ascii=False))


def why_not(e: Exception) -> str:
    if type(e).__module__.split(".")[0] in ("httpx", "httpcore"):
        return "Моделът за гласа не се свали. Провери интернета и опитай пак."
    return f"Гласът ти не се запази: {str(e).rstrip('.') or type(e).__name__}."


def saved_from() -> int:
    """How many sentences the saved voice print is from; 0 = there is none."""
    try:
        return max(1, len(json.loads(voice.PROFILE_FILE.read_text()).get("own_scores") or []))
    except (OSError, ValueError, AttributeError):
        return 0


# ---------------------------------------------------------------- the stations
class Stations(QWidget):
    """One station per sentence: read, passed, ahead, and the wing at the one now."""
    picked = Signal(int)
    EDGE = 32

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items: list[str] = []
        self.takes: dict[int, Take] = {}
        self.at, self.far = 0, 0
        self._x = 0.0                    # where the wing is, in stations
        self._hot = -1
        self.ring = False
        self._anim = QPropertyAnimation(self, b"wing", self)
        self._anim.setEasingCurve(QEasingCurve.InOutCubic)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.TabFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        follow_theme(self)

    def _get(self):
        return self._x

    def _set(self, v):
        self._x = v
        self.update()

    wing = Property(float, _get, _set)

    def set(self, items: list[str], takes: dict[int, Take], at: int, far: int):
        self.items, self.takes, self.far = items, takes, far
        if at != self.at:
            self._anim.stop()
            self._anim.setDuration(ms(380))
            self._anim.setStartValue(self._x)
            self._anim.setEndValue(float(at))
            self._anim.start()
        self.at = at
        read = "прочетено" if at in takes else "още не е прочетено"
        self.setAccessibleName(f"Изречение {at + 1} от {len(items)}, {read}")
        self.update()

    def sizeHint(self):
        return QSize(300, 34 + T.px(20))

    minimumSizeHint = sizeHint

    def _at(self, i: float) -> QPointF:
        w = self.width() - 2 * self.EDGE
        x = self.EDGE + w * i / max(1, len(self.items) - 1)
        return QPointF(x, 20 + breeze(x, 1.1, 2.0) * min(1.0, x / 60))

    def paintEvent(self, _):
        if not self.items:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        n, air, t3 = len(self.items), T.c("air"), T.c("t3")
        here = self._at(self._x)
        p.setPen(QPen(T.c("hair"), 1))
        p.drawPolyline(QPolygonF([self._at(i / 4) for i in range(int(self._x * 4) + 3, 4 * (n - 1) + 1)]
                                 + [QPointF(self.width(), self._at(n - 1).y())]))
        g = QLinearGradient(0, 0, max(1.0, here.x()), 0)
        for k, a in ((0, 0), (min(.9, self.EDGE / max(1.0, here.x())), .35), (1, 1)):
            c = QColor(air)
            c.setAlphaF(a)
            g.setColorAt(k, c)
        p.setPen(QPen(g, 2, Qt.SolidLine, Qt.FlatCap, Qt.RoundJoin))
        flown = [QPointF(x, 20 + breeze(x, 1.1, 2.0) * min(1.0, x / 60)) for x in range(0, max(1, int(here.x()) - 8), 4)]
        p.drawPolyline(QPolygonF(flown))
        for i in range(n):
            if abs(i - self._x) < .5:
                continue                 # the wing is there
            q, take, big = self._at(i), self.takes.get(i), 1.4 if i == self._hot else 1.0
            if take is not None and take.weak:
                p.setPen(QPen(T.c("win"), 5))
                p.drawEllipse(q, 3.6 * big, 3.6 * big)
                p.setPen(QPen(T.c("warn"), 1.8))
                p.setBrush(T.c("win"))
                p.drawEllipse(q, 3.6 * big, 3.6 * big)
            elif take is not None:
                p.setPen(QPen(T.c("win"), 1.5))
                p.setBrush(air)
                p.drawEllipse(q, 4 * big, 4 * big)
            elif i < self.far:           # passed without reading
                p.setPen(QPen(t3, 1.4))
                p.setBrush(T.c("win"))
                p.drawEllipse(q, 2.7 * big, 2.7 * big)
            else:
                c = QColor(t3)
                c.setAlphaF(1.0 if i == self._hot else .65)
                p.setPen(Qt.NoPen)
                p.setBrush(c)
                p.drawEllipse(q, 1.9 * big, 1.9 * big)
        if self.ring:
            p.setPen(QPen(air, 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(here.x() - 17, here.y() - 15, 34, 30), 10, 10)
        icons.paint_wing(p, here.x() + 1, here.y() - 1, 25, air, 9)
        self._labels(p, n, t3)

    def _labels(self, p, n, t3):
        f = T.font("time")
        p.setFont(f)
        fm, top, h = QFontMetricsF(f), 33, T.px(16)
        end = self._at(n - 1).x()
        i, right = enough_at(self.takes, self.at, n), 0.0
        if i >= 0:
            enough = len(self.takes) >= NEED
            q = self._at(i)
            text, c = "стига за начало", T.c("ok") if enough else t3
            w = fm.horizontalAdvance(text) + (18 if enough else 0)
            x = max(self.EDGE - 4, min(q.x() - w / 2, end + 4 - w))
            right = x + w
            p.setPen(QPen(c, 1.2))
            p.drawLine(QPointF(q.x(), q.y() + 8), QPointF(q.x(), q.y() + 12))
            if enough:
                icons.paint(p, "check", c, x + 7, top + h / 2 + 1, 14)
                x += 18
            p.setPen(c)
            p.drawText(QRectF(x, top, w, h), Qt.AlignVCenter | Qt.AlignLeft, text)
        if right < end - 24:
            p.setPen(t3)
            p.drawText(QRectF(end - 20, top, 40, h), Qt.AlignVCenter | Qt.AlignHCenter, str(n))

    # ------------------------------------------------------------ pointer and keyboard
    def _under(self, pos) -> int:
        if not self.items or pos.y() > 36:
            return -1
        i = min(range(len(self.items)), key=lambda i: abs(self._at(i).x() - pos.x()))
        return i if abs(self._at(i).x() - pos.x()) < 14 else -1

    def mouseMoveEvent(self, e):
        i = self._under(e.position())
        if i != self._hot:
            self._hot = i
            self.setCursor(Qt.PointingHandCursor if i >= 0 and self.isEnabled() else Qt.ArrowCursor)
            if i >= 0:
                t = self.takes.get(i)
                how = "" if t is None else "прочетено" if t.share < 0 else f"съвпада на {t.share:.0%}"
                QToolTip.showText(e.globalPosition().toPoint(), f"{i + 1}. {_cut(self.items[i])}" + (f"\n{how}" if how else ""), self)
            else:
                QToolTip.hideText()
            self.update()

    def leaveEvent(self, e):
        self._hot = -1
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and (i := self._under(e.position())) >= 0:
            self.picked.emit(i)

    def focusInEvent(self, e):
        self.ring = e.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason)
        self.update()

    def focusOutEvent(self, e):
        self.ring = False
        self.update()


# ---------------------------------------------------------------- the sentence
class Reader(QWidget):
    """What to read, as big as it fits, with a small line over it. Words heard wrong get a wave
    under them."""
    SIZES = (40, 34, 28, 25, 22, 19, 17)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.over, self.state, self.tone, self.text, self.sub = "", "", "ok", "", ""
        self.wrong: list[tuple[int, int]] = []
        self._k, self._from = 1.0, 0
        self._anim = QPropertyAnimation(self, b"come", self)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        follow_theme(self)

    def _get(self):
        return self._k

    def _set(self, v):
        self._k = v
        self.update()

    come = Property(float, _get, _set)

    def set(self, over: str, text: str, wrong=(), state: str = "", tone: str = "ok", sub: str = "", side: int = 1):
        """over: the small line; state: its coloured end. side: which way the new sentence comes from."""
        moved = text != self.text
        self.over, self.text, self.state, self.tone, self.sub, self.wrong = over, text, state, tone, sub, list(wrong)
        self.setAccessibleName(". ".join(x for x in (over, state, text, sub) if x))
        if moved and self.isVisible() and not T.calm:
            self._from = 18 * side
            self._anim.stop()
            self._anim.setDuration(220)
            self._anim.setStartValue(0.0)
            self._anim.setEndValue(1.0)
            self._anim.start()
        self.update()

    def minimumSizeHint(self):
        return QSize(260, T.line("meta") + 6 + 3 * T.px(26))

    sizeHint = minimumSizeHint

    def _lay(self, text: str, px: int, w: float):
        f = T.font("display")
        f.setPixelSize(T.px(px))
        lay = QTextLayout(text, f)
        opt = QTextOption()
        opt.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        lay.setTextOption(opt)
        lh, y = T.px(px * 1.3), 0.0
        lay.beginLayout()
        while (line := lay.createLine()).isValid():
            line.setLineWidth(w)
            line.setPosition(QPointF(0, y + (lh - line.height()) / 2))
            y += lh
        lay.endLayout()
        return lay, y

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        room, most = self.height(), max(28, self.width() / T.px(20))     # bigger only in a big window
        over = T.line("meta") + 8 if self.over else 0
        sub = T.line("body") + 8 if self.sub else 0
        for px in (s for s in self.SIZES if s <= most):
            lay, h = self._lay(self.text, px, min(self.width(), T.px(px * 23)))
            if h + over + sub <= room and lay.lineCount() <= (3 if px > 19 else 5):
                break
        y = max(0.0, (room - h - over - sub) * .46)
        p.setOpacity(self._k)
        if self.over:
            f = T.font("meta", tnum=True)
            p.setFont(f)
            p.setPen(T.c("t3"))
            line = QRectF(0, y, self.width(), T.line("meta"))
            p.drawText(line, Qt.AlignVCenter | Qt.AlignLeft, self.over)
            if self.state:
                x = QFontMetricsF(f).horizontalAdvance(self.over) + 12
                c = T.c(self.tone)
                icons.paint(p, "check" if self.tone == "ok" else "warn", c, x + 8, line.center().y(), 16)
                p.setPen(c)
                p.drawText(line.adjusted(x + 20, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, self.state)
        at = QPointF(self._from * (1 - self._k), y + over)
        p.setPen(T.c("t1"))
        lay.draw(p, at)
        for a, b in self.wrong:
            self._wave(p, lay, at, a, b)
        if self.sub:
            p.setFont(T.font("body"))
            p.setPen(T.c("t2"))
            p.drawText(QRectF(0, y + over + h + 8, self.width(), T.line("body")), Qt.AlignVCenter | Qt.AlignLeft, self.sub)

    def _wave(self, p, lay, at, a, b):
        p.setPen(QPen(T.c("warn"), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for i in range(lay.lineCount()):
            line = lay.lineAt(i)
            s, e = max(a, line.textStart()), min(b, line.textStart() + line.textLength())
            if s >= e:
                continue
            x0, x1 = line.cursorToX(s)[0], line.cursorToX(e)[0]
            y = at.y() + line.position().y() + line.ascent() + T.px(9)
            n = max(2, int((x1 - x0) / 2))
            p.drawPolyline(QPolygonF([QPointF(at.x() + x0 + k * 2, y + 1.5 * math.sin(k * .72)) for k in range(n)]))


# ---------------------------------------------------------------- small parts
class Note(QWidget):
    """How the last recording went: an icon, a sentence, sometimes a button. Keeps its height."""
    TOP = 5

    def __init__(self, lines: int = 2, parent=None):
        super().__init__(parent)
        self.lines, self.tone = lines, ""
        lay = QHBoxLayout(self)
        lay.setContentsMargins(24, 0, 0, 0)
        lay.setSpacing(10)
        text = QVBoxLayout()             # the first line of text is level with the button
        text.setContentsMargins(0, self.TOP, 0, 0)
        self.para = Para(role="meta", color="t2")
        self.button = Button("·", "ghost", size=28)
        self.button.hide()
        self._click = None
        self.button.clicked.connect(lambda: self._click and self._click())
        text.addWidget(self.para, 0, Qt.AlignTop)
        text.addStretch(1)
        lay.addLayout(text, 1)
        lay.addWidget(self.button, 0, Qt.AlignTop)
        self._dress()
        follow_theme(self, self._dress)

    def _dress(self):
        self.setMinimumHeight(self.TOP + self.lines * T.line("meta"))
        self.update()

    def set(self, tone: str = "", *spans, button: str = "", click=None):
        self.tone = tone
        self.layout().setContentsMargins(24 if tone else 0, 0, 0, 0)
        self.para.set(*spans)
        self.button.setVisible(bool(button))
        if button:
            self.button.set(button)
        self._click = click
        self.update()

    def paintEvent(self, _):
        name = {"ok": "check", "warn": "warn", "bad": "warn", "info": "info"}.get(self.tone)
        if name:
            icons.paint(QPainter(self), name, "t3" if self.tone == "info" else self.tone, 8, self.TOP + T.line("meta") / 2, 16)


class AskClose(QWidget):
    """Over the window, when it is closed with recordings that were not saved."""
    save = Signal()
    drop = Signal()
    stay = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.card = QWidget(self)
        lay = QVBoxLayout(self.card)
        lay.setContentsMargins(28, 24, 24, 20)
        lay.setSpacing(4)
        self.title = Para("Да запазя ли гласа ти?", role="title")
        self.text = Para("", role="ui", color="t2")
        lay.addWidget(self.title)
        lay.addWidget(self.text)
        lay.addSpacing(18)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.yes = Button("Запази и затвори", "primary", size=36, click=self.save.emit)
        row.addWidget(self.yes)
        row.addWidget(Button("Затвори без тях", "ghost", size=36, click=self.drop.emit))
        row.addStretch(1)
        row.addWidget(Button("Остани", "ghost", size=36, click=self.stay.emit))
        lay.addLayout(row)
        self.hide()
        follow_theme(self, self._place)

    def ask(self, n: int, known: int):
        self.text.set(f"Прочете {count_words(n)}, но още не съм ги използвал. " + (
            "Без тях остава отпечатъкът, който вече имам." if known else "Без тях няма да те различавам от другите гласове."))
        self.at = time.time()
        self.setAccessibleName(self.title.text() + " " + self.text.text())
        self._place()
        self.show()
        self.raise_()
        self.yes.setFocus(Qt.TabFocusReason)

    def _place(self):
        self.setGeometry(self.parentWidget().rect())
        w = min(self.width() - 48, T.px(460))
        h = self.card.layout().totalHeightForWidth(w)
        self.card.setGeometry((self.width() - w) // 2, max(12, int((self.height() - h) * .42)), w, h)

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), T.c("win", .78))
        T.paint_card(p, QRectF(self.card.geometry()), 20, self.devicePixelRatioF())


# ---------------------------------------------------------------- the window
class VoiceWindow(Window):
    """„Моят глас“. `recording` says whether it holds the microphone; `cancel()` lets it go."""
    _level = Signal(int, float)          # all of them come from the recording thread; int = which recording
    _over = Signal(int)
    _heard = Signal(int, int, object)
    _failed = Signal(int, str)
    _stage = Signal(str)
    _saved = Signal(str)

    def __init__(self, host):
        k = 1 + (T.scale - 1) / 2
        super().__init__("Airglide: моят глас", "voice", (round(920 * k), round(640 * k)), (820, 560), host.settings)
        self.host = host
        self.state = "idle"              # idle, rec (recording), check (recognising), save
        self.idx = self.far = 0
        self.takes: dict[int, Take] = {}
        self.dirty: set[int] = set()     # recorded since the last save
        self.done = False                # just saved: the "I know you" page
        self.error = ""                  # why saving failed
        self.known = 0                   # sentences in the saved voice print
        self.gen = 0                     # the recording going on; results of older ones are dropped
        self.stop_rec = threading.Event()
        self.ear = Ear()
        self.close_after = False
        self.items: list[str] = []
        self._build()
        self.poll = QTimer(self)         # the landing of the line, the size of the download
        self.poll.timeout.connect(self._tick)
        self._level.connect(self._on_level)
        self._over.connect(self._on_over)
        self._heard.connect(self._on_heard)
        self._failed.connect(self._on_failed)
        self._stage.connect(self._on_stage)
        self._saved.connect(self._on_saved)
        app = QApplication.instance()
        if app:
            app.aboutToQuit.connect(self._quit)
        follow_theme(self, self._dress)
        self._dress()
        self._new_words()
        self.note.set("", "Натисни „Запиши“ и прочети изречението на глас. Спирам сам, щом замълчиш.")

    # ------------------------------------------------------------ building
    def _build(self):
        self.body = QWidget(self)
        whole = QVBoxLayout(self)
        whole.setContentsMargins(0, 0, 0, 0)
        whole.addWidget(self.body)
        row = QHBoxLayout(self.body)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self._reading(), 1)
        row.addWidget(Rule(vertical=True))
        self.side = self._side()
        row.addWidget(self.side)
        self.ask = AskClose(self)
        self.ask.save.connect(self._save_and_close)
        self.ask.drop.connect(self._drop_and_close)
        self.ask.stay.connect(self._stay)

    def _reading(self) -> QWidget:
        q = QWidget()
        lay = QVBoxLayout(q)
        lay.setContentsMargins(0, 24, 0, 20)
        lay.setSpacing(0)

        def inset(w, stretch=0):
            box = QHBoxLayout()
            box.setContentsMargins(28, 0, 28, 0)
            box.addWidget(w)
            lay.addLayout(box, stretch)

        inset(Para("Прочети ми няколко изречения", role="title"))
        inset(Para("Така пропускам чужди гласове и пиша думите ти вярно.", role="ui", color="t2"))
        lay.addSpacing(10)
        self.stations = Stations()
        self.stations.picked.connect(self.go)
        lay.addWidget(self.stations)
        lay.addSpacing(8)
        self.reader = Reader()
        inset(self.reader, 1)
        zone = QWidget()
        zone.setFixedHeight(LINE_ZONE)
        z = QVBoxLayout(zone)
        z.setContentsMargins(0, 0, 0, 0)
        z.addStretch(1)
        self.line = AirLine(bg="win")
        self._rest()
        z.addWidget(self.line)
        lay.addWidget(zone)
        lay.addSpacing(10)
        self.back = Button("Назад", "ghost", "left", size=36, click=self._left)
        self.rec = Button("Запиши", "warm", "mic", keys="Space", size=44, click=self._main)
        self.next = Button("Прескочи", "ghost", size=36, click=lambda: self.go(self.idx + 1))
        grid = QGridLayout()
        grid.setContentsMargins(18, 0, 18, 0)
        for i, (b, side) in enumerate(((self.back, Qt.AlignLeft), (self.rec, Qt.AlignHCenter), (self.next, Qt.AlignRight))):
            grid.addWidget(b, 0, i, side | Qt.AlignVCenter)
            grid.setColumnStretch(i, 1)
        lay.addLayout(grid)
        lay.addSpacing(9)
        self.note = Note()
        inset(self.note)
        for w in (self.stations, self.back, self.rec, self.next):
            w.installEventFilter(self)   # ← and → move between the sentences, not between the buttons
        return q

    def _side(self) -> QWidget:
        q = QWidget()
        lay = QVBoxLayout(q)
        lay.setContentsMargins(0, 0, 0, 20)
        lay.setSpacing(0)
        inner = QWidget()
        col = QVBoxLayout(inner)
        col.setContentsMargins(24, 24, 20, 10)
        col.setSpacing(0)
        self.words = WordsEditor(self.host)
        self.fixes = FixesEditor(self.host, short=NEED)
        SHARED.words.connect(self._new_words)            # changed here or on the settings page
        SHARED.fixes.connect(self._count_fixes)
        self.fixes_title = Para(role="strong")
        for title, desc, w in ((Para("Моите думи", role="strong"), "Имена, които да пиша вярно.", self.words),
                               (self.fixes_title, "Каквото бъркам и как да го пиша.", self.fixes)):
            col.addWidget(title)
            col.addWidget(Para(desc, role="meta", color="t2"))
            col.addSpacing(10)
            col.addWidget(w)
            col.addSpacing(18 if w is self.words else 0)
        col.addStretch(1)
        lay.addWidget(Scroll(inner), 1)
        foot = QVBoxLayout()
        foot.setContentsMargins(24, 4, 24, 0)
        foot.setSpacing(0)
        self.only = Switch(self.host.settings.only_my_voice, "Слушай само мен", self._only_mine)
        self.only_row = SettingRow("Слушай само мен", "", self.only)
        foot.addWidget(self.only_row)
        foot.addSpacing(4)
        self.status = Para(role="meta", color="t2")
        self.save = Button("Запази гласа ми", "primary", size=40, click=self._save)
        self.save.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.privacy = Para(role="small", color="t3")
        foot.addWidget(self.status)
        foot.addSpacing(10)
        foot.addWidget(self.save)
        foot.addSpacing(12)
        foot.addWidget(self.privacy)
        lay.addWidget(_Hair())
        lay.addLayout(foot)
        return q

    def _dress(self):
        self.side.setFixedWidth(round(292 + 200 * (T.scale - 1)))
        self._count_fixes()

    # ------------------------------------------------------------ what is shown
    def _show(self, side: int = 1):
        """Everything that depends on the state."""
        n, take = len(self.items), self.takes.get(self.idx)
        idle = self.state == "idle"
        self.stations.set(self.items, self.takes, self.idx, self.far)
        self.stations.setEnabled(idle)
        if self.done:
            sub = ("Пропускам чуждите гласове, дори телевизорът да е пуснат." if self.host.settings.only_my_voice else
                   "Включи „Слушай само мен“, за да пропускам другите.")
            self.reader.set("Готово", "Вече познавам гласа ти.", sub=sub, side=side)
        else:
            wrong, state, tone = [], "", "ok"
            if take is not None:
                if take.share >= 0 and take.expected == self.items[self.idx]:
                    wrong = compare(take.expected, take.heard)[1] if take.share < .995 else []
                state = "записано" if not take.weak else "не го чух добре"
                tone = "warn" if take.weak else "ok"
            self.reader.set(f"Изречение {self.idx + 1} от {n}", self.items[self.idx], wrong, state, tone, side=side)
        rec, check = self.state == "rec", self.state == "check"
        if (check or self.state == "save") and self.focusWidget() in (self.rec, self.back, self.next, self.save):
            self.body.setFocus()             # a button that turns grey would send the focus wandering
        kind = "quiet" if self.done else "warm"
        if rec:
            self.rec.set("Готово", "check", kind)
        elif check:
            self.rec.set("Разпознавам", "", kind)
        else:
            self.rec.set("Прочети още" if self.done else "Запиши пак" if take else "Запиши", "mic", kind)
        self.rec.setEnabled(idle or rec)
        self.back.set("Откажи" if rec or check else "Назад", "close" if rec or check else "left")
        self.back.setToolTip("Esc" if rec or check else "")
        self.back.setEnabled(rec or check or idle and self.idx > 0)
        self.back.setVisible(not self.done)
        self.next.set("Напред" if take else "Прескочи")
        self.next.setEnabled(idle and self.idx < n - 1)
        self.next.setVisible(not self.done)
        self._show_foot()

    def _show_foot(self):
        n, only = len(self.takes), self.host.settings.only_my_voice
        saved = self.done and not self.dirty
        tone, text, button = "t2", "", "Запази гласа ми"
        if self.state == "save":
            button, text = "Запазвам…", "Правя отпечатък на гласа ти."
        elif self.error:
            tone, button, text = "bad", "Опитай пак", self.error
        elif saved:
            button, text = "Готово", f"Гласът ти е запазен, от {count_words(len(self.takes))}."
        elif n < NEED and self.known:
            text = f"Познавам те от {count_words(self.known)}. За нов отпечатък прочети още {NEED - n}."
        elif n < NEED:
            text = f"Още {count_words(NEED - n)} и ще те позная."
        else:
            text = f"Записани са {n}. С още съм по-точен."
        self.status.color = tone
        self.status.set(text)
        self.status._relayout()
        self.save.set(button)
        self.save.setEnabled(self.state != "save" and (saved or bool(self.error) or n >= NEED and self.state == "idle"))
        cloud = getattr(self.host.listener, "cloud", None)
        self.privacy.set("Записите остават на този компютър. " + ("Groq само ги превръща в текст." if cloud else ""))
        if self.only.isChecked() != only:
            self.only.setChecked(only)
        self.only_row.set_desc("Пропускам чужди гласове." if self.known else "Щом запазя гласа ти.")

    def _count_fixes(self):
        self.fixes_title.set("Поправки ", (str(self.fixes.count()), "t3", 400))

    def _rest(self):
        self.line.set_mode("rest", 15)   # so its hairline is where the ground of the voice line is

    def _new_words(self):
        """The last sentence is made of their words."""
        self.items = voice.sentences(self.words.words())
        self.idx = min(self.idx, len(self.items) - 1)
        self._show()

    # ------------------------------------------------------------ moving
    def go(self, i: int):
        i = max(0, min(i, len(self.items) - 1))
        if self.state != "idle" or i == self.idx and not self.done:
            return
        side = 1 if i >= self.idx else -1
        self.idx, self.far, self.done = i, max(self.far, i), False
        self._rest()
        take = self.takes.get(i)
        if take is not None:
            self._note(take)
        else:
            self.note.set()
        self._show(side)

    def _left(self):
        if self.state in ("rec", "check"):
            self.cancel()
        else:
            self.go(self.idx - 1)

    def _main(self):
        """The big button."""
        if self.state == "rec":
            self.stop_rec.set()
            self._on_over(self.gen)
        elif self.done:
            ahead = [i for i in range(len(self.items)) if i not in self.takes]
            self.done = False
            self.idx = -1                # wherever it was: go() must move
            self.go(ahead[0] if ahead else 0)
        elif self.state == "idle":
            self.record()

    def eventFilter(self, w, e):
        if e.type() == QEvent.KeyPress and e.key() in (Qt.Key_Left, Qt.Key_Right) and not e.modifiers() & ~Qt.KeypadModifier:
            if self.state == "idle" and not self.done:
                self.go(self.idx + (1 if e.key() == Qt.Key_Right else -1))
            return True
        return False

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key_Escape and self.ask.isVisible():
            self._stay()
        elif k == Qt.Key_Escape and self.state in ("rec", "check"):
            self.cancel()
        elif k == Qt.Key_Space and not e.isAutoRepeat() and self.rec.isEnabled() and not self.ask.isVisible():
            self._main()
        elif k in (Qt.Key_Left, Qt.Key_Right) and not self.ask.isVisible():
            self.eventFilter(self, e)
        else:
            super().keyPressEvent(e)

    # ------------------------------------------------------------ recording
    @property
    def recording(self) -> bool:
        return self.state == "rec"

    def record(self):
        if self.state != "idle":
            return
        if dictating(self.host):
            self.note.set("warn", "В момента слушам през лентата. Довърши диктовката и тогава запиши.")
            return
        self.state = "rec"
        self.gen += 1
        self.stop_rec = threading.Event()
        self.ear = Ear()
        self.line.set_level(0)
        self.line.set_quiet(0, 0)
        self.line.set_mode("ready")
        self.note.set("", "Слушам. ", ("Спирам сам, когато замълчиш.", "sunText", 500))
        self._show()
        self.rec.setFocus()
        self.poll.start(50)
        threading.Thread(target=self._listen, daemon=True, args=(
            self.gen, self.idx, self.items[self.idx], self.words.words(), self.host.listener.cloud,
            self.host.settings.voice_language, self.stop_rec)).start()

    def _tell(self, signal, *a):
        """From a thread: the window may be gone by now."""
        try:
            signal.emit(*a)
        except RuntimeError:
            pass

    def _listen(self, gen, i, expected, words, cloud, language, stop):
        """In a thread: record one sentence and see what is heard."""
        try:
            began = time.time()
            pcm = record_phrase(on_level=lambda v: self._tell(self._level, gen, v), quiet=QUIET, stop=stop)
            if not pcm:
                dead = time.time() - began < .8 and not stop.is_set()
                self._tell(self._failed, gen, "Микрофонът не тръгна. Може да е изключен или да го ползва друга програма."
                           if dead else "Не чух нищо. Опитай пак, по-близо до микрофона.")
                return
            self._tell(self._over, gen)
            take = Take(pcm, expected)
            if cloud is not None and gen == self.gen:
                heard, take.error = raw_text(pcm, cloud, language, words)
                if not take.error:
                    take.heard = heard
                    take.share = compare(expected, heard)[0]
                    if take.share >= READ_ELSE:
                        take.learned = voice.learn(expected, heard, words)
            self._tell(self._heard, gen, i, take)
        except Exception as e:
            traceback.print_exc()
            self._tell(self._failed, gen, f"Записът не стана: {e}")

    def _on_level(self, gen: int, v: float):
        if gen == self.gen and self.state == "rec":
            self.ear.feed(v, time.time())
            self.line.set_level(v)

    def _tick(self):
        if self.state == "rec" and dictating(self.host):
            self.cancel()                # the talk key was pressed meanwhile: that is what they want now
            self.note.set("", "Спрях записа, защото започна диктовка.")
        elif self.state == "rec" and self.ear.heard:
            left = self.ear.left(time.time())
            self.line.set_quiet(left, QUIET)
            self.line.set_mode("land" if left < QUIET - .3 else "listen")
        elif self.state == "save":
            part = voice.MODEL_FILE.with_suffix(".part")
            if self._loading and part.exists():
                self.status.set(f"Свалям модела за гласа: {part.stat().st_size / 1e6:.0f} MB. Само този път.")

    def _on_over(self, gen: int):
        """The microphone is off: now it is our turn."""
        if gen != self.gen or self.state != "rec":
            return
        self.state = "check"
        self.poll.stop()
        self.line.set_work(time.time(), [], thinking=True)
        self.line.set_mode("work")
        self.note.set()
        self._show()

    def cancel(self):
        """Forget the recording going on."""
        if self.state not in ("rec", "check"):
            return
        self.gen += 1
        self.stop_rec.set()
        self._idle()
        self.note.set("", "Записът е отказан.")
        self._show()

    def _idle(self):
        self.state = "idle"
        self.poll.stop()
        self._rest()

    def _on_failed(self, gen: int, text: str):
        if gen != self.gen:
            return
        self._idle()
        mic = text.startswith("Микрофонът")
        self.note.set("bad" if not text.startswith("Не чух") else "warn", text, button="Провери" if mic else "",
                      click=(lambda: self.host.open_settings("check")) if mic else None)
        self._show()

    def _on_heard(self, gen: int, i: int, take: Take):
        if gen != self.gen:
            return
        self._idle()
        if take.share >= 0 and not take.heard:       # a cough, a door: there are no words in it to keep
            self._note(take)
            self._show()
            self.rec.setFocus()
            return
        self.takes[i] = take
        self.dirty.add(i)
        self.error = ""
        new = {w: r for w, r in take.learned.items() if self.fixes.fixes.get(w) != r}
        take.known, take.learned = bool(take.learned) and not new, new
        if new:
            self.fixes.learn(new)
        on = not take.weak and i < len(self.items) - 1
        if on:
            self.idx = i + 1
            self.far = max(self.far, self.idx)
        self._note(take, before=on)
        self._show()
        if not self._writing():
            self.rec.setFocus()

    def _writing(self) -> bool:
        """They are adding a word or a fix: the focus stays there."""
        return isinstance(self.focusWidget(), QLineEdit)

    def _note(self, take: Take, before: bool = False):
        cloud = self.host.listener.cloud is not None
        tone, spans = result_text(take, before, cloud)
        self.note.set(tone, *spans, button="" if cloud else "Добави ключ", click=lambda: self.host.open_settings("speech"))

    # ------------------------------------------------------------ saving
    def _only_mine(self, on: bool):
        self.host.settings.only_my_voice = on
        self.host.settings.save()
        self.host.changed("speech")
        self._show()

    _loading = False

    def _save(self):
        if self.done and not self.dirty and not self.error:
            self.close()
            return
        if self.state != "idle" or len(self.takes) < NEED:
            return
        self.state, self.error, self._loading = "save", "", False
        self.note.set()
        self.line.set_work(time.time(), [], thinking=True)
        self.line.set_mode("work")
        self._show()
        self.poll.start(300)
        threading.Thread(target=self._save_in_thread, args=(dict(self.takes),), daemon=True).start()

    def _save_in_thread(self, takes):
        try:
            save_voice(takes, lambda s: self._tell(self._stage, s))
            self._tell(self._saved, "")
        except Exception as e:
            traceback.print_exc()
            self._tell(self._saved, why_not(e))

    def _on_stage(self, stage: str):
        self._loading = stage == "model"
        self.status.set("Свалям модела за гласа. Само този път." if self._loading else "Правя отпечатък на гласа ти.")
        self.save.set("Свалям…" if self._loading else "Запазвам…")

    def _on_saved(self, error: str):
        self._idle()
        self.error = error
        if error:
            self.close_after = False
            self._show()
            if not self.isVisible():         # they closed it and think it is saved
                self.open()
            return
        self.dirty.clear()
        self.known = len(self.takes)
        self.done = True
        first = min(t.at for t in self.takes.values())
        self.line.set_done(max(t.at for t in self.takes.values()) - first + 4,
                           [(t.at - first + 2, "did", _cut(t.expected)) for t in sorted(self.takes.values(), key=lambda t: t.at)])
        self.line.set_mode("flat", 15)
        self._show()
        if not self._writing():
            self.save.setFocus()
        self.host.changed("speech")
        if self.close_after:
            self.close()

    # ------------------------------------------------------------ opening and closing
    def showEvent(self, e):
        if not e.spontaneous():
            self.known = saved_from()
            self._new_words()
            self._count_fixes()
            QTimer.singleShot(0, self, self.rec.setFocus)
        super().showEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.ask._place()

    def closeEvent(self, e):
        if self.state in ("rec", "check"):
            self.cancel()
        if self.ask.isVisible() and time.time() - self.ask.at < 1:       # a double click, a key held down: not an answer
            e.ignore()
            return
        if self.ask.isVisible():         # closed again on top of the question: that is an answer
            self._forget()
        elif self.dirty and len(self.takes) >= NEED and self.state != "save":
            e.ignore()
            self.showNormal() if self.isMinimized() else None
            self.body.setEnabled(False)
            self.ask.ask(len(self.dirty), self.known)
            return
        elif self.done:
            self._forget()               # all of it is saved: next time from the start
        self.close_after = False
        super().closeEvent(e)

    def _stay(self):
        self.ask.hide()
        self.body.setEnabled(True)
        self._show()
        self.rec.setFocus()

    def _save_and_close(self):
        self._stay()
        self.close_after = True
        self._save()

    def _drop_and_close(self):
        self._forget()
        self.close()

    def _forget(self):
        self.ask.hide()
        self.body.setEnabled(True)
        self.takes, self.dirty, self.idx, self.far, self.done, self.error = {}, set(), 0, 0, False, ""
        self.note.set()
        self._rest()
        self._show()

    def _quit(self):
        self.gen += 1
        self.stop_rec.set()


class _Hair(QWidget):
    """A hairline that starts out of nothing, like the line does."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(1)
        follow_theme(self)

    def paintEvent(self, _):
        p = QPainter(self)
        g = QLinearGradient(0, 0, self.width(), 0)
        for k, a in ((0, 1), (.8, 1), (1, 0)):
            c = T.c("hair")
            c.setAlphaF(c.alphaF() * a)
            g.setColorAt(k, c)
        p.fillRect(self.rect(), g)
