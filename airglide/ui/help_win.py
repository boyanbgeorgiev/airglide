"""„Какво мога да кажа“: examples to press, what happens at once and what Claude does.

The examples are data (INSTANT, CLAUDE) and tested: the instant ones really parse without a model,
the others really do not. `run` marks what may start on a click; everything that touches their
work (typing, closing, sending, locking) only goes into the bar and waits for Enter.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QLinearGradient, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from .. import plat
from . import icons
from .airline import breeze
from .theme import T
from .widgets import Button, Field, Flow, Keys, Line, Para, Row, Scroll, Window, follow_theme


@dataclass(frozen=True)
class Say:
    text: str
    run: bool = False          # harmless: a click does it at once
    more: bool = False         # only in the full list and in the search


@dataclass(frozen=True)
class Topic:
    icon: str
    title: str
    says: tuple[Say, ...]
    words: str = ""            # what else they may search it by


def _now(*texts, more=False):
    return tuple(Say(t, True, more) for t in texts)


def _ask(*texts, more=False):
    return tuple(Say(t, False, more) for t in texts)


INSTANT = (
    Topic("out", "Отваряй", _now("отвори YouTube", "влез в Gmail", "отвори калкулатор")
          + _now("превключи на файлове", "отвори календара", "отвори преводача", "отвори картата", "отвори ChatGPT",
                 "отвори терминала", more=True), "сайт приложение програма прозорец app site"),
    Topic("search", "Търси", _now("потърси рецепта за мусака", "потърси в YouTube тиха музика",
                                  "нов таб и потърси филми")
          + _now("гугълни кога е Великден", more=True), "google гугъл интернет ютуб видео няколко неща наведнъж"),
    Topic("page", "Движи се", _now("превърти надолу", "най-горе", "нов таб", "третия таб")
          + _now("следващ таб", "върни затворения таб", "намери в страницата", "увеличи", "намали", more=True)
          + _ask("назад", "презареди", "цял екран", "минимизирай", "затвори таба", "затвори прозореца", more=True),
          "страница скрол прозорец таб браузър"),
    Topic("keys", "Пиши и натискай", _ask("напиши Здравей", "натисни бутона Напред")
          + _ask("копирай", "постави", "избери всичко", "запази", "отмени", "натисни ентър", "натисни ctrl+shift+t",
                 more=True),
          "клавиш бутон текст клавиатура"),
    Topic("plus", "Питай набързо", _now("колко е 15% от 240", "колко е часът")
          + _now("колко е 84 по 36", "кой ден сме", more=True), "сметки процент дата час калкулатор"),
    Topic("computer", "Командвай компютъра", _now("усили звука", "следваща песен") + _ask("заключи екрана")
          + _now("намали звука", "без звук", "пауза", "предишна песен", more=True) + _ask("направи скрийншот", more=True),
          "музика звук сила екран снимка"),
    Topic("bubble", "Може и на английски", _now("open YouTube", "scroll down")
          + _now("what is 15% of 200", "next tab", "volume up", "search for cheap flights", more=True), "english"),
)
CLAUDE = (
    Topic("eye", "Питай за екрана", _ask("обобщи тази страница", "какво пише в това съобщение",
                                         "посочи къде се сменя паролата")
          + _ask("обясни ми тази грешка", "преведи ми този текст", more=True), "вижда чете обяснява превод"),
    Topic("trail", "Дай ми цяла задача", _ask("намери влак до Варна за утре", "сравни цените в двата таба",
                                             "отговори на Мария, че идвам")
          + _ask("попълни тази форма", "провери дали минаха тестовете", more=True),
          "писмо имейл съобщение форма пътуване"),
    Topic("hand", "Работи с T3 Code", _ask("прати този проблем на агента", "какво прави агентът в T3 Code")
          + _ask("направи нова задача в T3 Code", more=True), "агент код програмиране"),
)
MORE = sum(s.more for t in INSTANT for s in t.says)
TIPS = (("stop", "„стоп“", "Спирам веднага, каквото и да правя."),
        ("check", "„да“ или „не“", "Така ми отговаряш, когато те питам."),
        ("plus", "„а после…“", "Говори и докато работя. Ще го направя след това."))


def found(topic: Topic, query: str) -> list[Say]:
    """The examples with every word they typed; if none has them, the whole topic when it is about that."""
    words = query.lower().replace("„", " ").replace("“", " ").split()
    says = [s for s in topic.says if all(w in s.text.lower() for w in words)]
    about = f"{topic.title} {topic.words}".lower()
    return says or [s for s in topic.says if all(w in about or w in s.text.lower() for w in words)]


def pick(topics, query: str = "", everything: bool = False) -> list[tuple[Topic, list[Say]]]:
    """What to show: the few best examples, all of them, or what the search finds."""
    out = [(t, found(t, query) if query.strip() else [s for s in t.says if everything or not s.more]) for t in topics]
    return [(t, says) for t, says in out if says]


# ---------------------------------------------------------------- parts
LEFT = 34            # x of the words; the icons stand to the left of them


class Example(Row):
    """One example. Under the pointer it shows what a click does: goes at once, or into the bar."""

    def __init__(self, say: Say, bold: str, click, parent=None):
        super().__init__(f"„{say.text}“", height=30, inset=LEFT + 8, bold=bold, parent=parent,
                         tip="Натисни и ще го направя веднага." if say.run else
                         "Слагам го в лентата. Тръгва, когато натиснеш Enter.")
        self.say = say
        self.setAccessibleName(f"{say.text}. " + ("Прави го веднага" if say.run else "Слага го в лентата"))
        self.clicked.connect(lambda: click(say))

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Up, Qt.Key_Down):
            self.window().step(self, 1 if e.key() == Qt.Key_Down else -1)
            return
        super().keyPressEvent(e)

    def paintEvent(self, e):
        super().paintEvent(e)
        if not (self.underMouse() or self.ring):
            return
        p = QPainter(self)
        x = self.width() - 18
        p.fillRect(QRect(x - 14, 4, 28, self.height() - 8), T.c("raised"))
        icons.paint(p, "bolt" if self.say.run else "pen", "airText", x, self.height() / 2, 16)


class TopicBox(QWidget):
    def __init__(self, topic: Topic, says: list[Say], bold: str, click, parent=None):
        super().__init__(parent)
        self.topic = topic
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 14)
        lay.setSpacing(0)
        self.head = Line(topic.title, "metaStrong", "t2")
        row = QHBoxLayout()
        row.setContentsMargins(LEFT, 0, 0, 6)
        row.addWidget(self.head)
        lay.addLayout(row)
        self.rows = [Example(s, bold, click) for s in says]
        for r in self.rows:
            lay.addWidget(r)
        follow_theme(self)

    def paintEvent(self, _):
        icons.paint(QPainter(self), self.topic.icon, "t2", 17, self.head.y() + self.head.height() / 2, 16)


class Section(QWidget):
    """The heading of one half: what happens at once, and what Claude does."""

    def __init__(self, title: str, text: str, icon: str, button: Button | None = None, parent=None):
        super().__init__(parent)
        self.icon_name = icon
        lay = QHBoxLayout(self)
        lay.setContentsMargins(LEFT, 0, 8, 0)
        lay.setSpacing(10)
        self.title = Line(title, "lead")
        lay.addWidget(self.title)
        lay.addWidget(Line(text, "meta", "t3"), 1)
        if button is not None:
            lay.addWidget(button)
        follow_theme(self)

    def sizeHint(self):
        return QSize(super().sizeHint().width(), T.px(34))

    def paintEvent(self, _):
        icons.paint(QPainter(self), self.icon_name, "airText", 17, self.height() / 2, 18)


class Tip(QWidget):
    """Something to say while it works. Not a button: there is nothing to try now."""

    def __init__(self, icon: str, say: str, text: str, parent=None):
        super().__init__(parent)
        self.icon_name = icon
        lay = QVBoxLayout(self)
        lay.setContentsMargins(LEFT, 0, 8, 0)
        lay.setSpacing(1)
        self.say = Para(say, role="strong")
        lay.addWidget(self.say)
        lay.addWidget(Para(text, role="meta", color="t2"))
        lay.addStretch(1)
        follow_theme(self)

    def paintEvent(self, _):
        icons.paint(QPainter(self), self.icon_name, "t2", 17, self.say.y() + T.line("strong") / 2, 16)


class Flight(QWidget):
    """The line across the window, at rest: straight over what happens at once, and one thoughtful
    loop where Claude's half begins."""

    def __init__(self, board, parent=None):
        super().__init__(parent)
        self.board = board
        self.setFixedHeight(34)
        follow_theme(self)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, base = self.width(), 22.0
        c0 = self.board.claude_x() or w * .7
        x0, x1 = c0 + 8, c0 + 52                       # the loop
        nose = min(x1 + 96, w - 40)

        def y_of(x):
            return base + breeze(x, 1.1, 2.2) * min(1.0, x / 90)

        pts = QPolygonF([QPointF(x, y_of(x)) for x in range(0, int(x0), 4)])
        for i in range(33):
            u = i / 32
            a = 2 * math.pi * u * u * (3 - 2 * u)
            x = x0 + (x1 - x0) * u
            pts.append(QPointF(x + 11 * math.sin(a), y_of(x) - 8 * (1 - math.cos(a))))
        pts += [QPointF(x, y_of(x) - 5 * ((x - x1) / max(1, nose - x1)) ** 2) for x in range(int(x1) + 4, int(nose) - 6, 4)]
        air, clear = T.c("air"), T.c("air", 0)
        g = QLinearGradient(0, 0, c0, 0)
        g.setColorAt(0, clear)
        g.setColorAt(.35, T.c("air", .3))
        g.setColorAt(1, air)
        p.setPen(QPen(g, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline(pts)
        p.setPen(QPen(T.c("hair"), 1))
        p.drawLine(QPointF(nose + 18, base + .5), QPointF(w, base + .5))
        icons.paint_wing(p, nose + 2, y_of(nose) - 6, 25, air, -4)


class Board(QWidget):
    """The examples in one, two or three columns, by the width there is."""
    GAP = 20

    def __init__(self, parent=None):
        super().__init__(parent)
        self.parts: list[tuple[Section, list[TopicBox]]] = []
        self.tips = [Tip(*t, parent=self) for t in TIPS]
        self._claude = 0
        pol = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        pol.setHeightForWidth(True)
        self.setSizePolicy(pol)
        follow_theme(self, self._again)

    def set(self, parts):
        for section, boxes in self.parts:
            for w in (section, *boxes):
                if not any(w is x or w in b for x, b in parts):
                    w.hide()
        self.parts = parts
        last = None
        for section, boxes in parts:
            for w in (section, *boxes):
                w.setParent(self)
                w.show()
            for r in (r for b in boxes for r in b.rows):
                if last is not None:
                    QWidget.setTabOrder(last, r)
                last = r
        for t in self.tips:
            t.setVisible(bool(parts))
        self._again()

    def examples(self) -> list[Example]:
        return [r for _, boxes in self.parts for b in boxes for r in b.rows]

    def claude_x(self) -> float:
        return self._claude

    def _again(self):
        self.updateGeometry()
        self._arrange(self.width())

    def columns(self, w: int) -> int:
        return 3 if w >= 780 * T.scale else 2 if w >= 560 * T.scale else 1

    @staticmethod
    def _split(boxes, n: int) -> list[list[TopicBox]]:
        """Fill the columns from the left, all about as tall, without changing the order."""
        tall = [b.sizeHint().height() for b in boxes]
        best = None
        cuts = [(i,) for i in range(1, len(boxes) + 1)] if n == 2 else \
            [(i, j) for i in range(1, len(boxes) + 1) for j in range(i, len(boxes) + 1)] if n == 3 else [()]
        for cut in cuts:
            at = (0, *cut, len(boxes))
            most = max(sum(tall[a:b]) for a, b in zip(at, at[1:]))
            if best is None or most < best[0]:
                best = (most, at)
        return [boxes[a:b] for a, b in zip(best[1], best[1][1:])]

    def _arrange(self, width: int, move: bool = True) -> int:
        n = self.columns(width)
        cw = (width - self.GAP * (n - 1)) // n
        xs = [i * (cw + self.GAP) for i in range(n)]

        def put(w, x, y, wide, high):
            if move:
                w.setGeometry(x, y, wide, high)
            return y + high

        def block(part, first: int, cols: int, y: int) -> int:
            """A heading and its topics, over `cols` columns from column `first` on."""
            section, boxes = part
            y = put(section, xs[first], y, cw * cols + self.GAP * (cols - 1), section.sizeHint().height()) + 10
            low = y
            for i, some in enumerate(self._split(boxes, cols)):
                yy = y
                for b in some:
                    yy = put(b, xs[first + i], yy, cw, b.sizeHint().height())
                low = max(low, yy)
            return low

        y, claude = 4, 0
        if n == 3 and len(self.parts) == 2:
            y, claude = max(block(self.parts[0], 0, 2, y), block(self.parts[1], 2, 1, y)), xs[2]
        else:
            for part in self.parts:
                y = block(part, 0, n, y) + (10 if part is not self.parts[-1] else 0)
        if self.parts:
            y += 10
            for i in range(0, 3, n):
                some = self.tips[i:i + n]
                high = max(t.layout().heightForWidth(cw) for t in some)
                for t, x in zip(some, xs):
                    put(t, x, y, cw, high)
                y += high + 12
        if move:
            self._claude = claude
        return y

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._arrange(w, move=False)

    def sizeHint(self):
        w = max(self.width(), 300)
        return QSize(w, self.heightForWidth(w))

    def minimumSizeHint(self):
        return QSize(260, 100)

    def resizeEvent(self, e):
        self._arrange(self.width())
        super().resizeEvent(e)

    def event(self, e):
        if e.type() == QEvent.LayoutRequest:      # the text size changed
            self._again()
        return super().event(e)


class _Word(Line):
    """A word that stands level with keycaps."""

    def sizeHint(self):
        return QSize(self.wanted(), T.px(24))


def sentence(*bits) -> Flow:
    """Words and keycaps that wrap together. ("k", "Meta+Space") is a key."""
    flow = Flow(4)
    kids, said = [], []
    for b in bits:
        if isinstance(b, tuple):
            kids.append(Keys(b[1]))
            said.append(b[1])
        else:
            kids += [_Word(w, "ui", "t2") for w in b.split()]
            said.append(b)
    flow.set(kids)
    flow.setAccessibleName(" ".join(said))
    return flow


# ---------------------------------------------------------------- the window
class HelpWindow(Window):
    def __init__(self, host):
        super().__init__("Airglide: какво мога да кажа", "help", (940, 700), (560, 440), host.settings)
        self.host = host
        self.everything = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 22, 0, 0)
        lay.setSpacing(0)
        top = QHBoxLayout()
        top.setContentsMargins(28, 0, 28, 0)
        top.setSpacing(10)
        self.title = Line("Какво мога да кажа", "title")
        top.addWidget(self.title)
        top.addStretch(1)
        self.search = Field("Търси", icon="search", name="Търси в примерите", height=34)
        self.search.setMaximumWidth(240)
        self.search.setMinimumWidth(130)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda *_: self._fill())
        self.search.installEventFilter(self)
        top.addWidget(self.search, 3)
        self.speak = Button("Говори", "warm", "mic", size=34, tip=f"{plat.TALK_KEY} прави същото отвсякъде",
                            click=lambda: self.host.talk())
        top.addWidget(self.speak)
        lay.addLayout(top)
        lay.addSpacing(4)
        self.how = sentence("Натисни", ("k", plat.TALK_KEY), "и го кажи както ти идва. Или натисни някой пример, "
                            "за да го пробваш.")
        under = QHBoxLayout()
        under.setContentsMargins(28, 0, 28, 0)
        under.addWidget(self.how)
        lay.addLayout(under)

        self.all = Button(f"Още {MORE} команди", "ghost", "down", size=30, click=self._toggle)
        self.instant = Section("Веднага", "без Claude и без лимит", "bolt", self.all)
        self.claude = Section("С Claude", "за всичко останало", "loop")
        self.board = Board()
        self.flight = Flight(self.board)
        lay.addWidget(self.flight)
        inner = QWidget()
        box = QVBoxLayout(inner)
        box.setContentsMargins(19, 6, 19, 16)
        box.addWidget(self.board)
        self.none = QWidget()
        no = QVBoxLayout(self.none)
        no.setContentsMargins(9, 18, 9, 0)
        no.setSpacing(4)
        self.none_title = Para("", role="lead")
        no.addWidget(self.none_title)
        no.addWidget(Para("Кажи го все пак. Каквото не мога веднага, го прави Claude.", role="ui", color="t2"))
        no.addSpacing(12)
        self.none_try = Button("Сложи го в лентата", "quiet", "pen", size=34,
                               click=lambda: self.host.try_it(self.search.text().strip(), send=False))
        no.addWidget(self.none_try)
        box.addWidget(self.none)
        box.addStretch(1)
        self.scroll = Scroll(inner)
        lay.addWidget(self.scroll, 1)
        self._boxes: list[TopicBox] = []
        self._fill()

    def open(self):
        self.search.clear()
        super().open()
        self.search.setFocus(Qt.OtherFocusReason)

    # ------------------------------------------------------------ what is shown
    def _toggle(self):
        self.everything = not self.everything
        self.all.set("По-малко" if self.everything else f"Още {MORE} команди", "up" if self.everything else "down")
        self._fill()

    def _fill(self):
        query = self.search.text().strip()
        old, parts, self._boxes = self._boxes, [], []
        for section, topics in ((self.instant, INSTANT), (self.claude, CLAUDE)):
            boxes = [TopicBox(t, says, query, self._try) for t, says in pick(topics, query, self.everything)]
            if boxes:
                parts.append((section, boxes))
                self._boxes += boxes
        self.all.setVisible(not query)
        self.board.set(parts)
        for b in old:
            b.hide()
            b.deleteLater()
        self.board.setVisible(bool(parts))
        self.none.setVisible(not parts)
        self.none_title.set(f"Нямам пример за „{query[:60]}“")
        self.flight.update()
        if query:
            self.scroll.verticalScrollBar().setValue(0)

    def _try(self, say: Say):
        self.host.try_it(say.text, send=say.run)

    # ------------------------------------------------------------ keys
    def eventFilter(self, obj, e):
        if obj is self.search and e.type() == QEvent.KeyPress:
            if e.key() in (Qt.Key_Down, Qt.Key_Return, Qt.Key_Enter):
                rows = self.board.examples()
                if rows:
                    rows[0].setFocus(Qt.TabFocusReason)
                elif e.key() != Qt.Key_Down and self.search.text().strip():
                    self.none_try.click()
                return True
            if e.key() == Qt.Key_Escape and self.search.text():
                self.search.clear()
                return True
        return super().eventFilter(obj, e)

    def step(self, row: Example, by: int):
        """Up and down go from example to example; up from the first one, back to the search."""
        rows = self.board.examples()
        i = rows.index(row) + by
        if 0 <= i < len(rows):
            rows[i].setFocus(Qt.TabFocusReason)
            self.scroll.ensureWidgetVisible(rows[i], 0, 60)
        elif i < 0:
            self.search.setFocus(Qt.TabFocusReason)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_F and e.modifiers() & Qt.ControlModifier:
            self.search.setFocus(Qt.ShortcutFocusReason)
            self.search.selectAll()
            return
        super().keyPressEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.flight.update()
