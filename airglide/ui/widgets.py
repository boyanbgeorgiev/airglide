"""The controls, painted by hand so they look the same on every desktop: text, buttons, switches,
menus, rows. All of them take colours and sizes from `theme.T` and redraw when it changes.
"""
from __future__ import annotations

import re
import weakref

import shiboken6
from PySide6.QtCore import (Property, QEasingCurve, QEvent, QPoint, QPointF, QPropertyAnimation, QRectF, QSize, Qt,
                            QTimer, Signal)
from PySide6.QtGui import (QAction, QColor, QFontMetricsF, QGuiApplication, QPainter, QPainterPath, QPen,
                           QTextCharFormat, QTextLayout, QTextOption)
from PySide6.QtWidgets import (QAbstractButton, QFrame, QHBoxLayout, QLineEdit, QMenu, QScrollArea, QScrollBar, QSizePolicy,
                               QVBoxLayout, QWidget)

from . import icons
from .theme import T, mix

KEYBOARD = (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)


def ms(n: int) -> int:
    """How long a small movement takes; almost nothing with "less motion"."""
    return min(n, 60) if T.calm else n


_followers: list = []


def follow_theme(w: QWidget, fn=None) -> None:
    """Redraw (and lay out again: the text size may have changed) when the theme changes. fn: a
    method of w to call instead. Holds w weakly, so windows can go away."""
    if not _followers:
        T.changed.connect(_theme_changed)
    _followers.append((weakref.ref(w), getattr(fn, "__name__", "")))


def _theme_changed() -> None:
    alive = []
    for ref, name in _followers:
        w = ref()
        if w is None or not shiboken6.isValid(w):
            continue
        alive.append((ref, name))
        if name:
            getattr(w, name)()
        else:
            w.updateGeometry()
            w.update()
    _followers[:] = alive


def split_keys(label: str) -> list[str]:
    """"Meta+Alt+G" -> its keys; the Mac's "⌥⌘G" too."""
    if "+" in label.strip("+"):
        return [k.strip() for k in label.split("+") if k.strip()]
    m = re.match(r"^([⌃⌥⇧⌘]+)\s*(.*)$", label)
    return [*m.group(1), *([m.group(2)] if m.group(2) else [])] if m else [label]


# ---------------------------------------------------------------- keycaps
def keys_width(keys: list[str]) -> int:
    fm = T.fm("key")
    return sum(max(T.px(20), fm.horizontalAdvance(k) + T.px(12)) for k in keys) + 3 * (len(keys) - 1) if keys else 0


def paint_keys(p: QPainter, keys: list[str], x: float, cy: float, fill: QColor | None = None,
               ink: QColor | None = None) -> float:
    """Keycaps from x on, centred on cy. Returns where they end."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    f = T.font("key")
    p.setFont(f)
    fm, h = T.fm("key"), T.px(20)
    for i, k in enumerate(keys):
        w = max(h, fm.horizontalAdvance(k) + T.px(12))
        r = QRectF(x, round(cy - h / 2), w, h)
        p.setPen(Qt.NoPen)
        if fill is None:              # a cap standing on a surface; inside a button it is flat
            p.setBrush(T.c("hair"))
            p.drawRoundedRect(r.translated(0, 1), 6, 6)
        p.setBrush(fill or T.c("raised"))
        p.drawRoundedRect(r, 6, 6)
        p.setPen(ink or T.c("t2"))
        p.drawText(r, Qt.AlignCenter, k)
        x += w + 3
    p.restore()
    return x - 3 if keys else x


class Keys(QWidget):
    """A key combination and, after it, what it does: [Meta][Space] говори."""

    def __init__(self, label: str, text: str = "", big: bool = False, parent=None):
        super().__init__(parent)
        self.keys, self.text = split_keys(label), text
        self.setAccessibleName(f"{label} {text}".strip())
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        follow_theme(self)

    def set_label(self, label: str):
        if split_keys(label) != self.keys:
            self.keys = split_keys(label)
            self.setAccessibleName(f"{label} {self.text}".strip())
            self.updateGeometry()
            self.update()

    def set_text(self, text: str):
        if text != self.text:
            self.text = text
            self.setAccessibleName(f"{'+'.join(self.keys)} {text}".strip())
            self.updateGeometry()
            self.update()

    def sizeHint(self):
        w = keys_width(self.keys) + (7 + T.fm("meta").horizontalAdvance(self.text) + 1 if self.text else 0)
        return QSize(w, T.px(24))

    minimumSizeHint = sizeHint

    def paintEvent(self, _):
        p = QPainter(self)
        x = paint_keys(p, self.keys, 0, self.height() / 2)
        if self.text:
            p.setFont(T.font("meta"))
            p.setPen(T.c("t3"))
            p.drawText(QRectF(x + 7, 0, self.width() - x, self.height()), Qt.AlignVCenter | Qt.AlignLeft, self.text)


# ---------------------------------------------------------------- text
class Line(QWidget):
    """One line of text that ends in "…" when it does not fit. Changes with a short fade."""

    def __init__(self, text: str = "", role: str = "ui", color: str = "t1", parent=None, align=Qt.AlignLeft,
                 tnum: bool = False):
        super().__init__(parent)
        self.role, self.color, self.align, self.tnum = role, color, align, tnum
        self._text, self._old, self._k = text, "", 1.0
        self._anim = QPropertyAnimation(self, b"fade", self)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.setAccessibleName(text)
        follow_theme(self)

    def text(self) -> str:
        return self._text

    def set(self, text: str, color: str | None = None, role: str | None = None, fade: bool = False):
        if color is not None and color != self.color or role is not None and role != self.role:
            self.color, self.role = color or self.color, role or self.role
            self.updateGeometry()
            self.update()
        if text == self._text:
            return
        if fade and self.isVisible() and not T.calm:
            self._old = self._text
            self._anim.stop()
            self._anim.setDuration(120)
            self._anim.setStartValue(0.0)
            self._anim.setEndValue(1.0)
            self._anim.start()
        else:
            self._old, self._k = "", 1.0
        self._text = text
        self.setAccessibleName(text)
        self._tip()
        self.updateGeometry()
        self.update()

    def _get(self):
        return self._k

    def _set(self, v):
        self._k = v
        self.update()

    fade = Property(float, _get, _set)

    def _tip(self):
        cut = T.fm(self.role).horizontalAdvance(self._text) > self.width() + 1
        self.setToolTip(self._text if cut else "")

    def resizeEvent(self, e):
        self._tip()
        super().resizeEvent(e)

    def wanted(self) -> int:
        return QFontMetricsF(T.font(self.role, tnum=self.tnum)).horizontalAdvance(self._text).__ceil__() + 1

    def sizeHint(self):
        return QSize(self.wanted(), T.line(self.role))

    def minimumSizeHint(self):
        return QSize(min(self.wanted(), 24), T.line(self.role))

    def paintEvent(self, _):
        p = QPainter(self)
        f = T.font(self.role, tnum=self.tnum)
        p.setFont(f)
        fm = p.fontMetrics()
        for text, k in ((self._old, 1 - self._k), (self._text, self._k)):
            if text and k > 0:
                p.setPen(T.c(self.color, T.c(self.color).alphaF() * k))
                p.drawText(self.rect(), int(Qt.AlignVCenter | self.align), fm.elidedText(text, Qt.ElideRight, self.width()))


class Para(QWidget):
    """Wrapped text with a set line height. Pieces can have their own colour or weight:
    para.set("Спирам сам, ", ("когато замълчиш", "sunText", 600))."""

    def __init__(self, *spans, role: str = "ui", color: str = "t1", parent=None, align=Qt.AlignLeft, lines: int = 0):
        super().__init__(parent)
        self.role, self.color, self.align, self.lines = role, color, align, lines
        self.spans: tuple = ()
        self._done: dict[int, tuple] = {}
        pol = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        pol.setHeightForWidth(True)
        self.setSizePolicy(pol)
        follow_theme(self, self._relayout)
        self.set(*spans)

    def _relayout(self):
        self._done.clear()
        self.updateGeometry()
        self.update()

    def set(self, *spans):
        spans = tuple(s for s in spans if s and (s if isinstance(s, str) else s[0]))
        if spans == self.spans:
            return
        self.spans = spans
        self.setAccessibleName(self.text())
        self._relayout()

    def text(self) -> str:
        return "".join(s if isinstance(s, str) else s[0] for s in self.spans)

    def _lay(self, w: int):
        w = max(20, w)
        if w in self._done:
            return self._done[w]
        lay = QTextLayout(self.text().replace("\n", " "), T.font(self.role))
        opt = QTextOption(self.align)
        opt.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        lay.setTextOption(opt)
        lay.setCacheEnabled(True)
        fmts, at = [], 0
        for s in self.spans:
            text, color, weight = (s, self.color, None) if isinstance(s, str) else (*s, None, None)[:3]
            r = QTextLayout.FormatRange()
            r.start, r.length = at, len(text)
            cf = QTextCharFormat()
            cf.setForeground(T.c(color or self.color))
            if weight:
                cf.setFontWeight(weight)
            r.format = cf
            fmts.append(r)
            at += len(text)
        lay.setFormats(fmts)
        lh, y, n = T.line(self.role), 0.0, 0
        lay.beginLayout()
        while True:
            line = lay.createLine()
            if not line.isValid() or self.lines and n >= self.lines:
                break
            line.setLineWidth(w)
            line.setPosition(QPointF(0, y + (lh - line.height()) / 2))
            y += lh
            n += 1
        lay.endLayout()
        if len(self._done) > 6:
            self._done.clear()
        self._done[w] = (lay, max(int(y + .5), lh))
        return self._done[w]

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w: int) -> int:
        return self._lay(w)[1]

    def sizeHint(self):
        fm = QFontMetricsF(T.font(self.role))
        w = max((fm.horizontalAdvance(ln) for ln in self.text().split("\n")), default=0) + 2
        w = min(int(w) + 1, 520)
        return QSize(w, self.heightForWidth(w))

    def minimumSizeHint(self):
        return QSize(40, T.line(self.role))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setPen(T.c(self.color))
        self._lay(self.width())[0].draw(p, QPointF(0, 0))


# ---------------------------------------------------------------- buttons
class _Press(QAbstractButton):
    """Shared: hover and keyboard-only focus ring."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)
        self.setFocusPolicy(Qt.TabFocus)
        self.ring = False
        follow_theme(self)

    def focusInEvent(self, e):
        self.ring = e.reason() in KEYBOARD or e.reason() == Qt.OtherFocusReason and self.ring
        super().focusInEvent(e)

    def focusOutEvent(self, e):
        self.ring = False
        super().focusOutEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.click()
            return
        super().keyPressEvent(e)

    def paint_ring(self, p: QPainter, radius: float):
        p.setPen(QPen(T.c("air"), 2))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), radius, radius)


class Button(_Press):
    """kind: quiet, primary (cool, the main action), warm (the person's turn), ghost (no fill)."""

    def __init__(self, text: str, kind: str = "quiet", icon: str = "", keys: str = "", size: int = 32, tip: str = "",
                 click=None, parent=None):
        super().__init__(parent)
        self.kind, self.icon_name, self.size_px = kind, icon, size
        self.keys = split_keys(keys) if keys else []
        self.setText(text)
        self.setToolTip(tip)
        self.setAccessibleName(text)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        if click:
            self.clicked.connect(click)

    def set(self, text: str | None = None, icon: str | None = None, kind: str | None = None, tip: str | None = None):
        if text is not None and text != self.text():
            self.setText(text)
            self.setAccessibleName(text)
        if icon is not None:
            self.icon_name = icon
        if kind is not None:
            self.kind = kind
        if tip is not None:
            self.setToolTip(tip)
        self.updateGeometry()
        self.update()

    def _font(self):
        f = T.font("button", 600 if self.kind in ("primary", "warm") else 500)
        if self.size_px >= 40:
            f.setPixelSize(T.px(15))
        return f

    def _parts(self):
        pad = 18 if self.size_px >= 40 else 10 if self.kind == "ghost" else 13
        w = QFontMetricsF(self._font()).horizontalAdvance(self.text())
        icon = 16 if self.icon_name else 0
        return pad, icon, w, keys_width(self.keys)

    def sizeHint(self):
        pad, icon, w, kw = self._parts()
        full = 2 * pad + w + (icon + 7 if icon and self.text() else icon) + (kw + 8 if kw else 0)
        return QSize(int(full + .99), T.px(self.size_px))

    minimumSizeHint = sizeHint

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        off = not self.isEnabled()
        filled = self.kind in ("primary", "warm")
        if off:
            p.setOpacity(.7 if filled else .45)
        r = QRectF(self.rect())
        rad = 12 if self.size_px >= 40 else 10
        ink = {"quiet": "t1", "primary": "onAir", "warm": "onSun", "ghost": "t2"}[self.kind]
        fill = {"quiet": T.c("raised"), "primary": T.c("airFill"), "warm": T.c("sunFill")}.get(self.kind)
        if off and filled:                  # a faded colour hides its own words: „Свалям…“ must stay readable
            fill, ink, filled = T.c("raised"), "t2", False
        hot = self.underMouse() and self.isEnabled()
        if self.kind in ("quiet", "ghost") and hot:
            fill, ink = T.c("hover"), "t1"
        if self.ring:
            self.paint_ring(p, rad)
            r = r.adjusted(4, 4, -4, -4)
            rad -= 3
        if fill:
            p.setPen(Qt.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(r, rad, rad)
            if hot and filled:
                p.setBrush(T.c("over"))
                p.drawRoundedRect(r, rad, rad)
            if self.kind == "warm" and filled and not T.dark:
                p.setPen(QPen(T.c("sunEdge"), 1))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), rad, rad)
        if self.isDown():
            p.setPen(Qt.NoPen)
            p.setBrush(T.c("press"))
            p.drawRoundedRect(r, rad, rad)
        pad, icon, w, kw = self._parts()
        full = w + (icon + 7 if icon and self.text() else icon) + (kw + 8 if kw else 0)
        x, cy = (self.width() - full) / 2, self.height() / 2
        if icon:
            icons.paint(p, self.icon_name, T.c(ink), x + icon / 2, cy, 16)
            x += icon + 7
        p.setFont(self._font())
        p.setPen(T.c(ink))
        p.drawText(QRectF(x, 0, w + 2, self.height()), Qt.AlignVCenter | Qt.AlignLeft, self.text())
        if kw:
            c = T.c(ink)
            cap = QColor(c.red(), c.green(), c.blue(), 26) if filled else T.c("hover")
            paint_keys(p, self.keys, x + w + 8, cy, cap, T.c(ink))


class IconButton(_Press):
    """A square button with only an icon; `tip` is its name for the tooltip and for screen readers."""

    def __init__(self, icon: str, tip: str, size: int = 32, color: str = "t2", click=None, parent=None):
        super().__init__(parent)
        self.icon_name, self.color, self.size_px = icon, color, size
        self.fill = ""               # "sun": the microphone is on
        self.round = False
        self.setFixedSize(size, size)
        self.set(tip=tip)
        if click:
            self.clicked.connect(click)

    def set(self, icon: str | None = None, tip: str | None = None, color: str | None = None, fill: str | None = None):
        if icon is not None:
            self.icon_name = icon
        if color is not None:
            self.color = color
        if fill is not None:
            self.fill = fill
        if tip is not None:
            self.setToolTip(tip)
            self.setAccessibleName(tip)
        self.update()

    def sizeHint(self):
        return QSize(self.size_px, self.size_px)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(.45)
        r = QRectF(self.rect())
        rad = r.height() / 2 if self.round else 10
        hot = self.underMouse() and self.isEnabled()
        fill = {"sun": T.c("sunFill"), "raised": T.c("raised"), "warnWash": T.c("warnWash"),
                "badWash": T.c("badWash")}.get(self.fill)
        ink = T.c({"sun": "onSun"}.get(self.fill, self.color))
        if hot and self.fill in ("", "raised"):
            fill, ink = T.c("hover"), T.c("t1") if self.color in ("t2", "t3") else ink
        if self.ring:
            self.paint_ring(p, rad)
        if fill:
            p.setPen(Qt.NoPen)
            p.setBrush(fill)
            q = r.adjusted(4, 4, -4, -4) if self.ring else r
            p.drawRoundedRect(q, min(rad, q.height() / 2), min(rad, q.height() / 2))
            if self.fill == "sun" and hot:
                p.setBrush(T.c("over"))
                p.drawRoundedRect(q, min(rad, q.height() / 2), min(rad, q.height() / 2))
        if self.isDown():
            p.setPen(Qt.NoPen)
            p.setBrush(T.c("press"))
            p.drawRoundedRect(r, rad, rad)
        icons.paint(p, self.icon_name, ink, r.center().x(), r.center().y(), 20 if self.size_px >= 30 else 16)


class Switch(_Press):
    def __init__(self, on: bool = False, name: str = "", changed=None, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(on)
        self.setAccessibleName(name)
        self._k = 1.0 if on else 0.0
        self.setFixedSize(46, 30)
        self._anim = QPropertyAnimation(self, b"knob", self)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self.toggled.connect(self._go)
        if changed:
            self.clicked.connect(lambda *_: changed(self.isChecked()))

    def _go(self, on):
        self._anim.stop()
        self._anim.setDuration(ms(140))
        self._anim.setStartValue(self._k)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def _get(self):
        return self._k

    def _set(self, v):
        self._k = v
        self.update()

    knob = Property(float, _get, _set)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(.45)
        r = QRectF(4, 4, 38, 22)
        if self.ring:
            self.paint_ring(p, 14)
        p.setPen(Qt.NoPen)
        p.setBrush(mix(T.c("hover"), T.c("airFill"), self._k))
        p.drawRoundedRect(r, 11, 11)
        if self.underMouse():
            p.setBrush(T.c("over"))
            p.drawRoundedRect(r, 11, 11)
        p.setBrush(mix(T.c("t2"), T.c("onAir"), self._k))
        p.drawEllipse(QPointF(r.left() + 11 + 16 * self._k, r.center().y()), 8, 8)


# ---------------------------------------------------------------- choices
class Segmented(QWidget):
    """A few choices side by side. options: (label, value) or (label, value, tooltip)."""
    changed = Signal(object)

    def __init__(self, options: list[tuple], value=None, name: str = "", changed=None, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.TabFocus)
        self.setAttribute(Qt.WA_Hover)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(name)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.options = list(options)
        self.index = next((i for i, o in enumerate(self.options) if o[1] == value), 0)
        self._hot, self._x, self.ring = -1, float(self.index), False
        self._anim = QPropertyAnimation(self, b"thumb", self)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        follow_theme(self)
        if changed:
            self.changed.connect(changed)

    def value(self):
        return self.options[self.index][1] if self.options else None

    def set_value(self, value):
        i = next((i for i, o in enumerate(self.options) if o[1] == value), None)
        if i is not None and i != self.index:
            self._slide(i)

    def _slide(self, i):
        self.index = i
        self._anim.stop()
        self._anim.setDuration(ms(140))
        self._anim.setStartValue(self._x)
        self._anim.setEndValue(float(i))
        self._anim.start()

    def _pick(self, i):
        i = max(0, min(len(self.options) - 1, i))
        if i != self.index:
            self._slide(i)
            self.changed.emit(self.value())

    def _get(self):
        return self._x

    def _set(self, v):
        self._x = v
        self.update()

    thumb = Property(float, _get, _set)

    def _rects(self) -> list[QRectF]:
        fm = QFontMetricsF(T.font("button", 600))
        x, out = 3.0, []
        for o in self.options:
            w = fm.horizontalAdvance(o[0]) + 24
            out.append(QRectF(x, 3, w, T.px(34) - 6))
            x += w
        return out

    def sizeHint(self):
        r = self._rects()
        return QSize(int((r[-1].right() if r else 0) + 3.99), T.px(34))

    minimumSizeHint = sizeHint

    def _at(self, pos) -> int:
        return next((i for i, r in enumerate(self._rects()) if r.contains(QPointF(pos))), -1)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and (i := self._at(e.position())) >= 0:
            self._pick(i)

    def mouseMoveEvent(self, e):
        i = self._at(e.position())
        if i != self._hot:
            self._hot = i
            self.setToolTip(self.options[i][2] if i >= 0 and len(self.options[i]) > 2 else "")
            self.update()

    def leaveEvent(self, e):
        self._hot = -1
        self.update()

    def keyPressEvent(self, e):
        d = {Qt.Key_Left: -1, Qt.Key_Up: -1, Qt.Key_Right: 1, Qt.Key_Down: 1}.get(e.key())
        if d:
            self._pick(self.index + d)
            return
        super().keyPressEvent(e)

    def focusInEvent(self, e):
        self.ring = e.reason() in KEYBOARD
        super().focusInEvent(e)

    def focusOutEvent(self, e):
        self.ring = False
        super().focusOutEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(.45)
        p.setPen(QPen(T.c("air"), 2) if self.ring else Qt.NoPen)
        p.setBrush(T.c("raised"))
        k = 1 if self.ring else 0
        p.drawRoundedRect(QRectF(self.rect()).adjusted(k, k, -k, -k), 11, 11)
        rects = self._rects()
        if not rects:
            return
        i = min(int(self._x), len(rects) - 1)
        j, f = min(i + 1, len(rects) - 1), self._x - i
        x = rects[i].x() + (rects[j].x() - rects[i].x()) * f
        w = rects[i].width() + (rects[j].width() - rects[i].width()) * f
        p.setPen(Qt.NoPen)
        if not T.dark:
            p.setBrush(T.c("hair"))
            p.drawRoundedRect(QRectF(x, 4, w, rects[0].height()), 8, 8)
        p.setBrush(T.c("seg"))
        p.drawRoundedRect(QRectF(x, 3, w, rects[0].height()), 8, 8)
        for i, (r, o) in enumerate(zip(rects, self.options)):
            on = i == self.index
            p.setFont(T.font("button", 600 if on else 500))
            p.setPen(T.c("t1" if on or i == self._hot else "t2"))
            p.drawText(r, Qt.AlignCenter, o[0])


class Menu(QMenu):
    """Our menu for popups inside the app (the tray's is drawn by the desktop)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlag(Qt.FramelessWindowHint)
        self.setWindowFlag(Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet(T.menu_qss())

    def add(self, text: str, fn=None, icon: str = "", tip: str = "", checked: bool | None = None,
            enabled: bool = True) -> QAction:
        a = QAction(text, self)
        if icon:
            a.setIcon(icons.icon(icon, "t2", 18))
        elif checked is not None:
            a.setIcon(icons.icon("check", "air", 18) if checked else icons.icon("less", QColor(0, 0, 0, 0), 18))
        if tip:
            a.setToolTip(tip)
            self.setToolTipsVisible(True)
        a.setEnabled(enabled)
        if fn:
            a.triggered.connect(lambda *_: fn())
        self.addAction(a)
        return a


class Select(_Press):
    """A list of choices behind one button. options: (label, value[, note shown under it])."""
    changed = Signal(object)

    def __init__(self, options: list[tuple], value=None, name: str = "", changed=None, width: int = 0, parent=None):
        super().__init__(parent)
        self.options, self.wide = list(options), width
        self._value = value
        self.setAccessibleName(name)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.clicked.connect(self.open)
        if changed:
            self.changed.connect(changed)

    def value(self):
        return self._value

    def set_value(self, value):
        self._value = value
        self.updateGeometry()
        self.update()

    def set_options(self, options, value=None):
        self.options = list(options)
        self.set_value(value if value is not None else self._value)

    def label(self) -> str:
        return next((o[0] for o in self.options if o[1] == self._value), str(self._value or ""))

    def sizeHint(self):
        fm = T.fm("button", 500)
        w = max([fm.horizontalAdvance(o[0]) for o in self.options] + [fm.horizontalAdvance(self.label()), 40])
        return QSize(self.wide or min(w + 13 + 38, 360), T.px(34))

    minimumSizeHint = sizeHint

    def open(self):
        m = Menu(self)
        for o in self.options:
            m.add(o[0], (lambda v=o[1]: self._pick(v)), checked=o[1] == self._value, tip=o[2] if len(o) > 2 else "")
        m.setMinimumWidth(self.width())
        m.popup(self.mapToGlobal(QPoint(0, self.height() + 4)))

    def _pick(self, v):
        if v != self._value:
            self.set_value(v)
            self.changed.emit(v)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Down, Qt.Key_Up):
            self.open()
            return
        super().keyPressEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(.45)
        p.setPen(Qt.NoPen)
        p.setBrush(T.c("hover" if self.underMouse() and self.isEnabled() else "raised"))
        p.drawRoundedRect(QRectF(self.rect()), 10, 10)
        if self.ring:
            self.paint_ring(p, 9)
        p.setFont(T.font("button", 500))
        p.setPen(T.c("t1"))
        r = self.rect().adjusted(13, 0, -32, 0)
        p.drawText(r, Qt.AlignVCenter | Qt.AlignLeft, p.fontMetrics().elidedText(self.label(), Qt.ElideRight, r.width()))
        icons.paint(p, "down", "t2", self.width() - 18, self.height() / 2, 16)


# ---------------------------------------------------------------- fields
class Field(QLineEdit):
    """A text field. secret=True hides the text and adds an eye that shows it."""

    def __init__(self, placeholder: str = "", secret: bool = False, icon: str = "", name: str = "", height: int = 36,
                 parent=None):
        super().__init__(parent)
        self.h, self.secret, self.icon_name, self.dots = height, secret, icon, ""
        self.setPlaceholderText(placeholder)
        self.setAccessibleName(name or placeholder)
        self.setMinimumHeight(T.px(height))
        if icon:
            self.setTextMargins(24, 0, 0, 0)
        self._eye = None
        if secret:
            self.setEchoMode(QLineEdit.Password)
            self._eye = self.addAction(icons.icon("eye", "t2", 18), QLineEdit.TrailingPosition)
            self._eye.setToolTip("Покажи")
            self._eye.triggered.connect(self._show)
        follow_theme(self, self._dress)
        self._dress()

    def _dress(self):
        self.setStyleSheet(T.field_qss() + self.dots)
        self.setMinimumHeight(T.px(self.h))
        if self._eye:
            self._eye.setIcon(icons.icon("eye", "t2", 18))

    def empty(self):
        """Emptied, and the next one is hidden again."""
        self.clear()
        if self.secret:
            self.setEchoMode(QLineEdit.Password)

    def _show(self):
        self.setEchoMode(QLineEdit.Normal if self.echoMode() == QLineEdit.Password else QLineEdit.Password)

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.icon_name:
            icons.paint(QPainter(self), self.icon_name, "t3", 20, self.height() / 2, 18)


class Chip(QWidget):
    """A word in a pill, with ✕ to remove it when `removed` is used."""
    removed = Signal(str)

    def __init__(self, text: str, removable: bool = True, color: str = "t1", icon: str = "", fill: str = "raised",
                 parent=None):
        super().__init__(parent)
        self.text, self.removable, self.color, self.icon_name, self.fill = text, removable, color, icon, fill
        self.setAttribute(Qt.WA_Hover)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setAccessibleName(text)
        self.x = IconButton("close", f"Махни „{text}“", 22, "t3", lambda: self.removed.emit(self.text), self) if removable else None
        follow_theme(self)

    def set(self, text: str, color: str | None = None):
        self.text, self.color = text, color or self.color
        self.setAccessibleName(text)
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        w = T.fm("meta", 500).horizontalAdvance(self.text) + 1
        return QSize(12 + (20 if self.icon_name else 0) + w + (28 if self.x else 12), T.px(28))

    minimumSizeHint = sizeHint

    def resizeEvent(self, e):
        if self.x:
            self.x.move(self.width() - 25, (self.height() - 22) // 2)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(T.c(self.fill))
        p.drawRoundedRect(QRectF(self.rect()), self.height() / 2, self.height() / 2)
        x = 12
        if self.icon_name:
            icons.paint(p, self.icon_name, self.color, x + 8, self.height() / 2, 16)
            x += 20
        p.setFont(T.font("meta", 500))
        p.setPen(T.c(self.color))
        p.drawText(QRectF(x, 0, self.width() - x, self.height()), Qt.AlignVCenter | Qt.AlignLeft, self.text)


# ---------------------------------------------------------------- rows and groups
class Row(_Press):
    """A line in a list: icon, text, a quiet note at the right. Used for suggestions and examples."""

    def __init__(self, text: str, icon: str = "", note: str = "", height: int = 36, tip: str = "", bold: str = "",
                 inset: int = 60, click=None, parent=None):
        super().__init__(parent)
        self.setText(text)
        self.icon_name, self.note, self.h, self.bold, self.inset = icon, note, height, bold, inset
        self.selected = False
        self.picture = None                    # an app's icon instead of ours
        self.setToolTip(tip)
        self.setAccessibleName(" ".join(x for x in (text, note) if x))
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        if click:
            self.clicked.connect(click)

    def set_selected(self, on: bool):
        if on != self.selected:
            self.selected = on
            self.update()

    def sizeHint(self):
        return QSize(200, T.px(self.h))

    def minimumSizeHint(self):
        return QSize(60, T.px(self.h))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        if self.selected or self.underMouse() or self.ring:
            p.setPen(Qt.NoPen)
            p.setBrush(T.c("raised"))
            p.drawRoundedRect(r, 10, 10)
        if self.ring:
            self.paint_ring(p, 9)
        cx = self.inset - 8 - 28 if self.inset >= 48 else 20
        if self.picture is not None:
            s = self.picture.deviceIndependentSize()
            p.drawPixmap(QPointF(cx - s.width() / 2, (r.height() - s.height()) / 2), self.picture)
        elif self.icon_name:
            icons.paint(p, self.icon_name, "t1" if self.selected else "t2", cx, r.center().y(), 18)
        right = r.width() - 14
        if self.note:
            p.setFont(T.font("meta"))
            nw = p.fontMetrics().horizontalAdvance(self.note)
            p.setPen(T.c("t2" if self.selected else "t3"))
            p.drawText(QRectF(right - nw, 0, nw + 2, r.height()), Qt.AlignVCenter | Qt.AlignRight, self.note)
            right -= nw + 14
        x = self.inset - 8
        p.setFont(T.font("ui"))
        p.setPen(T.c("t1"))
        text = p.fontMetrics().elidedText(self.text(), Qt.ElideRight, int(right - x))
        at = text.lower().find(self.bold.lower()) if self.bold else -1
        if at < 0:
            p.drawText(QRectF(x, 0, right - x, r.height()), Qt.AlignVCenter | Qt.AlignLeft, text)
            return
        for part, w in ((text[:at], None), (text[at:at + len(self.bold)], 600), (text[at + len(self.bold):], None)):
            p.setFont(T.font("ui", w))
            adv = QFontMetricsF(p.font()).horizontalAdvance(part)
            p.drawText(QRectF(x, 0, adv + 4, r.height()), Qt.AlignVCenter | Qt.AlignLeft, part)
            x += adv


class Strip(QWidget):
    """A coloured note with an icon and maybe one button: something works worse than it should."""

    def __init__(self, text: str = "", tone: str = "warn", icon: str = "warn", button: str = "", click=None, parent=None):
        super().__init__(parent)
        self.tone, self.icon_name = tone, icon
        lay = QHBoxLayout(self)
        lay.setContentsMargins(42, 10, 8, 10)
        lay.setSpacing(10)
        self.para = Para(text, role="meta", color="t1")
        lay.addWidget(self.para, 1, Qt.AlignVCenter)
        self.button = Button(button or "·", "ghost", size=30)
        self.button.setVisible(bool(button))
        self._click = click
        self.button.clicked.connect(lambda: self._click and self._click())
        lay.addWidget(self.button, 0, Qt.AlignVCenter)
        follow_theme(self)

    def set(self, text: str, button: str = "", click=None, tone: str = "", icon: str = ""):
        self.para.set(text)
        self.button.setVisible(bool(button))
        if button:
            self.button.set(button)
        self._click = click
        if tone and (tone, icon) != (self.tone, self.icon_name):
            self.tone, self.icon_name = tone, icon or self.icon_name
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(T.c(self.tone + "Wash"))
        p.drawRoundedRect(QRectF(self.rect()), 12, 12)
        icons.paint(p, self.icon_name, T.c(self.tone if self.tone != "air" else "airText"), 24, self.height() / 2, 18)


class SettingRow(QWidget):
    """What it is, one sentence about it, and its control at the right."""

    def __init__(self, title: str, desc: str = "", control: QWidget | None = None, below: QWidget | None = None, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 12, 0, 12)
        lay.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(24)
        words = QVBoxLayout()
        words.setSpacing(1)
        self.title = Para(title, role="label")
        self.desc = Para(desc, role="meta", color="t2")
        self.desc.setVisible(bool(desc))
        words.addWidget(self.title)
        words.addWidget(self.desc)
        top.addLayout(words, 1)
        self.control = control
        if control is not None:
            top.addWidget(control, 0, Qt.AlignRight | (Qt.AlignVCenter if desc else Qt.AlignVCenter))
            if not control.accessibleName():
                control.setAccessibleName(title)
        lay.addLayout(top)
        if below is not None:
            lay.addWidget(below)

    def set_desc(self, *spans):
        self.desc.set(*spans)
        self.desc.setVisible(bool(self.desc.text()))


class ChoiceCard(_Press):
    """One of a few big choices: icon, name, a sentence, and how it stands now (`state`)."""

    def __init__(self, title: str, text: str, icon: str, state: str = "", tone: str = "t3", click=None, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.title, self.icon_name, self.tone = title, icon, tone
        self.setAccessibleName(f"{title}. {text}")
        self.para = Para(text, role="meta", color="t2", parent=self)
        self.para.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.state = Line(state, "metaStrong", tone, self)
        self.state.setAttribute(Qt.WA_TransparentForMouseEvents)
        pol = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        pol.setHeightForWidth(True)
        self.setSizePolicy(pol)
        if click:
            self.clicked.connect(click)

    def set_state(self, text: str, tone: str):
        self.state.set(text, tone)
        self.updateGeometry()

    def nextCheckState(self):
        self.setChecked(True)            # choosing it again does not take it back

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return 16 + T.px(21) + 3 + self.para.heightForWidth(w - 64) + (4 + T.line("metaStrong") if self.state.text() else 0) + 16

    def sizeHint(self):
        return QSize(280, self.heightForWidth(280))

    def minimumSizeHint(self):
        return QSize(180, self.heightForWidth(max(180, self.width())))

    def resizeEvent(self, e):
        w = self.width() - 64
        y = 16 + T.px(21) + 3
        h = self.para.heightForWidth(w)
        self.para.setGeometry(46, y, w, h)
        self.state.setGeometry(46, y + h + 4, w, T.line("metaStrong"))
        super().resizeEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(.45)
        r = QRectF(self.rect())
        on = self.isChecked()
        p.setPen(Qt.NoPen)
        p.setBrush(T.c("hover" if self.underMouse() and not on else "raised"))
        p.drawRoundedRect(r, 14, 14)
        if on:
            p.setBrush(T.c("airWash"))
            p.drawRoundedRect(r, 14, 14)
        if on or self.ring:
            p.setPen(QPen(T.c("air"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 13, 13)
        icons.paint(p, self.icon_name, "air" if on else "t2", 26, 16 + T.px(21) / 2, 20)
        p.setFont(T.font("strong"))
        p.setPen(T.c("t1"))
        p.drawText(QRectF(46, 16, r.width() - 60, T.px(21)), Qt.AlignVCenter | Qt.AlignLeft, self.title)


class Group(QWidget):
    """A quiet heading over a few rows."""

    def __init__(self, title: str = "", *rows: QWidget, parent=None):
        super().__init__(parent)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 16 if title else 0, 0, 0)
        self.lay.setSpacing(0)
        if title:
            self.lay.addWidget(Para(title, role="metaStrong", color="t2"))
        for r in rows:
            self.lay.addWidget(r)


class Rule(QWidget):
    """A hairline."""

    def __init__(self, vertical: bool = False, parent=None):
        super().__init__(parent)
        self.setFixedWidth(1) if vertical else self.setFixedHeight(1)
        follow_theme(self)

    def paintEvent(self, _):
        QPainter(self).fillRect(self.rect(), T.c("hair"))


class Dot(QWidget):
    """A small state light with a shape: ok (full), wait (pale), warn and bad (ring)."""

    def __init__(self, tone: str = "ok", parent=None):
        super().__init__(parent)
        self.tone = tone
        self.setFixedSize(16, 16)
        follow_theme(self)

    def set(self, tone: str):
        self.tone = tone
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = T.c({"wait": "t3"}.get(self.tone, self.tone))
        if self.tone in ("warn", "bad"):
            p.setPen(QPen(c, 1.8))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(8, 8), 4, 4)
        else:
            p.setPen(Qt.NoPen)
            p.setBrush(c)
            p.drawEllipse(QPointF(8, 8), 3.6 if self.tone != "wait" else 2.4, 3.6 if self.tone != "wait" else 2.4)


class ThinBar(QScrollBar):
    """Our scroll bar, for whatever scrolls."""

    def __init__(self):
        super().__init__(Qt.Vertical)
        follow_theme(self, self._dress)
        self._dress()

    def _dress(self):
        self.setStyleSheet(T.bar_qss())


class Scroll(QScrollArea):
    """A page that scrolls down only."""

    def __init__(self, inner: QWidget | None = None, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.NoFocus)
        self.viewport().setAutoFillBackground(False)
        self.setVerticalScrollBar(ThinBar())
        if inner is not None:
            self.setWidget(inner)

    def setWidget(self, inner: QWidget):
        super().setWidget(inner)
        inner.setAutoFillBackground(False)      # Qt turns it on


class Flow(QWidget):
    """Chips one after another, on as many lines as needed."""

    def __init__(self, gap: int = 8, parent=None):
        super().__init__(parent)
        self.gap = gap
        self.kids: list[QWidget] = []
        pol = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        pol.setHeightForWidth(True)
        self.setSizePolicy(pol)

    def set(self, kids: list[QWidget]):
        for k in self.kids:
            if k not in kids:
                k.hide()
                k.deleteLater()
        self.kids = list(kids)
        for k in kids:
            k.setParent(self)
            k.show()
        self.updateGeometry()
        self._arrange(self.width())

    def _arrange(self, width: int, move: bool = True) -> int:
        x = y = line = 0
        for k in self.kids:
            s = k.sizeHint()
            if x and x + s.width() > width:
                x, y, line = 0, y + line + self.gap, 0
            if move:
                k.setGeometry(x, y, min(s.width(), width), s.height())
            x += s.width() + self.gap
            line = max(line, s.height())
        return y + line

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._arrange(w, move=False)

    def sizeHint(self):
        return QSize(300, self.heightForWidth(max(self.width(), 300)))

    def resizeEvent(self, e):
        self._arrange(self.width())
        super().resizeEvent(e)

    def event(self, e):
        if e.type() == QEvent.LayoutRequest:
            self.updateGeometry()
            self._arrange(self.width())
        return super().event(e)


class Copy(Button):
    """„Копирай“ that says so when it is done. `text` is asked for at the click."""

    def __init__(self, text, label: str = "Копирай", kind: str = "ghost", size: int = 32, done: str = "Копирано", parent=None):
        super().__init__(label, kind, "copy", size=size, parent=parent)
        self.source, self.label, self.done = text, label, done
        self.clicked.connect(self._copy)

    def _copy(self):
        t = self.source() if callable(self.source) else self.source
        if t:
            QGuiApplication.clipboard().setText(t)
            self.set(self.done, "check")
            QTimer.singleShot(1600, self, self._back)

    def _back(self):
        try:
            self.set(self.label, "copy")
        except RuntimeError:             # the window closed meanwhile
            pass


# ---------------------------------------------------------------- windows
class Window(QWidget):
    """A normal window in our colours. Remembers its size, closes with Esc and Ctrl+W (which
    only hide it: there is one of each)."""

    def __init__(self, title: str, key: str, size: tuple[int, int], least: tuple[int, int], settings=None):
        super().__init__(None, Qt.Window)
        self.setWindowTitle(title)
        self.key, self.settings = key, settings
        self.setMinimumSize(*least)
        self.setAutoFillBackground(True)
        w, h = size
        if settings is not None:
            w, h = (settings.extra.get("windows") or {}).get(key) or size
        self.resize(max(least[0], int(w)), max(least[1], int(h)))

    def open(self):
        """Show it in front, however it was."""
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, e):
        if self.settings is not None and not self.isMaximized():
            size = [self.width(), self.height()]
            wins = self.settings.extra.setdefault("windows", {})
            if wins.get(self.key) != size:
                wins[self.key] = size
                self.settings.save()
        super().closeEvent(e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape or e.key() == Qt.Key_W and e.modifiers() & Qt.ControlModifier:
            self.close()
            return
        super().keyPressEvent(e)


def rounded(r: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(r, radius, radius)
    return path


def clear(lay) -> None:
    """Take everything out of a layout and delete it."""
    while lay.count():
        it = lay.takeAt(0)
        if it.widget():
            it.widget().hide()
            it.widget().deleteLater()
        elif it.layout():
            clear(it.layout())
