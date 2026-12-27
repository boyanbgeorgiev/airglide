"""Editors shared by the voice window and the settings page: their words, and what to correct.

Both save by themselves at every change and tell the controller. Two of them can be open at once
(the settings and the voice window): what one saves, the other shows.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QKeySequence, QPainter
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from .. import voice
from . import icons
from .theme import T
from .widgets import Button, Chip, Field, Flow, IconButton, Line, Para, _Press

UNDO_MS = 8000          # how long „Върни“ stays after a fix was removed


class _Shared(QObject):
    """Says that somebody saved, so the other open editors read again."""
    words = Signal(object)          # the editor that saved
    fixes = Signal(object)


SHARED = _Shared()


# ---------------------------------------------------------------- the logic, without widgets
def add_words(have: list[str], text: str) -> list[str]:
    """`have` plus the new ones in text (commas split it), without repeats in any case."""
    out = list(have)
    for w in voice.parse_words(text):
        w = " ".join(w.split())
        if w.lower() not in (x.lower() for x in out):
            out.append(w)
    return out


def put_fix(fixes: dict[str, str], wrong: str, right: str, instead: str = "") -> dict[str, str]:
    """The fixes with wrong -> right added at the end (the newest), or in the place of `instead`."""
    wrong, right = " ".join(wrong.split()), " ".join(right.split())
    if not wrong or not right or wrong == right:
        return dict(fixes)
    out = {}
    for w, r in fixes.items():
        if w == instead:
            out[wrong] = right
        elif w.lower() != wrong.lower():
            out[w] = r
    out.setdefault(wrong, right)
    return out


def match_fix(query: str, wrong: str, right: str) -> bool:
    q = query.strip().lower()
    return not q or q in wrong.lower() or q in right.lower()


def _short(text: str, n: int = 24) -> str:
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def _in_order(*widgets) -> None:
    """The Tab order of what was made at different times. The first one stays where it is."""
    for a, b in zip(widgets, widgets[1:]):
        QWidget.setTabOrder(a, b)


class _Esc(QObject):
    """Esc in a small form closes the form, not the window."""

    def __init__(self, parent, fn):
        super().__init__(parent)
        self.fn = fn

    def eventFilter(self, w, e):
        if e.type() == QEvent.KeyPress and e.key() == Qt.Key_Escape:
            self.fn()
            return True
        return False


# ---------------------------------------------------------------- words
class WordsEditor(QWidget):
    """„Моите думи“: names to spell right, as chips."""
    changed = Signal()

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        self.field: Field | None = None
        self.chips: dict[str, Chip] = {}
        self.flow = Flow(8)
        pol = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)   # Fixed clips it in a narrow column
        pol.setHeightForWidth(True)
        self.flow.setSizePolicy(pol)
        self.empty = Para("Още няма. Добави имената, които бъркам: хора, проекти, приложения.", role="meta", color="t3")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(self.empty)
        lay.addWidget(self.flow)
        self.setAccessibleName("Моите думи")
        self._esc = _Esc(self, self._stop_adding)
        SHARED.words.connect(self._saved_elsewhere)
        self._build()

    def words(self) -> list[str]:
        return voice.parse_words(self.host.settings.my_words)

    def _saved_elsewhere(self, who):
        if who is not self:
            self._build()

    def _build(self):
        words = self.words()
        for w in words:
            if w not in self.chips:
                c = Chip(_short(w))
                c.setAccessibleName(w)
                c.setToolTip(w if _short(w) != w else "")
                c.x.set(tip=f"Махни „{w}“")
                c.removed.connect(lambda _, w=w: self.remove(w))
                self.chips[w] = c
        self.chips = {w: self.chips[w] for w in words}
        if self.field is None:
            self.plus = Button("Добави", "ghost", "plus", size=28, click=self.start_adding)
            self.plus.setAccessibleName("Добави дума")
        self.empty.setVisible(not words)
        self.flow.set([*self.chips.values(), self.field or self.plus])
        _in_order(self.empty, *(c.x for c in self.chips.values()), self.field or self.plus)

    def start_adding(self):
        if self.field is not None:
            self.field.setFocus()
            return
        self.field = Field("Дума или име", name="Нова дума", height=28)
        self.field.setFixedWidth(T.px(168))
        self.field.setToolTip("Enter добавя, запетая дели няколко думи")
        self.field.installEventFilter(self._esc)
        self.field.installEventFilter(self)
        self.field.returnPressed.connect(self._enter)
        self._build()
        self.field.setFocus()

    def _enter(self):
        if self.field.text().strip():
            self.add(self.field.text())
            self.field.clear()                  # ready for the next one
        else:
            self._stop_adding()

    def _stop_adding(self, focus: bool = True):
        self.field = None
        self._build()
        if focus:
            self.plus.setFocus()

    def _left(self):
        """They went on to something else: what is typed counts."""
        if self.field is not None and not self.field.hasFocus():
            text = self.field.text()
            self._stop_adding(focus=False)
            self.add(text)

    def eventFilter(self, w, e):
        if w is self.field and e.type() == QEvent.FocusOut and e.reason() not in (
                Qt.PopupFocusReason, Qt.ActiveWindowFocusReason, Qt.MenuBarFocusReason):
            QTimer.singleShot(0, self, self._left)
        return False

    def hideEvent(self, e):
        if self.field is not None and not e.spontaneous():
            text = self.field.text()
            self._stop_adding(focus=False)
            self.add(text)
        super().hideEvent(e)

    def showEvent(self, e):
        self._build()
        super().showEvent(e)

    def add(self, text: str):
        self._save(add_words(self.words(), text))

    def remove(self, word: str):
        words = self.words()
        i = words.index(word) if word in words else -1
        had_focus = self.isAncestorOf(self.focusWidget()) if self.focusWidget() else False
        self._save([w for w in words if w != word])
        if had_focus:                           # stay in the row, for the keyboard
            left = list(self.chips.values())
            (left[min(i, len(left) - 1)].x if left else self.field or self.plus).setFocus()

    def _save(self, words: list[str]):
        if words == self.words():
            return
        self.host.settings.my_words = ", ".join(words)
        self.host.settings.save()
        self._build()
        SHARED.words.emit(self)
        self.host.changed("speech")
        self.changed.emit()


# ---------------------------------------------------------------- fixes
class _Fix(_Press):
    """One fix: what I hear, an arrow, what I write. A click edits it, ✕ removes it."""

    def __init__(self, wrong: str, right: str, edit, remove, parent=None):
        super().__init__(parent)
        self.wrong, self.right, self.fresh = wrong, right, False
        self.setAccessibleName(f"{wrong}, пиша {right}")
        self.setToolTip("Натисни, за да го промениш")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.clicked.connect(lambda: edit(self.wrong))
        self.x = IconButton("close", f"Махни „{wrong}“", 24, "t3", lambda: remove(self.wrong), self)

    def sizeHint(self):
        return QSize(200, T.px(30))

    minimumSizeHint = sizeHint

    def resizeEvent(self, e):
        self.x.move(self.width() - 26, (self.height() - 24) // 2)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        if self.underMouse() or self.ring or self.fresh:
            p.setPen(Qt.NoPen)
            p.setBrush(T.c("raised" if self.underMouse() or self.ring else "airWash"))
            p.drawRoundedRect(r, 9, 9)
        if self.ring:
            self.paint_ring(p, 8)
        end = r.width() - 30
        mid = 8 + min(T.px(200), (end - 8) * .44)
        for text, color, x0, x1 in ((self.wrong, "t2", 8, mid), (self.right, "t1", mid + 30, end)):
            p.setFont(T.font("meta", 500 if color == "t1" else None))
            p.setPen(T.c(color))
            p.drawText(QRectF(x0, 0, x1 - x0, r.height()), Qt.AlignVCenter | Qt.AlignLeft,
                       p.fontMetrics().elidedText(text, Qt.ElideRight, int(x1 - x0)))
        icons.paint(p, "arrow", "t3", mid + 14, r.height() / 2, 16)


class _FixForm(QWidget):
    """Two fields: what I hear and what to write instead."""
    done = Signal(str, str)
    cancelled = Signal()
    pasted = Signal(dict)

    def __init__(self, wrong: str = "", right: str = "", parent=None):
        super().__init__(parent)
        self.a = Field("Чувам", name="Какво чувам погрешно", height=34)
        self.b = Field("Пиша", name="Какво да пиша вместо него", height=34)
        self.a.setText(wrong)
        self.b.setText(right)
        self.ok = Button("Запази" if wrong else "Добави", "quiet", size=30, click=self._ok)
        self.no = Button("Откажи", "ghost", size=30, click=self.cancelled.emit)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 8)
        lay.setSpacing(8)
        top, low = QHBoxLayout(), QHBoxLayout()
        top.setSpacing(6)
        low.setSpacing(4)
        top.addWidget(self.a, 1)
        top.addWidget(_Arrow())
        top.addWidget(self.b, 1)
        low.addWidget(self.ok)
        low.addWidget(self.no)
        low.addStretch(1)
        lay.addLayout(top)
        lay.addLayout(low)
        esc = _Esc(self, self.cancelled.emit)
        for f in (self.a, self.b):
            f.installEventFilter(esc)
            f.installEventFilter(self)
            f.textChanged.connect(self._check)
            f.returnPressed.connect(self._enter)
        self._check()

    def eventFilter(self, w, e):
        # A list copied from somewhere („чуто → правилно“, one per line) goes in as a whole.
        if w in (self.a, self.b) and e.type() == QEvent.KeyPress and e.matches(QKeySequence.Paste):
            many = voice.parse_corrections(QGuiApplication.clipboard().text())
            if many:
                self.pasted.emit(many)
                return True
        return False

    def fields(self) -> list[QWidget]:
        return [self.a, self.b, self.ok, self.no]

    def _ready(self) -> bool:
        a, b = self.a.text().strip(), self.b.text().strip()
        return bool(a and b and a != b)

    def _check(self):
        self.ok.setEnabled(self._ready())

    def _enter(self):
        if self._ready():
            self._ok()
        else:
            (self.b if self.a.text().strip() else self.a).setFocus()

    def _ok(self):
        self.done.emit(self.a.text(), self.b.text())


class _Arrow(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(18, 18)

    def paintEvent(self, _):
        icons.paint(QPainter(self), "arrow", "t3", 9, 9, 16)


class FixesEditor(QWidget):
    """„Поправки“: what was heard -> what to write, the newest first."""
    changed = Signal()

    def __init__(self, host, short: int = 0, parent=None):
        """short: show only the first N, with a button for the rest."""
        super().__init__(parent)
        self.host, self.short = host, short
        self.open = not short
        self.fixes: dict[str, str] = {}
        self.fresh: set[str] = set()                    # learned while this window is open
        self.form: _FixForm | None = None
        self.editing: str | None = None                 # the fix in the form; "" = a new one
        self.gone: tuple[str, str, dict] | None = None  # the last one removed, and how it was
        self.rows: dict[str, _Fix] = {}

        self.search = Field("Търси", icon="search", name="Търси в поправките", height=34)
        self.search.textChanged.connect(self._filter)
        self.search.installEventFilter(_Esc(self, self._esc_search))
        self.none = Para("", role="meta", color="t3")
        self.undo = QWidget()
        u = QHBoxLayout(self.undo)
        u.setContentsMargins(8, 0, 0, 0)
        u.setSpacing(6)
        self.undo_text = Line("", "meta", "t2")
        u.addWidget(self.undo_text, 1)
        self.back_button = Button("Върни", "ghost", size=28, click=self.put_back)
        u.addWidget(self.back_button)
        self.undo_timer = QTimer(self)
        self.undo_timer.setSingleShot(True)
        self.undo_timer.timeout.connect(self._forget_removed)

        self.list = QVBoxLayout()
        self.list.setSpacing(0)
        foot = QHBoxLayout()
        foot.setSpacing(4)
        self.plus = Button("Добави", "ghost", "plus", size=30, click=lambda: self.edit(""))
        self.plus.setAccessibleName("Добави поправка")
        self.more = Button("", "ghost", "down", size=30, click=self.toggle)
        foot.addWidget(self.plus)
        foot.addWidget(self.more)
        foot.addStretch(1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        for w in (self.search, self.none, self.undo):
            lay.addWidget(w)
        lay.addLayout(self.list)
        lay.addLayout(foot)
        self.setAccessibleName("Поправки")
        SHARED.fixes.connect(self._saved_elsewhere)
        self.reload()

    # ------------------------------------------------------------ data
    def count(self) -> int:
        return len(self.fixes)

    def reload(self):
        self.fixes = voice.load_corrections()
        self._build()

    def _saved_elsewhere(self, who):
        if who is not self:
            self.reload()

    def showEvent(self, e):
        self.reload()
        super().showEvent(e)

    def learn(self, fixes: dict[str, str]) -> None:
        """Add fixes learned from a read sentence and save them."""
        out = dict(self.fixes)
        for wrong, right in fixes.items():
            if out.get(wrong) != right:
                out.pop(wrong, None)                    # to the end: it is the newest now
                out = put_fix(out, wrong, right)
                self.fresh.add(wrong)
        self._save(out)

    def remove(self, wrong: str):
        if wrong not in self.fixes:
            return
        order = list(self.rows)
        i = order.index(wrong) if wrong in order else 0
        focused = self.rows.get(wrong) is not None and self.rows[wrong].x.hasFocus()
        self.gone = (wrong, self.fixes[wrong], dict(self.fixes))
        self._save({w: r for w, r in self.fixes.items() if w != wrong})
        self.undo_timer.start(UNDO_MS)
        if focused:
            left = [r for r in self.rows.values() if r.isVisibleTo(self)]
            (left[min(i, len(left) - 1)].x if left else self.plus).setFocus()

    def put_back(self):
        """Undo the last removal, in its old place."""
        if self.gone is None:
            return
        wrong, right, before = self.gone
        self.gone = None
        kept = {w: self.fixes.get(w, r) for w, r in before.items() if w in self.fixes or w == wrong}
        self._save({**kept, **{w: r for w, r in self.fixes.items() if w not in kept}})

    def _forget_removed(self):
        self.gone = None
        self.undo.hide()

    def _save(self, fixes: dict[str, str]):
        if list(fixes.items()) != list(self.fixes.items()):
            self.fixes = fixes
            voice.save_corrections(fixes)
            self._build()
            SHARED.fixes.emit(self)
            self.host.changed("speech")
            self.changed.emit()
        else:
            self._build()

    # ------------------------------------------------------------ what is shown
    def toggle(self):
        self.open = not self.open
        self.search.clear()
        self._build()
        if self.open:
            self.search.setFocus()

    def _esc_search(self):
        if self.search.text():
            self.search.clear()
        elif self.short:
            self.toggle()
            self.more.setFocus()

    def _build(self):
        names = list(reversed(self.fixes))
        if not self.open:
            names = names[:self.short]
        for w in [w for w, r in self.rows.items() if w not in names or r.right != self.fixes[w]]:
            row = self.rows.pop(w)
            self.list.removeWidget(row)
            row.hide()
            row.deleteLater()
        if self.form is not None:
            self.list.removeWidget(self.form)           # _place_form puts it back
        rows = {}
        for i, w in enumerate(names):
            row = self.rows.get(w) or _Fix(w, self.fixes[w], self.edit, self.remove)
            if row.fresh != (w in self.fresh):
                row.fresh = w in self.fresh
                row.update()
            rows[w] = row
            if self.list.indexOf(row) != i:
                self.list.removeWidget(row)
                self.list.insertWidget(i, row)
        self.rows = rows
        rest = len(self.fixes) - self.short
        self.search.setVisible(self.open and len(self.fixes) > 8)
        self.more.setVisible(bool(self.short) and rest > 0)
        self.more.set("По-малко" if self.open else f"Още {rest}", "up" if self.open else "down")
        self.undo.setVisible(self.gone is not None)
        if self.gone is not None:
            self.undo_text.set(f"Махнах „{self.gone[0]}“")
        self._place_form()
        self._filter()
        self._order()
        self.updateGeometry()

    def _order(self):
        """Tab goes as the eye does."""
        out = [self.search, self.back_button]
        for w, row in self.rows.items():
            out += [row, row.x]
            if self.form is not None and w == self.editing:
                out += self.form.fields()
        if self.form is not None and not self.editing:
            out[2:2] = self.form.fields()
        _in_order(*out, self.plus, self.more)

    def _filter(self):
        q = self.search.text() if self.open else ""
        shown = 0
        for w, row in self.rows.items():
            on = match_fix(q, w, row.right)
            shown += on
            row.setVisible(on and w != self.editing)
        self.none.setVisible(not shown and self.form is None)
        self.none.set(f"Няма поправка с „{_short(q.strip())}“." if q.strip() else
                      "Още няма. Ако все бъркам някоя дума, добави как я чувам и как да я пиша.")

    # ------------------------------------------------------------ add and change
    def edit(self, wrong: str = ""):
        """Open the form: for a new fix, or for one of the list."""
        self._close_form()
        self.editing = wrong
        self.form = _FixForm(wrong, self.fixes.get(wrong, ""))
        self.form.done.connect(self._form_done)
        self.form.pasted.connect(self._form_pasted)
        self.form.cancelled.connect(self._cancel)
        self._place_form()
        self._filter()
        self._order()
        f = self.form.b if wrong else self.form.a
        f.setFocus()
        f.selectAll()

    def _place_form(self):
        if self.form is None:
            self.plus.show()
            return
        at = list(self.rows).index(self.editing) + 1 if self.editing in self.rows else 0
        self.list.removeWidget(self.form)
        self.list.insertWidget(at, self.form)
        self.plus.setVisible(bool(self.editing))

    def _close_form(self):
        if self.form is not None:
            self.list.removeWidget(self.form)
            self.form.hide()
            self.form.deleteLater()
        self.form, self.editing = None, None

    def _cancel(self):
        was = self.editing
        self._close_form()
        self._build()
        (self.rows.get(was) or self.plus).setFocus()

    def _form_done(self, wrong: str, right: str):
        was = self.editing or ""
        self._close_form()
        self.gone = None
        self._save(put_fix(self.fixes, wrong, right, was))
        if not was:
            self.edit("")                               # ready for the next one
        elif " ".join(wrong.split()) in self.rows:
            self.rows[" ".join(wrong.split())].setFocus()

    def _form_pasted(self, many: dict):
        self._close_form()
        out = dict(self.fixes)
        for w, r in many.items():
            out = put_fix(out, w, r)
        self._save(out)
        self.plus.setFocus()
