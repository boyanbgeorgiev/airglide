"""Colours, type, shadow. Everything painted reads from here, so dark, light and text size change
in one place.

Warm = the person's turn (their voice, a question). Cool = Airglide is at work. Amber = something
is off. Nothing uses these colours for decoration.
"""
from __future__ import annotations

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QFontMetrics, QGuiApplication, QImage, QPainter,
                           QPalette, QPen, QPixmap)

DARK = {
    "card": "#151B20", "win": "#12171B", "raised": "#1F282E", "hover": "#29343B", "seg": "#35424A",
    "hair": (196, 224, 236, 33), "edge": (196, 224, 236, 41), "out": (0, 0, 0, 140),
    "t1": "#EAF0F2", "t2": "#A9B6BD", "t3": "#87959D",
    "air": "#8FD0EA", "airText": "#8FD0EA", "airFill": "#8FD0EA", "onAir": "#0C2430",
    "sun": "#FFB58C", "sunText": "#FFB58C", "sunFill": "#FFB58C", "onSun": "#2B1409", "sunEdge": (0, 0, 0, 0),
    "warn": "#F0C36A", "bad": "#F59A92", "ok": "#93D1AE",
    "airWash": (143, 208, 234, 31), "warnWash": (240, 195, 106, 31), "badWash": (245, 154, 146, 31),
    "sunWash": (255, 181, 140, 31), "shadow1": (4, 10, 14, 107), "shadow2": (4, 10, 14, 71),
    "over": (255, 255, 255, 20), "press": (255, 255, 255, 36),
}
LIGHT = {
    "card": "#FDFEFE", "win": "#F6F8F9", "raised": "#EAEFF1", "hover": "#DEE6E9", "seg": "#FDFEFE",
    "hair": (18, 48, 62, 38), "edge": (18, 48, 62, 31), "out": (18, 48, 62, 26),
    "t1": "#172026", "t2": "#4A5860", "t3": "#5C6A72",
    "air": "#2A8DB4", "airText": "#12718F", "airFill": "#12718F", "onAir": "#FFFFFF",
    "sun": "#DB6330", "sunText": "#AD4A15", "sunFill": "#FFB58C", "onSun": "#2B1409", "sunEdge": (190, 92, 44, 150),
    "warn": "#8A6200", "bad": "#AE352D", "ok": "#25724B",
    "airWash": (46, 147, 186, 31), "warnWash": (214, 158, 30, 41), "badWash": (174, 53, 45, 23),
    "sunWash": (219, 99, 48, 26), "shadow1": (20, 46, 58, 51), "shadow2": (20, 46, 58, 31),
    "over": (0, 0, 0, 15), "press": (0, 0, 0, 28),
}

# role -> (px, weight, line height px)
TYPE = {
    "display": (28, 600, 36), "title": (20, 600, 28), "lead": (17, 600, 25), "speech": (17, 400, 26),
    "bar": (15, 600, 21), "body": (15, 400, 23), "ui": (14, 400, 21), "label": (14, 500, 21),
    "strong": (14, 600, 21), "button": (13, 600, 18), "meta": (13, 400, 18), "metaStrong": (13, 600, 18),
    "small": (12, 500, 16), "time": (12, 400, 16), "key": (12, 500, 16),
}


class Theme(QObject):
    """The one theme object (`theme.T`). `mode` is what they chose: system, dark or light."""
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.mode = "system"
        self.scale = 1.0          # text size
        self.calm = False         # less motion
        self.dark = True
        self._family = ""
        self._mono = ""
        self._fonts: dict = {}
        self._shadows: dict = {}
        self._hooked = self._applied = False

    # ------------------------------------------------------------ setup
    def start(self, mode: str = "system", scale: float = 1.0, calm: bool = False) -> None:
        self.mode, self.scale, self.calm = mode or "system", float(scale or 1.0), bool(calm)
        hints = QGuiApplication.styleHints()
        if not self._hooked and hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(lambda *_: self.refresh())
            self._hooked = True
        self.refresh(force=True)

    def set(self, mode: str | None = None, scale: float | None = None, calm: bool | None = None) -> None:
        if mode is not None:
            self.mode = mode
        if scale is not None:
            self.scale = float(scale)
        if calm is not None:
            self.calm = bool(calm)
        self.refresh(force=True)

    def system_dark(self) -> bool:
        hints = QGuiApplication.styleHints()
        scheme = hints.colorScheme() if hasattr(hints, "colorScheme") else Qt.ColorScheme.Unknown
        if scheme == Qt.ColorScheme.Unknown:
            return QGuiApplication.palette().color(QPalette.Window).lightness() < 128
        return scheme == Qt.ColorScheme.Dark

    def refresh(self, force: bool = False) -> None:
        dark = {"dark": True, "light": False}.get(self.mode)
        if dark is None:
            dark = self.system_dark()
        if dark == self.dark and not force:
            return
        self.dark = dark
        self._fonts.clear()
        self.changed.emit()

    # ------------------------------------------------------------ colours
    def c(self, name: str, alpha: float | None = None) -> QColor:
        v = (DARK if self.dark else LIGHT)[name]
        q = QColor(v) if isinstance(v, str) else QColor(*v)
        if alpha is not None:
            q.setAlphaF(max(0.0, min(1.0, alpha)))
        return q

    def css(self, name: str) -> str:
        q = self.c(name)
        return f"rgba({q.red()},{q.green()},{q.blue()},{q.alpha()})" if q.alpha() < 255 else q.name()

    # ------------------------------------------------------------ type
    @property
    def family(self) -> str:
        if not self._family:
            have = set(QFontDatabase.families())
            self._family = next((f for f in ("Adwaita Sans", "Inter") if f in have), "") \
                or QFontDatabase.systemFont(QFontDatabase.GeneralFont).family()
        return self._family

    @property
    def mono(self) -> str:
        if not self._mono:
            have = set(QFontDatabase.families())
            self._mono = next((f for f in ("Adwaita Mono", "JetBrains Mono", "SF Mono") if f in have), "") \
                or QFontDatabase.systemFont(QFontDatabase.FixedFont).family()
        return self._mono

    def px(self, n: float) -> int:
        """A text size, scaled by their text-size setting."""
        return max(1, round(n * self.scale))

    def font(self, role: str = "ui", weight: int | None = None, tnum: bool = False, mono: bool = False) -> QFont:
        key = (role, weight, tnum, mono)
        f = self._fonts.get(key)
        if f is None:
            size, w, _ = TYPE[role]
            f = QFont(self.mono if mono else self.family)
            f.setPixelSize(self.px(size))
            f.setWeight(QFont.Weight(weight or w))
            f.setHintingPreference(QFont.PreferNoHinting if size >= 17 else QFont.PreferVerticalHinting)
            if role in ("display", "title"):
                f.setLetterSpacing(QFont.AbsoluteSpacing, -0.3 if role == "display" else -0.15)
            if tnum or role == "time":
                try:
                    f.setFeature(QFont.Tag("tnum"), 1)
                except Exception:   # an older Qt: numbers just move a little
                    pass
            self._fonts[key] = f
        return QFont(f)

    def fm(self, role: str = "ui", weight: int | None = None) -> QFontMetrics:
        return QFontMetrics(self.font(role, weight))

    def line(self, role: str) -> int:
        return self.px(TYPE[role][2])

    # ------------------------------------------------------------ shadow
    def shadow(self, radius: int, dpr: float) -> QPixmap:
        """The card's soft shadow as a nine-patch: a rounded square SIDE px wide inside MARGIN."""
        key = (self.dark, radius, round(dpr, 2))
        pm = self._shadows.get(key)
        if pm is None:
            pm = self._shadows[key] = self._make_shadow(radius, dpr)
        return pm

    def _make_shadow(self, radius: int, dpr: float) -> QPixmap:
        side = 2 * radius + 8
        L, T, R, B = SHADOW
        w, h = side + L + R, side + T + B
        out = QImage(round(w * dpr), round(h * dpr), QImage.Format_ARGB32_Premultiplied)
        out.setDevicePixelRatio(dpr)
        out.fill(Qt.transparent)
        p = QPainter(out)
        for name, dy, blur in (("shadow1", 18, 24.0), ("shadow2", 3, 5.0)):
            p.drawImage(QPointF(0, 0), _blurred(w, h, QRectF(L, T + dy, side, side), radius, blur, self.c(name), dpr))
        p.end()
        return QPixmap.fromImage(out)

    def paint_card(self, p: QPainter, r: QRectF, radius: float = 24, dpr: float = 1.0, shadow: bool = True) -> None:
        """A floating card: shadow, surface, a dark ring outside and a light one inside, so its edge
        shows on any wallpaper."""
        if shadow:
            self._paint_shadow(p, r, int(radius), dpr)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(self.c("out"))
        p.drawRoundedRect(r.adjusted(-1, -1, 1, 1), radius + 1, radius + 1)
        p.setBrush(self.c("card"))
        p.drawRoundedRect(r, radius, radius)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(self.c("edge"), 1))
        p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), radius - .5, radius - .5)

    def _paint_shadow(self, p: QPainter, r: QRectF, radius: int, dpr: float) -> None:
        pm = self.shadow(radius, dpr)
        L, T, R, B = SHADOW
        side = 2 * radius + 8
        kx, ky = (min(radius + 3, int(d // 2)) for d in (r.width(), r.height()))   # unstretched next to each corner
        w, h = side + L + R, side + T + B
        sx = (0, L + kx, w - R - kx, w)
        sy = (0, T + ky, h - B - ky, h)
        dx = (r.left() - L, r.left() + kx, r.right() - kx, r.right() + R)
        dy = (r.top() - T, r.top() + ky, r.bottom() - ky, r.bottom() + B)
        for i in range(3):
            for j in range(3):
                if i == 1 and j == 1:
                    continue                 # under the card
                src = QRectF(sx[i] * dpr, sy[j] * dpr, (sx[i + 1] - sx[i]) * dpr, (sy[j + 1] - sy[j]) * dpr)
                p.drawPixmap(QRectF(dx[i], dy[j], dx[i + 1] - dx[i], dy[j + 1] - dy[j]), pm, src)

    # ------------------------------------------------------------ native widgets
    def apply(self, app) -> None:
        """Dress Qt's own widgets (fields, menus, tooltips) in our colours, and keep them so."""
        from PySide6.QtWidgets import QStyleFactory, QToolTip
        app.setStyle(QStyleFactory.create("Fusion"))

        def dress():
            app.setPalette(self.palette())
            app.setFont(self.font("ui"))
            QToolTip.setPalette(self.palette())
            QToolTip.setFont(self.font("meta"))
        dress()
        if not self._applied:
            self._applied = True
            self.changed.connect(dress)

    def palette(self) -> QPalette:
        pal = QPalette()
        for role, name in ((QPalette.Window, "win"), (QPalette.Base, "raised"), (QPalette.AlternateBase, "card"),
                           (QPalette.Button, "raised"), (QPalette.WindowText, "t1"), (QPalette.Text, "t1"),
                           (QPalette.ButtonText, "t1"), (QPalette.PlaceholderText, "t3"), (QPalette.Link, "airText"),
                           (QPalette.Highlight, "airFill"), (QPalette.HighlightedText, "onAir"),
                           (QPalette.ToolTipBase, "card"), (QPalette.ToolTipText, "t1")):
            pal.setColor(role, self.c(name))
        for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
            pal.setColor(QPalette.Disabled, role, self.c("t3"))
        return pal

    # The rules are given to each such widget by itself: with one stylesheet for the whole app Qt goes
    # through every widget of every window at each change of the theme, which took seconds.
    def field_qss(self) -> str:
        c = self.css
        return f"""
        QLineEdit {{ background: {c('raised')}; color: {c('t1')}; border: 2px solid transparent;
            border-radius: 10px; padding: 0 10px; font-size: {self.px(14)}px;
            selection-background-color: {c('airFill')}; selection-color: {c('onAir')}; }}
        QLineEdit:focus {{ border-color: {c('air')}; }}
        QLineEdit:disabled {{ color: {c('t3')}; }}
        """ + self.menu_qss()

    def bar_qss(self) -> str:
        """A thin scroll bar."""
        return f"""
        QScrollBar:vertical {{ background: transparent; width: 11px; margin: 0; }}
        QScrollBar::handle:vertical {{ background: {self._thumb()}; border-radius: 3px; min-height: 32px;
            margin: 2px 4px 2px 1px; }}
        QScrollBar::handle:vertical:hover {{ background: {self.css('t3')}; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
        """

    def menu_qss(self) -> str:
        c = self.css
        return f"""
        QMenu {{ background: {c('card')}; color: {c('t1')}; border: 1px solid {c('edge')}; border-radius: 12px;
            padding: 6px; font-size: {self.px(14)}px; }}
        QMenu::item {{ padding: 8px 14px 8px 10px; border-radius: 8px; margin: 0; }}
        QMenu::item:selected {{ background: {c('hover')}; }}
        QMenu::item:disabled {{ color: {c('t3')}; background: transparent; }}
        QMenu::icon {{ padding-left: 8px; }}
        QMenu::separator {{ height: 1px; background: {c('hair')}; margin: 5px 8px; }}
        """

    def _thumb(self) -> str:
        q = self.c("t3")
        return f"rgba({q.red()},{q.green()},{q.blue()},130)"


SHADOW = (44, 28, 44, 60)   # how far the card's shadow reaches: left, top, right, bottom


def _blurred(w: int, h: int, r: QRectF, radius: float, blur: float, color: QColor, dpr: float) -> QImage:
    """A blurred rounded rect (three box blurs, close to a Gaussian), on numpy: made once per theme."""
    import numpy as np
    W, H = round(w * dpr), round(h * dpr)
    mask = QImage(W, H, QImage.Format_Grayscale8)
    mask.fill(0)
    p = QPainter(mask)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(dpr, dpr)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(255, 255, 255))
    p.drawRoundedRect(r, radius, radius)
    p.end()
    a = np.frombuffer(mask.constBits(), np.uint8).reshape(H, mask.bytesPerLine())[:, :W].astype(np.float32)
    n = max(1, int(blur * dpr * 0.94)) | 1
    kernel = np.ones(n, np.float32) / n
    for _ in range(3):
        a = np.apply_along_axis(lambda v: np.convolve(v, kernel, "same"), 0, a)
        a = np.apply_along_axis(lambda v: np.convolve(v, kernel, "same"), 1, a)
    alpha = a / 255.0 * color.alphaF()
    buf = np.empty((H, W, 4), np.uint8)
    for i, ch in enumerate((color.blueF(), color.greenF(), color.redF())):
        buf[..., i] = np.clip(alpha * ch * 255 + .5, 0, 255)
    buf[..., 3] = np.clip(alpha * 255 + .5, 0, 255)
    img = QImage(buf.tobytes(), W, H, W * 4, QImage.Format_ARGB32_Premultiplied).copy()
    img.setDevicePixelRatio(dpr)
    return img


def mix(a: QColor, b: QColor, k: float) -> QColor:
    k = max(0.0, min(1.0, k))
    return QColor.fromRgbF(*(x + (y - x) * k for x, y in zip(a.getRgbF(), b.getRgbF())))


T = Theme()
