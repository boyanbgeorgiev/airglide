"""The bar: one floating card that shows a `View` (see view.py) and reports what was pressed.

    head   slot · what is happening · time · buttons
    line   the flying line (airline.py), edge to edge
    body   words, steps, the answer… it scrolls when there is a lot
    foot   what can be done next

The window is bigger than the card by the shadow (SHADOW); clicks there go to the app below. It
only ever grows and shrinks at its bottom edge, and while the height is moving the window has its
bigger size already, so the desktop is asked to resize it once, not at every frame.
"""
from __future__ import annotations

from PySide6.QtCore import (Property, QEasingCurve, QPoint, QPointF, QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer,
                            Signal)
from PySide6.QtGui import QGuiApplication, QPainter, QPainterPath, QRegion
from PySide6.QtWidgets import QAbstractSlider, QLineEdit, QWidget

from .. import plat
from . import icons
from .airline import AirLine, mark_kind
from .richtext import Answer, Steps
from .theme import SHADOW, T
from .view import Act, Hint, RowSpec, View
from .widgets import Button, IconButton, Keys, Line, Para, Row, Scroll, Strip, _Press, follow_theme, ms, rounded

CAPTION = "Airglide"              # how the window is found from outside: must not change
CARD = 580                        # the card's width; larger text makes it a little wider
HEAD, FOOT, PILL = 60, 48, 48     # their heights; `tall` adds what larger text needs
TEXT_X, BODY_X = 60, 24
SCROLLS = {Qt.Key_Down: QAbstractSlider.SliderSingleStepAdd, Qt.Key_Up: QAbstractSlider.SliderSingleStepSub,
           Qt.Key_PageDown: QAbstractSlider.SliderPageStepAdd, Qt.Key_PageUp: QAbstractSlider.SliderPageStepSub}
MAX_SHARE = .55                   # of the screen's height, then the body scrolls
PINNED = ("queue", "work", "strip")        # parts of the body that stay in view under what scrolls


def tall(n: int) -> int:
    return round(n * (1 + .6 * (T.scale - 1)))


class Slot(_Press):
    """The round place at the left: the microphone, the app at work, the wing, a tick, a warning."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.kind, self.pic = "", None
        self.setFixedSize(32, 32)

    def set(self, kind: str, win: dict | None):
        pic = icons.window_icon(win, 28) if kind == "app" else None
        if kind == "app" and pic is None:
            kind = "wing"
        if (kind, pic) == (self.kind, self.pic):
            return
        self.kind, self.pic = kind, pic
        tip = {"mic": f"Говори ({plat.TALK_KEY})", "mic-on": f"Спри микрофона ({plat.TALK_KEY})"}.get(kind, "")
        self.setEnabled(bool(tip))
        self.setFocusPolicy(Qt.TabFocus if tip else Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor if tip else Qt.ArrowCursor)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, not tip)
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c, k = QPointF(16, 16), self.kind
        p.setPen(Qt.NoPen)
        if k in ("mic", "mic-on"):
            p.setBrush(T.c("sunFill" if k == "mic-on" else "hover" if self.underMouse() else "raised"))
            p.drawEllipse(c, 16, 16)
            if k == "mic-on" and self.underMouse():
                p.setBrush(T.c("over"))
                p.drawEllipse(c, 16, 16)
            icons.paint(p, "mic", "onSun" if k == "mic-on" else "t1", 16, 16, 20)
            if self.ring:
                self.paint_ring(p, 15)
        elif k == "app" and self.pic is not None:
            s = self.pic.deviceIndependentSize()
            p.drawPixmap(QPointF(16 - s.width() / 2, 16 - s.height() / 2), self.pic)
        elif k in ("wing", "sun"):
            icons.paint_wing(p, 16, 17, 27, T.c("air" if k == "wing" else "sun"), 6)
        elif k in ("check", "warn", "bad", "info"):
            tone = {"check": "ok", "info": "air"}.get(k, k)
            wash = {"check": T.c("ok", .14), "info": T.c("airWash")}.get(k) or T.c(tone + "Wash")
            p.setBrush(wash)
            p.drawEllipse(c, 16, 16)
            icons.paint(p, {"bad": "warn", "info": "wave"}.get(k, k), T.c(tone), 16, 16, 20)
        elif k in icons.ICONS:
            icons.paint(p, k, "t2", 16, 16, 20)


class Tag(QWidget):
    """A small word in front of the title: whose task it is, whose turn it is."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.data = ("", "", "airText")
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        follow_theme(self)

    def set(self, data: tuple):
        if data and data != self.data:
            self.data = data
            self.setAccessibleName(data[0])
            self.update()
        self.setVisible(bool(data))

    def sizeHint(self):
        text, icon, _ = self.data
        return QSize(T.fm("small", 600).horizontalAdvance(text) + (36 if icon else 18), T.px(22))

    def paintEvent(self, _):
        text, icon, color = self.data
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(T.c("sunWash" if color == "sunText" else "airWash"))
        p.drawRoundedRect(QRectF(self.rect()), 7, 7)
        x = 9
        if icon:
            icons.paint(p, icon, color, x + 7, self.height() / 2, 16)
            x += 18
        p.setFont(T.font("small", 600))
        p.setPen(T.c(color))
        p.drawText(QRectF(x, 0, self.width() - x, self.height()), Qt.AlignVCenter | Qt.AlignLeft, text)


class Panel(QWidget):
    """A quiet raised plate with rows: what waits, or the task going on while they talk."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.kids: list = []
        follow_theme(self)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(T.c("raised"))
        p.drawRoundedRect(QRectF(self.rect()), 12, 12)


class Queue(Panel):
    """„След това“: the requests that wait, each can be taken out."""
    removed = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.head = Line("След това", "small", "t3", self)
        self.data: list = []

    def set(self, items: list):
        items = [(i, " ".join(t.removeprefix("🤖 ").split())) for i, t in items]
        if items == self.data:
            return
        self.data = items
        for a, b in self.kids:
            a.deleteLater()
            b.deleteLater()
        self.kids = []
        for i, text in items:
            x = IconButton("close", f"Махни „{text[:40]}“", 26, "t3", (lambda i=i: self.removed.emit(i)), self)
            ln = Line(text, "ui", "t1", self)
            ln.show()
            x.show()
            self.kids.append((ln, x))
        self._arrange()

    def height_for(self, w: int) -> int:
        return T.px(30) + len(self.data) * T.px(28) + 6 if self.data else 0

    def resizeEvent(self, e):
        self._arrange()

    def _arrange(self):
        self.head.setGeometry(16, 8, self.width() - 32, T.line("small"))
        y = T.px(30)
        for ln, x in self.kids:
            ln.setGeometry(16, y, self.width() - 60, T.px(28))
            x.move(self.width() - 34, y + (T.px(28) - 26) // 2)
            y += T.px(28)


class WorkRow(Panel):
    """The task that goes on while they type or say the next one."""
    stop = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.win = None
        self.what = Line("", "strong", "t1", self)
        self.note = Line("", "meta", "t3", self)
        self.clock = Line("", "meta", "t2", self, Qt.AlignRight, tnum=True)
        self.btn = IconButton("stop", "Спри задачата и чакащите след нея", 28, "t2", self.stop.emit, self)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)

    def set(self, what: str, note: str, clock: str):
        self.what.set(what)
        self.note.set(note)
        self.clock.set(clock)
        self.resizeEvent(None)

    def height_for(self, w: int) -> int:
        return T.px(44)

    def resizeEvent(self, _):
        w, h = self.width(), self.height()
        self.btn.move(w - 36, (h - 28) // 2)
        cw = self.clock.wanted() + 2 if self.clock.text() else 0
        self.clock.setGeometry(w - 46 - cw, 0, cw, h)
        right = w - 58 - cw
        nw = self.note.wanted() if self.note.text() else 0
        ww = min(self.what.wanted(), max(120, right - 44 - (nw + 10 if nw else 0)))
        self.what.setGeometry(44, 0, ww, h)
        self.note.setGeometry(44 + ww + 10, 0, max(0, min(nw, right - 54 - ww)), h)

    def paintEvent(self, e):
        super().paintEvent(e)
        icons.paint_wing(QPainter(self), 24, self.height() / 2 + 1, 21, T.c("air"), 6)


class Rows(QWidget):
    """A small heading and rows to pick from."""
    picked = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.head = Line("", "small", "t3", self)
        self.rows: list[tuple[Row, RowSpec]] = []
        self.key = None

    def set(self, label: str, specs: list[RowSpec]):
        if (label, specs) == self.key:
            return
        self.key = (label, list(specs))
        self.head.set(label)
        for r, _ in self.rows:
            r.deleteLater()
        self.rows = []
        for s in specs:
            r = Row(s.text, s.icon, s.note, bold=s.bold, parent=self)
            r.setFocusPolicy(Qt.NoFocus)          # the arrows walk through them from the field
            r.clicked.connect(lambda _=False, s=s: self.picked.emit(s))
            r.show()
            self.rows.append((r, s))
        self.resizeEvent(None)

    def height_for(self, w: int) -> int:
        return T.px(24) + len(self.rows) * T.px(36)

    def resizeEvent(self, _):
        self.head.setGeometry(TEXT_X - 8, 0, self.width() - TEXT_X, T.px(22))
        for i, (r, _) in enumerate(self.rows):
            r.setGeometry(0, T.px(24) + i * T.px(36), self.width(), T.px(36))


class Card(QWidget):
    """The card's surface: moving it, right click for the menu, a click on the head for the steps."""
    entered = Signal(bool)
    drag = Signal()
    head_clicked = Signal()
    menu = Signal(QPoint)

    def __init__(self, parent):
        super().__init__(parent)
        self._from = None

    def enterEvent(self, e):
        self.entered.emit(True)

    def leaveEvent(self, e):
        self.entered.emit(False)

    def mousePressEvent(self, e):
        self._from = e.position() if e.button() == Qt.LeftButton else None

    def mouseMoveEvent(self, e):
        # Wayland windows cannot move themselves: the desktop takes over the drag from here.
        if self._from is not None and (e.position() - self._from).manhattanLength() > 5:
            self._from = None
            h = self.window().windowHandle()
            if h and h.startSystemMove():
                self.drag.emit()

    def mouseReleaseEvent(self, e):
        if self._from is not None and self._from.y() < tall(HEAD) + 24:
            self.head_clicked.emit()
        self._from = None

    def contextMenuEvent(self, e):
        self.menu.emit(e.globalPos())


class Bar(QWidget):
    act = Signal(str)                 # a button: its id
    picked = Signal(object)           # a suggestion: its RowSpec
    submitted = Signal(str)
    typed = Signal(str)               # the field changed
    unqueue = Signal(int)
    menu_at = Signal(QPoint)
    dragged = Signal()
    hovered = Signal(bool)
    escaped = Signal()
    resized = Signal()                # the card has a new height

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint)
        self.setWindowTitle(CAPTION)
        self.setAttribute(Qt.WA_TranslucentBackground)
        # Read from other threads and by the controller: plain values, set at once.
        self.listening = False
        self.busy = False
        self.asking = False
        self.view: View | None = None
        self.key = None

        self.card = Card(self)
        self.card.entered.connect(self.hovered)
        self.card.drag.connect(self.dragged)
        self.card.menu.connect(self.menu_at)
        self.card.head_clicked.connect(self._head_clicked)
        c = self.card
        self.line = AirLine(c)
        self.line.shape = self._line_shape
        self.slot = Slot(c)
        self.slot.clicked.connect(lambda: self.act.emit("finish" if self.slot.kind == "mic-on" else "talk"))
        self.field = QLineEdit(c)
        self.field.setFrame(False)
        self.field.setPlaceholderText("Какво да направя")
        self.field.setAccessibleName("Какво да направя")
        self.field.returnPressed.connect(self._enter)
        self.field.textChanged.connect(self._changed)
        self.field.installEventFilter(self)
        self.tag = Tag(c)
        self.title = Line("", "bar", "t1", c)
        self.long_title = Para(role="lead", parent=c)
        self.long_title.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.meta = Line("", "meta", "t3", c)
        self.clock = Line("", "meta", "t2", c, Qt.AlignRight, tnum=True)
        for w in (self.title, self.meta, self.clock):
            w.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.scroll = Scroll(parent=c)
        self.scroll.setWidgetResizable(False)
        self.inner = QWidget()
        self.scroll.setWidget(self.inner)
        self.scroll.verticalScrollBar().valueChanged.connect(self._scrolled)
        self.to_end = IconButton("down", "Към последното", 32, "t1", self._go_end, c)
        self.to_end.fill, self.to_end.round = "raised", True
        self.to_end.hide()
        self.parts: dict[str, QWidget] = {}       # body sections, made when first needed
        self.shown_parts: list[tuple[str, QWidget]] = []
        self.acts: list[tuple[Act, QWidget]] = []
        self.left: list[tuple[object, QWidget]] = []
        self.right: list[tuple[object, QWidget]] = []
        self.yes = Button("Да", "warm", size=38, click=lambda: self.act.emit("yes"), parent=c)
        self.no = Button("Не", "quiet", size=38, click=lambda: self.act.emit("no"), parent=c)
        self.how = Para(role="meta", color="t3", parent=c)
        for i, b in enumerate((self.yes, self.no)):
            b.installEventFilter(self)
            b.hide()
        self.how.hide()

        self.sel = -1                 # the row chosen with the arrows
        self._h = float(HEAD)         # the card's height as painted now
        self.wide = CARD
        self._w = float(CARD)
        self._goal = (CARD, HEAD)
        self._anim = QPropertyAnimation(self, b"size_", self)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.finished.connect(self._settle)
        self._passing = False
        self._veiled = False          # shown but not yet in its place: nothing is painted
        self._pic, self._in = None, 1.0
        self._appear = QPropertyAnimation(self, b"appear", self)
        self._appear.setEasingCurve(QEasingCurve.OutCubic)
        self._appear.finished.connect(self._appeared)
        self._veil_timer = QTimer(self)
        self._veil_timer.setSingleShot(True)
        self._veil_timer.timeout.connect(self.reveal)
        follow_theme(self, self._retheme)
        self._retheme()

    # ------------------------------------------------------------ showing a view
    def show_view(self, v: View) -> None:
        old, self.view = self.view, v
        fresh = old is None or old.name != v.name
        self.slot.set(v.slot, v.win)
        self.field.setVisible(v.input)
        self.tag.set(v.tag)
        long = v.title_lines > 1
        self.long_title.setVisible(long and not v.input)
        self.title.setVisible(not long and not v.input)
        if long:
            self.long_title.set(v.title)
        self.title.set(v.title if not long else "", v.title_color, v.title_role, fade=not fresh and v.name in ("work", "steps"))
        self.meta.set(v.meta, v.meta_color)
        self.meta.setVisible(bool(v.meta) and not v.input)
        self.clock.set(v.clock)
        self.clock.setVisible(bool(v.clock))
        self._buttons("acts", v.acts)
        self._buttons("left", v.left)
        self._buttons("right", v.right)
        self._line(v)
        self._body(v, fresh)
        if v.input and not (old and old.input):
            self.focus_field()
        elif v.name == "ask" and fresh:
            self.setFocus()               # not a button: a stray space must not answer
        if fresh:
            self.sel = -1
            self.setAccessibleName(" ".join(x for x in (v.title, v.meta) if x) or CAPTION)
        self.arrange(jump=not self.isVisible() or self._veiled)

    def _line(self, v: View):
        ln, a = self.line, v.line_args
        ln.setVisible(bool(v.line))
        if not v.line:
            ln.set_mode("rest")
            return
        if v.line in ("work", "flat"):
            t0 = a.get("started") or a.get("t0") or 0.0
            marks = [(max(0.0, st.get("t", 0) - t0), mark_kind(st.get("k", "")), " ".join(str(st.get("text", "")).split())[:160])
                     for st in a.get("steps") or [] if mark_kind(st.get("k", ""))] if t0 else []
            if v.line == "work":
                ln.set_work(t0, marks, a.get("thinking", False), a.get("duo", False))
            else:
                ln.set_done(a.get("seconds") or 1.0, marks)
        elif v.line in ("land", "follow", "listen"):
            ln.set_quiet(a.get("left", 0.0), a.get("total", 0.0))
        elif v.line == "broken":
            ln.tone = a.get("tone", "warn")
        ln.set_mode(v.line)

    # ---- buttons in the head and the foot
    def _buttons(self, where: str, specs: list):
        now = getattr(self, where)
        if [s for s, _ in now] == specs:
            return
        if [(type(s), getattr(s, "id", "")) for s, _ in now] == [(type(s), getattr(s, "id", "")) for s in specs] \
                and all(isinstance(s, Hint) or bool(s.text) == bool(o.text) for s, (o, _) in zip(specs, now)):
            for i, s in enumerate(specs):         # same buttons, new words: keep them, and the focus
                w = now[i][1]
                if isinstance(s, Hint):
                    if s.keys != now[i][0].keys:
                        break
                    w.set_text(s.text)
                elif isinstance(w, IconButton):
                    w.set(s.icon, s.tip)
                else:
                    w.set(s.text, s.icon, s.kind, s.tip)
                now[i] = (s, w)
            else:
                return
        had = next((s.id for s, w in now if isinstance(s, Act) and w.hasFocus()), "")
        for _, w in now:
            w.hide()
            w.deleteLater()
        out = []
        for s in specs:
            if isinstance(s, Hint):
                w = Keys(s.keys, s.text, parent=self.card)
            elif s.text:
                w = Button(s.text, s.kind, s.icon, s.keys, tip=s.tip, parent=self.card)
                w.clicked.connect(lambda _=False, i=s.id: self.act.emit(i))
            else:
                w = IconButton(s.icon, s.tip, parent=self.card)
                w.clicked.connect(lambda _=False, i=s.id: self.act.emit(i))
            w.show()
            out.append((s, w))
            if had and isinstance(s, Act) and s.id == had:
                w.setFocus(Qt.OtherFocusReason)
        setattr(self, where, out)
        self._tab_order()

    def _tab_order(self):
        order = [self.slot, self.field, *(w for s, w in self.acts), *(w for s, w in self.left if isinstance(s, Act)),
                 *(w for s, w in self.right if isinstance(s, Act))]
        for a, b in zip(order, order[1:]):
            QWidget.setTabOrder(a, b)

    def button(self, id_: str) -> QWidget | None:
        return next((w for s, w in (*self.acts, *self.left, *self.right) if isinstance(s, Act) and s.id == id_), None)

    # ---- the body
    def _part(self, kind: str, n: int) -> QWidget:
        key = f"{kind}{n}"
        w = self.parts.get(key)
        if w is not None:
            return w
        home = self.card if kind in PINNED else self.inner
        if kind == "answer":
            w = Answer(self.inner)
        elif kind == "steps":
            w = Steps(inset=TEXT_X - 17, spine=15, parent=self.inner)
            w.grew.connect(self.arrange)
        elif kind == "queue":
            w = Queue(home)
            w.removed.connect(self.unqueue)
        elif kind == "work":
            w = WorkRow(home)
            w.stop.connect(lambda: self.act.emit("stop"))
        elif kind == "rows":
            w = Rows(self.inner)
            w.picked.connect(self.picked)
        elif kind == "strip":
            w = Strip(parent=home)
        elif kind == "link":
            w = Button("", "ghost", parent=self.inner)
            w.clicked.connect(lambda: self.act.emit(w.property("act")))
        elif kind == "speech":
            w = Para(role="speech", parent=self.inner)
        else:                         # hint, text
            w = Para(parent=self.inner)
        self.parts[key] = w
        return w

    def _body(self, v: View, fresh: bool):
        bar = self.scroll.verticalScrollBar()
        self._was_end = fresh or bar.value() >= bar.maximum() - 6
        self._fresh = fresh
        shown, count = [], {}
        fork = next((s for s in v.body if s[0] == "fork"), None)
        for w in (self.yes, self.no, self.how):
            w.setVisible(fork is not None)
        if fork:
            self.yes.set(fork[1])
            self.no.set(fork[2])
            self.how.set(fork[3])
        for kind, *data in v.body:
            if kind == "fork":
                continue
            n = count[kind] = count.get(kind, -1) + 1
            w = self._part(kind, n)
            if kind == "answer":
                w.set(data[0])
            elif kind == "steps":
                w.set(data[0], data[1], data[2])
            elif kind == "queue":
                w.set(data[0])
            elif kind == "work":
                w.set(*data)
            elif kind == "rows":
                w.set(*data)
            elif kind == "strip":
                text, button, act, tone, icon = (*data, *("warn", "warn")[len(data) - 3:])
                w.set(text, button, lambda a=act: self.act.emit(a), tone, icon)
            elif kind == "link":
                w.setProperty("act", data[1])
                w.set(data[0], "right")
            elif kind == "speech":
                text = data[0] if len(data[0]) < 2400 else "…" + data[0][-2400:]
                w.set(text, (" …", "t3") if data[1] else "")
            elif kind == "hint":
                w.role = "body"
                w.set(*data)
            else:
                if (w.role, w.color) != (data[1], data[2]):
                    w.role, w.color = data[1], data[2]
                    w._relayout()
                w.set(data[0])
            shown.append((kind, w))
        for w in self.parts.values():
            if all(w is not s for _, s in shown):
                w.hide()
        self.shown_parts = shown

    # ------------------------------------------------------------ geometry
    def _most(self) -> int:
        screen = self.screen() or QGuiApplication.primaryScreen()
        return int(screen.availableGeometry().height() * MAX_SHARE) if screen else 560

    def arrange(self, jump: bool = False) -> None:
        """Put everything in its place and give the card the height it needs."""
        v = self.view
        if v is None:
            return
        w, h = self._pill(v) if v.pill else (self.wide, self._full(v))
        self._resize(w, h, jump)

    def _pill(self, v: View) -> tuple[int, int]:
        right = 8 + sum(x.sizeHint().width() + 2 for _, x in self.acts)
        tw = self.title.wanted()
        mw = self.meta.wanted() if v.meta else 0
        cw = self.clock.wanted() + 4 if v.clock else 0
        want = 50 + tw + (mw + 10 if mw else 0) + (cw + 12 if cw else 0) + 10 + right
        w = max(180, min(self.wide - 60, want))
        y = (tall(PILL) - T.line("bar")) // 2
        self.slot.move(8, (tall(PILL) - self.slot.height()) // 2)
        x = w - 8
        for _, b in reversed(self.acts):
            s = b.sizeHint()
            x -= s.width()
            b.setGeometry(x, (tall(PILL) - s.height()) // 2, s.width(), s.height())
            x -= 2
        x -= 8
        if cw:
            self.clock.setGeometry(x - cw, y, cw, T.line("bar"))
            x -= cw + 12
        room = x - 50
        mw = min(mw, max(0, room - 10 - min(tw, room // 2)))
        tw = min(tw, room - (mw + 10 if mw else 0))
        self.title.setGeometry(50, y, tw, T.line("bar"))
        self.meta.setGeometry(50 + tw + 10, y, mw, T.line("bar"))
        self.scroll.hide()
        self.to_end.hide()
        return w, tall(PILL)

    def _full(self, v: View) -> int:
        # ---- head
        x = self.wide - 12
        for s, b in reversed(self.acts):
            size = b.sizeHint()
            x -= size.width()
            b.setGeometry(x, (tall(HEAD) - size.height()) // 2, size.width(), size.height())
            x -= 4 if not s.text else 8
        x -= 6
        if v.clock:
            cw = self.clock.wanted() + 4
            self.clock.setGeometry(x - cw, 0, cw, tall(HEAD))
            x -= cw + 12
        self.slot.move(16, (tall(HEAD) - self.slot.height()) // 2)
        head, room = tall(HEAD), max(40, x - TEXT_X)
        if v.input:
            self.field.setGeometry(TEXT_X - 2, 8, room + 2, tall(HEAD) - 16)
        elif v.title_lines > 1:
            h = self.long_title.heightForWidth(room)
            self.long_title.setGeometry(TEXT_X, 17, room, h)
            self.meta.setGeometry(TEXT_X, 17 + h + 2, room, T.line("meta"))
            head = max(tall(HEAD), 17 + h + 2 + T.line("meta") + 6)
        else:
            th, mh = T.line(v.title_role), T.line("meta") if v.meta else 0
            y = (tall(HEAD) - th - mh - (1 if mh else 0)) // 2
            tx = TEXT_X
            if v.tag:
                s = self.tag.sizeHint()
                self.tag.setGeometry(tx, y + (th - s.height()) // 2, s.width(), s.height())
                tx += s.width() + 8
            self.title.setGeometry(tx, y, max(20, x - tx), th)
            self.meta.setGeometry(TEXT_X, y + th + 1, room, mh)
        # ---- line
        y = head
        if v.line:
            lh = self.line.height()
            self.line.setGeometry(0, y, self.wide, lh)
            if v.line == "fork":
                bw = max(self.yes.sizeHint().width(), self.no.sizeHint().width(), 210)
                bh, bx = self.yes.sizeHint().height(), self.wide - 20 - bw
                self.yes.setGeometry(bx, y + 6, bw, bh)
                self.no.setGeometry(bx, y + 6 + bh + 8, bw, bh)
                self.line.ends = (bx - 6, 6 + bh / 2, 14 + bh * 1.5)
                hw = min(bx - 110, 230)
                hh = self.how.heightForWidth(hw)
                self.how.setGeometry(BODY_X, y + lh - hh + 4, hw, hh)
                y += max(lh, 2 * bh + 14) + 14
            else:
                y += lh
        # ---- body: what scrolls, then what stays in view under it
        foot = tall(FOOT) if v.left or v.right else 0
        rolls, fixed = [], []
        for kind, w in self.shown_parts:
            left, right = {"rows": (8, 8), "queue": (12, 12), "work": (12, 12), "strip": (12, 12), "steps": (17, 22),
                           "link": (TEXT_X - 10, 200)}.get(kind, (BODY_X, BODY_X))
            width = self.wide - left - right
            if kind == "strip":
                h = max(48, w.layout().heightForWidth(width))
            elif kind == "link":
                h, width = w.sizeHint().height(), w.sizeHint().width()
            else:
                h = w.height_for(width) if hasattr(w, "height_for") else w.heightForWidth(width)
            many = fixed if kind in PINNED else rolls
            first = not many
            gap = (0 if v.line == "bend" else 6 if v.line in ("rest", "work") else 8) if first and many is rolls else \
                (12 if rolls else 6) if first else 4 if kind in ("rows", "link") else 10
            many.append((w, left, gap, width, h))
        below = sum(gap + h for _, _, gap, _, h in fixed)
        end = 4 if foot else 16
        if rolls:
            total = sum(gap + h for _, _, gap, _, h in rolls) + (end if not fixed else 0)
            most = min(v.body_max or 10 ** 6, max(100, self._most() - y - foot - below))
            bh, top = min(total, most), 0
            self.inner.resize(self.wide, total)
            for w, left, gap, width, h in rolls:
                top += gap
                w.setGeometry(left, top, width, h)
                w.show()
                top += h
            self.scroll.setGeometry(0, y, self.wide - 3, bh)
            self.scroll.setVisible(True)
            self.to_end.move(self.wide // 2 - 16, y + bh - 40)
            y += bh
            self._keep_place()
            if self._fresh:                       # the scroll bar learns its range only now
                QTimer.singleShot(0, self, self._keep_place)
        else:
            self.scroll.hide()
            self.to_end.hide()
        for w, left, gap, width, h in fixed:
            y += gap
            w.setGeometry(left, y, width, h)
            w.show()
            y += h
        if fixed or not rolls:
            y += (8 if fixed else 0) if foot else 12
        # ---- foot
        if foot:
            end = self.wide - 12 - sum(b.sizeHint().width() + (4 if s.kind in ("ghost", "") else 8) for s, b in self.right)
            x = BODY_X - 10
            for s, b in self.left:
                size = b.sizeHint()
                if isinstance(s, Hint):
                    x += 10 if x < BODY_X else 4
                    b.setVisible(x + size.width() <= end)     # a reminder of a key gives way to the buttons
                b.setGeometry(x, y + (tall(FOOT) - size.height()) // 2, size.width(), size.height())
                x += size.width() + (12 if isinstance(s, Hint) else 2)
            x = self.wide - 12
            for s, b in reversed(self.right):
                size = b.sizeHint()
                x -= size.width()
                b.setGeometry(x, y + (tall(FOOT) - size.height()) // 2, size.width(), size.height())
                x -= 4 if s.kind in ("ghost", "") else 8
            y += foot
        self.to_end.raise_()
        return y

    def _keep_place(self):
        """Live text keeps its end in view unless they scrolled up; a new answer starts at the top."""
        v, bar = self.view, self.scroll.verticalScrollBar()
        if v.follow_end and self._was_end:
            bar.setValue(bar.maximum())
        elif self._fresh and not v.follow_end:
            bar.setValue(0)
        self._scrolled()

    def _scrolled(self, *_):
        bar = self.scroll.verticalScrollBar()
        v = self.view
        away = bool(v and v.follow_end and not v.pill and self.scroll.isVisibleTo(self.card) and bar.value() < bar.maximum() - 24)
        self.to_end.setVisible(away)

    def _go_end(self):
        self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().maximum())

    def _line_shape(self) -> QPainterPath:
        """The card's inside, for the line that crosses it from edge to edge."""
        r = QRectF(-self.line.x(), -self.line.y(), self.card.width(), self.card.height())
        return rounded(r.adjusted(1, 1, -1, -1), 23)

    # ---- the card's size, moving
    def _get_size(self):
        return QPointF(self._w, self._h)

    def _set_size(self, s):
        self._w, self._h = s.x(), s.y()
        self._place_card()

    size_ = Property(QPointF, _get_size, _set_size)

    def _resize(self, w: int, h: int, jump: bool):
        if (w, h) == self._goal and not jump and self._anim.state() == QPropertyAnimation.Running:
            return
        same = (w, h) == self._goal
        self._goal = (w, h)
        self._anim.stop()
        if jump or T.calm or same:
            self._w, self._h = float(w), float(h)
            self._settle()
            if not same or jump:
                self.resized.emit()
            return
        self._window(max(h, int(self._h + .99)))
        self._anim.setDuration(ms(190))
        self._anim.setStartValue(QPointF(self._w, self._h))
        self._anim.setEndValue(QPointF(w, h))
        self._anim.start()
        self.resized.emit()

    def _settle(self):
        self._window(int(self._goal[1]))
        self._place_card()

    def _window(self, card_h: int):
        h = card_h + SHADOW[1] + SHADOW[3]
        if self.height() != h or self.minimumHeight() != h:
            self.setFixedHeight(h)

    def card_rect(self) -> QRectF:
        return QRectF(SHADOW[0] + (self.wide - self._w) / 2, SHADOW[1], self._w, self._h)

    def card_height(self) -> int:
        """The height it has, or is moving to."""
        return int(self._goal[1])

    def _place_card(self):
        r = self.card_rect()
        self.card.setGeometry(round(r.x()), round(r.y()), round(r.width()), round(r.height()))
        self._mask()
        self.update()

    def _mask(self):
        """Clicks on the shadow belong to the app under it. (On a Mac a mask would also cut the
        painting; there the system lets clicks through where nothing is painted.)"""
        h = self.windowHandle()
        if h is None or plat.MAC:
            return
        rect = QRect(0, 0, 1, 1) if self._veiled else self.card.geometry()
        if rect != getattr(self, "_masked", None):
            self._masked = rect
            h.setMask(QRegion(rect))

    # ------------------------------------------------------------ appearing in its place
    def veil(self):
        """About to be shown: paint nothing until the desktop has put it where it belongs."""
        if not self.isVisible():
            self._veiled = True
            self.card.hide()
            self._veil_timer.start(400)

    def reveal(self):
        self._veil_timer.stop()
        if not self._veiled:
            return
        self._veiled = False
        self._mask()
        if T.calm or not self.isVisible():
            self.card.show()
            self.focus_field()
            self.update()
            return
        self.card.show()
        self._pic = self.card.grab()
        self.card.hide()
        self._appear.setDuration(150)
        self._appear.setStartValue(0.0)
        self._appear.setEndValue(1.0)
        self._appear.start()

    def _appeared(self):
        self._pic = None
        self._in = 1.0
        self.card.show()
        self.focus_field()
        self.update()

    def focus_field(self):
        """Keys go to the field when it is there (whether the window has the keyboard is up to the
        desktop)."""
        if self.view and self.view.input:
            self.field.setFocus()

    def _get_in(self):
        return self._in

    def _set_in(self, v):
        self._in = v
        self.update()

    appear = Property(float, _get_in, _set_in)

    def showEvent(self, e):
        super().showEvent(e)
        self._masked = None
        self._mask()

    def hideEvent(self, e):
        self._appear.stop()
        self._pic, self._in, self._veiled = None, 1.0, False
        self._veil_timer.stop()
        self.card.show()
        super().hideEvent(e)

    def paintEvent(self, _):
        if self._veiled:
            return
        p = QPainter(self)
        r = self.card_rect()
        if self._pic is not None:
            p.setOpacity(self._in)
            p.translate(0, -8 * (1 - self._in))
        T.paint_card(p, r, 24, self.devicePixelRatioF())
        if self._pic is not None:
            p.drawPixmap(self.card.geometry().topLeft(), self._pic)

    def _retheme(self):
        self.wide = round(CARD * (1 + .8 * (T.scale - 1)))
        self.setFixedWidth(self.wide + SHADOW[0] + SHADOW[2])
        f = T.font("speech")
        self.field.setFont(f)
        self.field.setStyleSheet(f"QLineEdit {{ background: transparent; border: none; padding: 0 2px; border-radius: 0;"
                                 f" font-size: {T.px(17)}px; color: {T.css('t1')}; }}")
        if self.view is not None:
            self.arrange(jump=True)
        self.update()

    # ------------------------------------------------------------ keys and the mouse
    def _rows(self) -> list[tuple[Row, RowSpec]]:
        return [x for kind, w in self.shown_parts if kind == "rows" for x in w.rows]

    def _select(self, i: int):
        rows = self._rows()
        self.sel = max(-1, min(i, len(rows) - 1))
        for k, (r, _) in enumerate(rows):
            r.set_selected(k == self.sel)

    def _enter(self):
        rows = self._rows()
        if 0 <= self.sel < len(rows):
            self.picked.emit(rows[self.sel][1])
            return
        self.send()

    def send(self):
        text = self.field.text().strip()
        if text:
            self.field.clear()
            self.submitted.emit(text)

    def put(self, text: str):
        """Fill the field; an "…" in it is where the cursor goes."""
        at = text.find("…")
        text = text.replace("…", "").replace("  ", " ")
        self.field.setText(text)
        self.field.setCursorPosition(at if 0 <= at <= len(text) else len(text))
        self.field.setFocus()

    def _changed(self, text: str):
        self.sel = -1
        self.typed.emit(text)

    def eventFilter(self, obj, e):
        t = e.type()
        if obj is self.field and t == e.Type.KeyPress:
            k = e.key()
            if k in (Qt.Key_Down, Qt.Key_Up) and self._rows():
                self._select(self.sel + (1 if k == Qt.Key_Down else -1))
                return True
            if k == Qt.Key_Tab and self.sel >= 0:
                self.put(self._rows()[self.sel][1].text)
                return True
            step = SCROLLS.get(k)
            if step is not None and self.scroll.isVisibleTo(self.card):      # a long answer, without the mouse
                self.scroll.verticalScrollBar().triggerAction(step)
                return True
        elif obj in (self.yes, self.no) and t in (e.Type.Enter, e.Type.Leave, e.Type.FocusIn, e.Type.FocusOut):
            i = 0 if obj is self.yes else 1
            on = t in (e.Type.Enter, e.Type.FocusIn)
            self.line.hot = i if on else -1
            self.line.update()
        return False

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.escaped.emit()
            return
        if self.view and self.view.input and self.card.isHidden() and not self._passing:
            self._passing = True          # typed while the card is still coming in: nothing is lost
            QGuiApplication.sendEvent(self.field, e)
            self._passing = False
            return
        super().keyPressEvent(e)

    def _head_clicked(self):
        for id_ in ("details", "grow", "steps"):
            if any(isinstance(s, Act) and s.id == id_ for s, _ in (*self.acts, *self.left)):
                self.act.emit(id_)
                return

    def pointer_inside(self) -> bool:
        return self.isVisible() and self.card.underMouse()
