"""The check-up page: what works, what is missing, one button to fix each thing.

What needs the person stands on top, on a dotted path that is not flown yet; everything that works
is behind the wing on one solid line. While it checks, the wing climbs that line.

The page has no margins and does not scroll by itself: put it in a `Scroll`.
"""
from __future__ import annotations

import threading
import time

from PySide6.QtCore import Property, QEasingCurve, QEvent, QPointF, QPropertyAnimation, Qt, QTimer, Signal
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from .. import checks
from ..checks import Result
from . import icons
from .theme import T
from .widgets import Button, Copy, Line, Para, follow_theme, ms

AXIS = 11            # x of the line
TEXT = 34            # x of the words
WIDEST = 720

# What the button's row says after it has sent the person somewhere else.
AFTER = {"login": "Влез в прозореца, който се отвори, и се върни тук.",
         "install": "Инсталирай го по страницата, която се отвори, и се върни тук.",
         "mac": "Включи Airglide в списъка, който се отвори, и се върни тук."}


class Problem(QWidget):
    """Something that needs the person: what, what it means, and the button that fixes it."""

    def __init__(self, result: Result, strong: bool, press, parent=None):
        super().__init__(parent)
        self.tone = result.state
        self.action = result.action
        lay = QHBoxLayout(self)
        lay.setContentsMargins(TEXT, 11, 0, 11)
        lay.setSpacing(24)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.title = Para(result.title, role="bar")
        self.why = Para(result.why, role="meta", color="t2")
        words.addStretch(1)
        words.addWidget(self.title)
        words.addWidget(self.why)
        words.addStretch(1)
        lay.addLayout(words, 1)
        kind = "primary" if strong else "quiet"
        if result.action.startswith("copy:"):
            text = result.action.partition(":")[2]
            self.button = Copy(text, result.button, kind, 34)
            self.button.setToolTip(text)
        else:
            self.button = Button(result.button, kind, size=34)
            self.button.clicked.connect(lambda: press(self.action))
        lay.addWidget(self.button, 0, Qt.AlignVCenter)

    def busy(self, text: str) -> None:
        self.button.set(text)
        self.button.setEnabled(False)

    def point(self) -> float:
        return self.title.y() + T.line("bar") / 2


class Good(QWidget):
    """Something that works (or is still being checked), on one quiet line."""

    def __init__(self, name: str, fact: str, state: str, parent=None):
        super().__init__(parent)
        self.tone = state
        lay = QHBoxLayout(self)
        lay.setContentsMargins(TEXT, 0, 0, 0)
        lay.setSpacing(20)
        self.name = Line(name, "label", "t1" if state == "ok" else "t2")
        self.fact = Para(fact, role="meta", color="t3")
        self.fall = QVBoxLayout()            # lowers the smaller text onto the name's baseline
        self.fall.addWidget(self.fact)
        self.fall.addStretch(1)
        lay.addWidget(self.name, 0, Qt.AlignTop)
        lay.addLayout(self.fall, 1)
        self._dress()
        follow_theme(self, self._dress)

    def _dress(self):
        gap = round((T.px(34) - T.line("label")) / 2)
        self.layout().setContentsMargins(TEXT, gap, 0, gap)
        self.fall.setContentsMargins(0, T.px(2), 0, 0)

    def set_column(self, w: int):
        self.name.setFixedWidth(w)

    def point(self) -> float:
        return self.name.y() + T.line("label") / 2


class Track(QWidget):
    """The rows and the line they stand on. `climb` 0..1 is how far up the wing has come."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(0)
        self.rows: list[QWidget] = []
        self.head = QWidget()
        h = QHBoxLayout(self.head)
        h.setContentsMargins(TEXT, 14, 0, 6)
        self.count = Line("", "metaStrong", "t2")
        self.when = Line("", "meta", "t3")
        h.addWidget(self.count)
        h.addWidget(self.when, 1)
        self.lay.addWidget(self.head)
        self._k = 1.0
        self._anim = QPropertyAnimation(self, b"climb", self)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        follow_theme(self, self._columns)

    def _get(self):
        return self._k

    def _set(self, v):
        self._k = v
        self.update(0, 0, TEXT, self.height())

    climb = Property(float, _get, _set)

    def fly(self, k: float, time_ms: int = 420):
        self._anim.stop()
        self._anim.setDuration(ms(time_ms))
        self._anim.setStartValue(self._k)
        self._anim.setEndValue(k)
        self._anim.start()

    def set_rows(self, problems: list[QWidget], good: list[QWidget]):
        for w in self.rows:
            self.lay.removeWidget(w)
            if w not in problems and w not in good:
                w.hide()
                w.deleteLater()
        self.rows = [*problems, *good]
        for i, w in enumerate(problems):
            self.lay.insertWidget(i, w)
        for w in good:
            self.lay.addWidget(w)
        for w in self.rows:
            w.show()
        # Tab goes down the page, in whatever order the rows were made.
        for a, b in zip(problems, problems[1:]):
            QWidget.setTabOrder(a.button, b.button)
        self._columns()

    def _columns(self):
        good = [w for w in self.rows if isinstance(w, Good)]
        col = max((w.name.wanted() for w in good), default=0)
        for w in good:
            w.set_column(col)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        at = [(w.y() + w.point(), w.tone) for w in self.rows]
        slot = self.head.y() + self.count.y() + self.count.height() / 2
        low = max([y for y, t in at if y > slot], default=slot)
        nose = low + (slot - low) * self._k
        air = T.c("air")
        # Ahead of the wing: the path that is still to be flown.
        top = min([y for y, _ in at], default=slot)
        p.setPen(Qt.NoPen)
        p.setBrush(T.c("t3"))
        y = nose - 17
        while y > top + 9:
            if all(abs(y - q) > 8 for q, _ in at):
                p.drawEllipse(QPointF(AXIS, y), .9, .9)
            y -= 6
        p.setPen(QPen(air, 2, Qt.SolidLine, Qt.RoundCap))
        if low > nose + 14:
            p.drawLine(QPointF(AXIS, nose + 13), QPointF(AXIS, low))
        for y, tone in at:
            if tone in ("warn", "bad"):
                p.setPen(QPen(T.c(tone), 2))
                p.setBrush(T.c("win"))
                p.drawEllipse(QPointF(AXIS, y), 5, 5)
                if tone == "bad":        # a different shape too, not only a colour
                    p.drawLine(QPointF(AXIS - 2, y - 2), QPointF(AXIS + 2, y + 2))
                    p.drawLine(QPointF(AXIS - 2, y + 2), QPointF(AXIS + 2, y - 2))
                continue
            p.setPen(QPen(T.c("win"), 2))
            p.setBrush(air if tone == "ok" else T.c("t3"))
            r = 4.4 if tone == "ok" else 3.4
            p.drawEllipse(QPointF(AXIS, y), r, r)
        icons.paint_wing(p, AXIS, nose, 26, air, -64)


class Invite(QWidget):
    """All of it at once: say something and see how far it gets."""

    def __init__(self, click, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(TEXT, 0, 0, 0)
        lay.setSpacing(24)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(Para("Пробвай всичко наведнъж", role="label"))
        words.addWidget(Para("Натисни „Говори“ и кажи „колко е часът“. Чуя ли те, ще ти отговоря.", role="meta", color="t2"))
        lay.addLayout(words, 1)
        self.button = Button("Говори", "quiet", "mic", size=34, click=click)
        lay.addWidget(self.button, 0, Qt.AlignVCenter)
        follow_theme(self)

    def paintEvent(self, _):
        icons.paint(QPainter(self), "wave", "t2", AXIS, T.line("label") / 2 + 1, 18)


class CheckPage(QWidget):
    problems = Signal(int)          # how many things need the person
    fixed = Signal(str, str, str)   # check id, what to tell the host, the error

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        self.results: dict[str, Result] = {}
        self.waiting: set[str] = set()       # asked, not answered yet
        self.done = 0.0                      # when the last whole run ended (time.time())
        self._loud = False                   # the run the person sees going on
        self._settled = True                 # its first results are already sorted
        self._runs: dict[str, int] = {}      # check id -> the run whose answer counts
        self._began = 0.0
        self._order: list[str] = []          # problems, as they are shown
        self._rows: dict[str, tuple] = {}    # check id -> (what it shows, its widget)
        self._told = -1
        self.runner = checks.Runner()
        self.runner.result.connect(self._on_result)
        self.fixed.connect(self._on_fixed)

        side = QHBoxLayout(self)
        side.setContentsMargins(0, 0, 0, 0)
        column = QWidget()                   # in a wide window the buttons stay near their words
        column.setMaximumWidth(WIDEST)
        side.addWidget(column, 1000)
        side.addStretch(1)
        lay = QVBoxLayout(column)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        top = QHBoxLayout()
        top.setSpacing(24)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.title = Para("Проверка", role="title")
        self.sub = Para("", role="ui", color="t2")
        words.addWidget(self.title)
        words.addWidget(self.sub)
        top.addLayout(words, 1)
        self.again = Button("Провери пак", "quiet", "retry", size=34, click=self.start)
        top.addWidget(self.again, 0, Qt.AlignTop)
        lay.addLayout(top)
        lay.addSpacing(16)
        self.track = Track()
        lay.addWidget(self.track)
        lay.addSpacing(24)
        self.invite = Invite(lambda: self.host.talk())
        lay.addWidget(self.invite)
        lay.addSpacing(20)
        foot = QHBoxLayout()
        foot.setContentsMargins(TEXT, 0, 0, 0)
        foot.setSpacing(16)
        foot.addWidget(Para("Ако търсиш помощ, прати това. Без ключове и лични данни.", role="meta", color="t3"),
                       1, Qt.AlignVCenter)
        self.copy = Copy(self.report, "Копирай за помощ", size=34)
        foot.addWidget(self.copy, 0, Qt.AlignVCenter)
        lay.addLayout(foot)
        lay.addStretch(1)

        self._settle_timer = QTimer(self, singleShot=True, interval=1500)
        self._settle_timer.timeout.connect(self._settle)
        self._poll = QTimer(self, interval=1000)     # what is still loading
        self._poll.timeout.connect(self._look_again)

    # ------------------------------------------------------------ running
    def start(self) -> None:
        """Run every check again (off the interface thread)."""
        if self._loud and time.monotonic() - self._began < .5:
            return                           # shown and asked for at the same moment
        self._loud, self._settled = True, False
        self.again.setEnabled(False)
        self.title.set("Проверявам…")
        self.sub.set("Отнема няколко секунди.")
        self.track.count.set("")
        self.track.when.set("")
        self.track.head.show()
        self.track._anim.stop()
        self.track.climb = 0.0
        self._ask(None)
        if not self.results:
            self._show()

    def refresh(self) -> None:
        """The same without a word: only what has changed changes."""
        if not self._loud:
            self._ask(None)

    def _ask(self, ids) -> None:
        which = [c for c in checks.CHECKS if ids is None or c.id in ids]
        self._began = time.monotonic()
        self.waiting |= {c.id for c in which}
        n = self.runner.start(self.host, which)
        for c in which:
            self._runs[c.id] = n
        self._settle_timer.start()

    def _on_result(self, n: int, cid: str, r) -> None:
        if self._runs.get(cid) != n:
            return                           # an older run
        self.waiting.discard(cid)
        if r is None:
            self.results.pop(cid, None)
        else:
            self.results[cid] = r
        if not self.waiting:
            self._settle()
        elif self._loud and not self._settled:
            self._progress()
            self._show()
        elif not self._settle_timer.isActive():
            self._settle()                   # a late one

    def _settle(self) -> None:
        """Sort: problems on top. Late answers go under the ones already there, so that no button
        moves away from under the pointer."""
        self._settle_timer.stop()
        rank = {c.id: i for i, c in enumerate(checks.CHECKS)}
        now = sorted((i for i, r in self.results.items() if r.problem),
                     key=lambda i: (self.results[i].state != "bad", rank.get(i, 99)))
        keep = [i for i in self._order if i in now] if self._settled else []
        self._order = keep + [i for i in now if i not in keep]
        self._settled = True
        if not self.waiting:
            if self._loud:
                self.track.fly(1.0, 520)
            self._loud = False
            self.done = time.time()
            self.again.setEnabled(True)
        self._show()
        self._say()
        waits = any(r.state == "wait" for r in self.results.values())
        if waits and self.isVisible():
            self._poll.start()
        elif not waits:
            self._poll.stop()

    def _say(self) -> None:
        if self._loud:
            self._progress()
            left = [c.name for c in checks.CHECKS if c.id in self.waiting]
            self.sub.set("Остава: " + ", ".join(left[:2]) + (" и още" if len(left) > 2 else "") + ".")
            return
        known = list(self.results.values())
        title, sub = checks.verdict(known)
        self.title.set(title)
        self.sub.set(sub)
        good = sum(r.state == "ok" for r in known)
        self.track.count.set(f"Работят {checks.things(good)}" if good != 1 else "Работи едно нещо")
        at = time.localtime(self.done)
        self.track.when.set(f"проверено в {at.tm_hour}:{at.tm_min:02d}" if self.done else "")
        self.track.head.setVisible(good > 0)
        n = sum(r.problem for r in known)
        self.invite.button.set(kind="quiet" if n else "warm")
        if n != self._told and not self.waiting:
            self._told = n
            self.problems.emit(n)

    def _progress(self) -> None:
        total = len(checks.CHECKS)
        n = total - len(self.waiting)
        self.track.fly(n / total * .9, 260)
        self.track.count.set(f"Проверени {n} от {total}")

    def _look_again(self) -> None:
        if self.isVisible() and not self.waiting:
            self._ask({i for i, r in self.results.items() if r.state == "wait"})

    # ------------------------------------------------------------ showing
    def _show(self) -> None:
        shown = self._order if self._settled else [i for i in self._order if i in self._rows]
        had = self.focusWidget() if self.isAncestorOf(self.focusWidget() or self) else None
        lost = next((i for i, (_, w) in self._rows.items() if had is not None and w.isAncestorOf(had)), "")
        ring = bool(getattr(had, "ring", False))
        problems, good, rows = [], [], {}
        for i in shown:
            r = self.results.get(i)
            if r is None or not r.problem:
                continue
            key = (r, i == shown[0])
            old = self._rows.get(i)
            w = old[1] if old and old[0] == key else Problem(r, key[1], lambda a, i=i: self._press(i, a))
            rows[i] = (key, w)
            problems.append(w)
        for c in checks.CHECKS:
            if c.id in rows:
                continue
            r = self.results.get(c.id)
            if r is None and c.id not in self.waiting:
                continue                     # it does not apply here
            if r is None or r.problem:       # not sorted yet: nothing alarming until all is known
                key = (c.name, "проверявам…", "wait")
            else:
                key = (r.title, r.fact + ("…" if r.state == "wait" else ""), r.state)
            old = self._rows.get(c.id)
            w = old[1] if old and old[0] == key else Good(*key)
            rows[c.id] = (key, w)
            good.append(w)
        self._rows = rows
        self.track.set_rows(problems, good)
        if lost and lost in rows and isinstance(rows[lost][1], Problem):
            rows[lost][1].button.setFocus(Qt.TabFocusReason if ring else Qt.OtherFocusReason)
        elif lost and ring:
            (problems[0].button if problems else self.again).setFocus(Qt.TabFocusReason)

    def report(self) -> str:
        return checks.report([self.results[c.id] for c in checks.CHECKS if c.id in self.results], self.done or None)

    # ------------------------------------------------------------ fixing
    def _busy(self, cid: str, text: str) -> None:
        _, w = self._rows[cid]
        if isinstance(w, Problem):
            w.busy(text)
            self._rows[cid] = (None, w)      # show it anew when the answer comes, even if it is the same

    def _press(self, cid: str, action: str) -> None:
        if action == "retry":
            self._busy(cid, "Проверявам…")
            self._ask({cid})
        elif action in checks.SLOW:
            self._busy(cid, checks.SLOW[action].capitalize() + "…")
            threading.Thread(target=self._fix, args=(cid, action), daemon=True).start()
        elif not checks.go(self.host, action):
            r = self.results[cid]
            self._put(cid, Result(r.state, r.title, why="Не успях да го отворя. Направи го ръчно и опитай пак.",
                                  button="Опитай пак", action="retry"))
        elif (after := AFTER.get(action.partition(":")[0])):
            r = self.results[cid]
            self._put(cid, Result(r.state, r.title, why=after, button="Готово, провери", action="retry"))

    def _put(self, cid: str, r: Result) -> None:
        self.results[cid] = r
        self._show()

    def _fix(self, cid: str, action: str) -> None:
        what = error = ""
        try:
            what = checks.fix(self.host, action)
        except Exception as e:
            error = checks.scrub(str(e) or type(e).__name__)[:140]
        try:
            self.fixed.emit(cid, what, error)
        except RuntimeError:                 # the window closed meanwhile
            pass

    def _on_fixed(self, cid: str, what: str, error: str) -> None:
        if what and not error:
            self.host.changed(what)
        r = self.results.get(cid)
        if error and r is not None and r.problem:
            self._put(cid, Result(r.state, r.title, why=f"Не стана: {error}", button="Опитай пак", action=r.action))
        else:
            self._ask({cid})

    # ------------------------------------------------------------ coming back to it
    def showEvent(self, e):
        super().showEvent(e)
        self.window().installEventFilter(self)
        if not self.done and not self.waiting:
            self.start()
        elif time.time() - self.done > 5:
            self.refresh()
        elif any(r.state == "wait" for r in self.results.values()):
            self._poll.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._poll.stop()

    def eventFilter(self, obj, e):
        # Back from the terminal or from the system's settings: maybe it is fixed now.
        if e.type() == QEvent.WindowActivate and self.isVisible() and self.done and time.time() - self.done > 2 \
                and any(r.problem for r in self.results.values()):
            self.refresh()
        return super().eventFilter(obj, e)
