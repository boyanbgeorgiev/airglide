"""One set of line icons (20 px box, 1.6 px stroke), the wing, and the app and tray icons.

They are SVG strings, so installers only have to copy the package. Pixmaps are cached by
name, colour, size and screen density.
"""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer

from .theme import T

FILL = 'fill="currentColor" stroke="none"'
ICONS = {
    "mic": '<rect x="7.4" y="2.6" width="5.2" height="9" rx="2.6"/><path d="M4.4 9.600a5.600 5.600 0 0 0 11.200 0M10 15.300v2.300"/>',
    "stop": f'<rect x="4.900" y="4.900" width="10.200" height="10.200" rx="2.500" {FILL}/>',
    "down": '<path d="M5.500 8l4.500 4.500L14.500 8"/>', "up": '<path d="M5.500 12L10 7.500l4.500 4.500"/>',
    "right": '<path d="M8 5.500l4.500 4.500L8 14.500"/>', "left": '<path d="M12 5.500L7.500 10l4.500 4.500"/>',
    "arrow": '<path d="M4.200 10h11.200M11.400 6l4 4-4 4"/>',
    "close": '<path d="M5.600 5.600l8.800 8.800M14.400 5.600l-8.800 8.800"/>',
    "plus": '<path d="M10 4.600v10.800M4.600 10h10.800"/>', "check": '<path d="M4.400 10.600l3.700 3.700 7.500-8.200"/>',
    "send": '<path d="M10 16V4.500M5 9.300l5-5 5 5"/>',
    "more": f'<g {FILL}><circle cx="4.600" cy="10" r="1.450"/><circle cx="10" cy="10" r="1.450"/><circle cx="15.400" cy="10" r="1.450"/></g>',
    "history": '<path d="M3.600 10.400A6.500 6.500 0 1 0 5.400 5.300L3.700 7M3.600 3.600V7H7M10 6.700v3.600l2.400 1.500"/>',
    "copy": '<rect x="7" y="7" width="9.600" height="9.600" rx="2.300"/><path d="M13 7V5.400a2 2 0 0 0-2-2H5.400a2 2 0 0 0-2 2V11a2 2 0 0 0 2 2H7"/>',
    "pen": '<path d="M4 16l.8-3.400 8.300-8.300a1.800 1.800 0 0 1 2.600 2.600l-8.300 8.300L4 16z"/>',
    "search": '<circle cx="8.900" cy="8.900" r="5.100"/><path d="M12.800 12.800l3.800 3.800"/>',
    "retry": '<path d="M16.200 10.600A6.300 6.300 0 1 1 14.600 5.600L16.200 7.200M16.300 3.800v3.400h-3.400"/>',
    "out": '<path d="M8.200 4.600H6A1.900 1.900 0 0 0 4.100 6.500V14A1.900 1.900 0 0 0 6 15.900h7.500a1.900 1.900 0 0 0 1.900-1.900v-2.200M11.700 3.900h4.400v4.400M16 4l-6.600 6.600"/>',
    "warn": f'<path d="M9 3.900a1.150 1.150 0 0 1 2 0l6 10.400a1.150 1.150 0 0 1-1 1.700H4a1.150 1.150 0 0 1-1-1.700zM10 8v3.300"/><circle cx="10" cy="13.500" r="1" {FILL}/>',
    "hand": '<path d="M3.800 7.200h11M11.800 4.200l3 3-3 3M16.200 12.800h-11M8.200 9.800l-3 3 3 3"/>',
    "trail": f'<path d="M5 3.400v13.200M9.400 5.600h7M9.400 10h5M9.400 14.400h7"/><g {FILL}><circle cx="5" cy="5.600" r="1.900"/><circle cx="5" cy="14.400" r="1.900"/></g>',
    "bolt": '<path d="M11.200 2.800L5 11.300h4.400l-.6 5.900L15 8.700h-4.400z"/>',
    "wave": '<path d="M2.400 10.400c1.300 0 1.700-3.200 2.900-3.200 1.500 0 1.500 7.600 3.300 7.600 2 0 1.800-10.600 3.600-10.600 1.600 0 1.600 7.200 3 7.200.9 0 1.100-1 2.400-1"/>',
    "voice": '<circle cx="7.600" cy="6.800" r="2.900"/><path d="M2.600 16c.5-2.900 2.400-4.400 5-4.400s4.500 1.500 5 4.400M14 5c1 1 1 3 0 4M16.200 3.200c1.900 2 1.900 5.600 0 7.600"/>',
    "cloud": '<path d="M6.200 15.200h7.900a3.200 3.200 0 0 0 .4-6.400 4.700 4.700 0 0 0-9-.3 3.400 3.400 0 0 0 .7 6.700z"/>',
    "computer": '<rect x="3" y="4" width="14" height="9.600" rx="1.900"/><path d="M7.400 16.600h5.200M10 13.600v3"/>',
    "loop": '<path d="M2.400 14h6.400c3.700 0 5.300-2.400 5.300-4.700A3.700 3.700 0 0 0 10.400 5.500 3.700 3.700 0 0 0 6.700 9.300C6.700 11.900 8.900 14 12.400 14h5.200"/>',
    "bubble": '<path d="M4.600 4.200h10.800A1.900 1.900 0 0 1 17.300 6v6a1.900 1.900 0 0 1-1.900 1.900H9.400l-3.600 2.900v-2.900H4.600A1.900 1.900 0 0 1 2.700 12V6a1.900 1.900 0 0 1 1.900-1.800z"/>',
    "shield": '<path d="M10 2.900l5.700 2.100v4.600c0 3.400-2.300 5.900-5.700 7.500-3.400-1.600-5.700-4.100-5.700-7.500V5z"/>',
    "look": f'<circle cx="10" cy="10" r="6.600"/><path d="M10 3.400a6.600 6.600 0 0 1 0 13.200z" {FILL}/>',
    "keys": '<rect x="2.400" y="5.200" width="15.200" height="9.600" rx="2.200"/><path d="M5.600 8.400h.01M8.500 8.400h.01M11.400 8.400h.01M14.300 8.400h.01M7 11.600h6"/>',
    "pulse": '<path d="M2.600 10.400h3.200l2-5 3.400 9.400 2-4.400h4.200"/>',
    "settings": '<path d="M3 6h7.200M14.600 6H17M3 14h2.400M9.800 14H17"/><circle cx="12.400" cy="6" r="2.200"/><circle cx="7.600" cy="14" r="2.200"/>',
    "help": f'<circle cx="10" cy="10" r="6.800"/><path d="M8 8a2.050 2.050 0 1 1 3 1.800c-.7.4-1 .8-1 1.500"/><circle cx="10" cy="13.500" r=".95" {FILL}/>',
    "info": f'<circle cx="10" cy="10" r="6.800"/><path d="M10 9.200v4.200"/><circle cx="10" cy="6.700" r=".95" {FILL}/>',
    "eye": '<path d="M2.600 10S5.200 5.200 10 5.200 17.400 10 17.400 10 14.800 14.800 10 14.800 2.600 10 2.600 10z"/><circle cx="10" cy="10" r="2.100"/>',
    "bar": '<rect x="2.800" y="4.400" width="14.400" height="6.400" rx="3.200"/><path d="M5.800 14.600h8.400"/>',
    "center": '<rect x="4.600" y="3.400" width="10.800" height="4" rx="1.700"/><path d="M10 16.600v-6M7.400 13l2.600-2.600 2.600 2.600"/>',
    "power": '<path d="M10 3.200v6.200M6.200 5.600a6.200 6.200 0 1 0 7.600 0"/>',
    "terminal": '<rect x="2.800" y="4" width="14.400" height="12" rx="2.200"/><path d="M6 8l2.400 2L6 12M10.400 12.400h3.400"/>',
    "speak": '<path d="M3.500 8v4h2.800L10 15.200V4.800L6.300 8zM13 7.700a3.300 3.300 0 0 1 0 4.600M15.300 5.500a6.400 6.400 0 0 1 0 9"/>',
    "bin": '<path d="M3.500 5.500h13M8 5.300V3.500h4v1.800M5.300 5.500l.7 10.200a1.500 1.500 0 0 0 1.500 1.300h5a1.500 1.500 0 0 0 1.500-1.300l.7-10.200M8.500 8.800v5M11.500 8.800v5"/>',
    "reply": '<path d="M7.600 5L3.400 9.200l4.200 4.200M3.600 9.200h7.200a5.400 5.400 0 0 1 5.600 5.400v.8"/>',
    "fresh": '<path d="M9 3.500H5A1.500 1.500 0 0 0 3.500 5v10A1.500 1.500 0 0 0 5 16.500h10a1.500 1.500 0 0 0 1.500-1.500v-4M15 3v5M12.500 5.500h5"/>',
    "page": '<path d="M5.500 2.500h6l4 4V16a1.500 1.500 0 0 1-1.500 1.500H5.500A1.500 1.500 0 0 1 4 16V4a1.500 1.500 0 0 1 1.500-1.500zM11.500 2.500v4h4M7 10.500h6M7 13.500h4"/>',
    "key": '<circle cx="7" cy="10" r="3.500"/><path d="M10.500 10H17v3M14 10v2.200"/>',
    "folder": '<path d="M2.900 6.200A1.700 1.700 0 0 1 4.600 4.500h3.200l1.700 2h5.900a1.700 1.700 0 0 1 1.700 1.700v5.600a1.700 1.700 0 0 1-1.700 1.700H4.600a1.700 1.700 0 0 1-1.700-1.700z"/>',
    "less": '<path d="M5 10h10"/>',
}

# The wing: one bird-like shape with a direction. It flies at the head of the line, is the tray
# and app icon, and points at things on screen. Box 32x32, nose to the right at (30.5, 9.8).
WING = ("M30.500 9.500C22 8.200 12 9.700 1.800 15.400c-.7.4-.4 1.300.4 1.200 5.600-.9 9.600-1.200 13-.8-1.700 3-3.400 5.900-5.800 9.200"
        "-.5.7.2 1.500 1 1.100 6-3.100 11.500-7.700 15.100-12.800 1.900-.9 3.600-2 5-3.200.2-.2.200-.5 0-.6Z")

_cache: dict = {}
_wing: QPainterPath | None = None


def svg(name: str, color: QColor, stroke: float = 1.6) -> bytes:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" color="{color.name()}" fill="none" '
            f'stroke="{color.name()}" stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round">'
            + ICONS[name].replace("currentColor", color.name()) + "</svg>").encode()


def dpr() -> float:
    app = QGuiApplication.instance()
    return app.devicePixelRatio() if app else 1.0


def pixmap(name: str, color: QColor | str, size: int = 20, ratio: float | None = None) -> QPixmap:
    color = T.c(color) if isinstance(color, str) else color
    ratio = ratio or dpr()
    key = (name, color.rgba(), size, ratio)
    pm = _cache.get(key)
    if pm is None:
        pm = render(svg(name, color, 1.6 if size >= 19 else 1.75), size, size, ratio)
        if color.alpha() < 255:
            faded = QPixmap(pm.size())
            faded.setDevicePixelRatio(ratio)
            faded.fill(Qt.transparent)
            p = QPainter(faded)
            p.setOpacity(color.alphaF())
            p.drawPixmap(0, 0, pm)
            p.end()
            pm = faded
        _cache[key] = pm
    return pm


def render(data: bytes, w: int, h: int, ratio: float = 1.0) -> QPixmap:
    pm = QPixmap(round(w * ratio), round(h * ratio))
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    QSvgRenderer(QByteArray(data)).render(p, QRectF(0, 0, pm.width(), pm.height()))
    p.end()
    pm.setDevicePixelRatio(ratio)
    return pm


def paint(p: QPainter, name: str, color, x: float, y: float, size: int = 20) -> None:
    """Draw an icon centred at x, y."""
    p.drawPixmap(QPointF(round(x - size / 2), round(y - size / 2)), pixmap(name, color, size, p.device().devicePixelRatioF()))


def icon(name: str, color="t2", size: int = 20) -> QIcon:
    ic = QIcon()
    for r in (1.0, 2.0):
        ic.addPixmap(pixmap(name, color, size, r))
    return ic


# ---------------------------------------------------------------- the wing
def wing_path() -> QPainterPath:
    """The wing as a path, centred on 0,0 in a 32-unit box, flying level to the right."""
    global _wing
    if _wing is None:
        import re
        nums = re.findall(r"[MCcZ]|-?\d*\.?\d+", WING)
        path, i, cmd, cur = QPainterPath(), 0, "", QPointF()
        while i < len(nums):
            if nums[i].isalpha():
                cmd = nums[i]
                i += 1
                if cmd == "Z":
                    path.closeSubpath()
                continue
            if cmd == "M":
                cur = QPointF(float(nums[i]), float(nums[i + 1]))
                path.moveTo(cur)
                i += 2
                continue
            v = [float(n) for n in nums[i:i + 6]]
            pts = [QPointF(v[k], v[k + 1]) + (cur if cmd == "c" else QPointF()) for k in (0, 2, 4)]
            path.cubicTo(*pts)
            cur = pts[2]
            i += 6
        path.translate(-16, -15)
        _wing = path
    return _wing


def paint_wing(p: QPainter, x: float, y: float, size: float, color: QColor, angle: float = 0.0,
               outline: QColor | None = None, outline_w: float = 0.0) -> None:
    """The wing with its middle at x, y. angle: degrees, 0 = its own natural climb, + = nose down."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(x, y)
    p.rotate(angle)
    p.scale(size / 32, size / 32)
    if outline is not None:
        p.setPen(QPen(outline, outline_w * 64 / size, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(outline)
        p.drawPath(wing_path())
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    p.drawPath(wing_path())
    p.restore()


# ---------------------------------------------------------------- app icon
APP_SVG = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <defs>
    <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#1D3040"/>
      <stop offset=".62" stop-color="#4E7288"/><stop offset=".86" stop-color="#F0A583"/>
      <stop offset="1" stop-color="#FFC7A6"/></linearGradient>
    <linearGradient id="trail" gradientUnits="userSpaceOnUse" x1="4" y1="0" x2="36" y2="0">
      <stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset="1" stop-color="#fff"/></linearGradient>
  </defs>
  <rect x="2" y="2" width="60" height="60" rx="17" fill="url(#sky)"/>
  <path d="M4 47C16 47.500 25 44.500 33 37" fill="none" stroke="url(#trail)" stroke-width="2.600" stroke-linecap="round"/>
  <g transform="translate(15 8.500) scale(1.270)"><path d="{WING}" fill="#fff" transform="rotate(-4 16 16)"/></g>
</svg>
"""


def app_icon() -> QIcon:
    ic = QIcon()
    for s in (16, 22, 24, 32, 48, 64, 128, 256):
        ic.addPixmap(render(APP_SVG.encode(), s, s))
    return ic


# ---------------------------------------------------------------- tray icon
def tray_pixmap(state: str, size: int, dark_panel: bool) -> QPixmap:
    """state: free, listening, working, ask (it needs them), problem. Shape changes, not only colour."""
    ink = QColor("#EEF2F5" if dark_panel else "#27333B")
    sun = QColor("#FF9F7B" if dark_panel else "#C6531F")
    air = QColor("#8FD0EA" if dark_panel else "#12718F")
    warn = QColor("#F0C36A" if dark_panel else "#9A6B00")
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 32, size / 32)
    if state == "listening":
        paint_wing(p, 16.5, 12, 27, sun, -4)
        w = QPainterPath(QPointF(6, 26))
        w.cubicTo(9, 21.5, 12, 21.5, 15, 25)
        w.cubicTo(18, 28.5, 21, 28.500, 26, 23.500)
        p.setPen(QPen(sun, 2.6, Qt.SolidLine, Qt.RoundCap))
        p.setBrush(Qt.NoBrush)
        p.drawPath(w)
    elif state == "working":
        paint_wing(p, 16.5, 12, 28, air, -4)
        p.setPen(Qt.NoPen)
        for i, a in enumerate((1, 1, .45)):
            p.setBrush(QColor(air.red(), air.green(), air.blue(), int(255 * a)))
            p.drawEllipse(QPointF(8.500 + i * 7, 26), 2.1, 2.1)
    else:
        paint_wing(p, 15.5 if state == "free" else 14, 16.5 if state == "free" else 18, 33 if state == "free" else 29,
                   ink, 34 if state == "problem" else -10)
        if state in ("ask", "problem"):
            p.setCompositionMode(QPainter.CompositionMode_Clear)
            p.setPen(Qt.NoPen)
            p.setBrush(Qt.black)
            p.drawEllipse(QPointF(24.500, 8), 8.3, 8.3)
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            if state == "ask":
                p.setBrush(sun)
                p.drawEllipse(QPointF(24.500, 8), 5.6, 5.6)
            else:
                tri = QPainterPath(QPointF(24.500, 2))
                tri.lineTo(30.500, 13)
                tri.lineTo(18.500, 13)
                tri.closeSubpath()
                p.setPen(QPen(warn, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.setBrush(warn)
                p.drawPath(tri)
    p.end()
    return pm


def tray_icon(state: str, dark_panel: bool = True) -> QIcon:
    ic = QIcon()
    for s in (22, 24, 32, 44, 48, 64):
        ic.addPixmap(tray_pixmap(state, s, dark_panel))
    return ic


# ---------------------------------------------------------------- icons and names of their apps
_index: dict[str, tuple[str, str]] = {}    # lower-case id or window class -> (icon name or file, name)
_apps: dict = {}


def load_apps() -> None:
    """Read which icon and name each app has (from a thread: it reads every .desktop file)."""
    import configparser

    from .. import desktop
    out = {}
    for a in desktop.apps():
        pic = a.path if desktop.MAC else ""
        keys = {a.id.lower().removesuffix(".desktop"), a.name.lower()}
        if not desktop.MAC:
            cp = configparser.RawConfigParser(strict=False, interpolation=None)
            try:
                cp.read(a.path, encoding="utf-8")
                e = cp["Desktop Entry"]
                pic = e.get("Icon", "")
                keys.add(e.get("StartupWMClass", "").lower())
            except Exception:
                pass
        keys |= {k.split(".")[-1] for k in keys}
        for k in keys:
            if k:
                out.setdefault(k, (pic, a.name))
    _index.update(out)
    _apps.clear()


def _known(win: dict) -> tuple[str, str]:
    names = [str(win.get(k) or "").lower().removesuffix(".desktop") for k in ("desktopFile", "app")]
    for n in names:
        for x in (n, n.split(".")[-1]):
            if x and x in _index:
                return _index[x]
    return "", ""


def app_name(win: dict | None) -> str:
    """What the person calls the app: "Zen", "T3 Code", "Dolphin"."""
    if not win:
        return ""
    name = _known(win)[1] or str(win.get("app") or win.get("desktopFile") or "").split(".")[-1]
    name = {"Zen Browser": "Zen", "T3 Code (Nightly)": "T3 Code"}.get(name, name)
    return name[:1].upper() + name[1:]


def window_icon(win: dict | None, size: int = 20) -> QPixmap | None:
    """The icon of the app a window belongs to, or None."""
    if not win:
        return None
    key = (win.get("desktopFile"), win.get("app"), size, dpr())
    if key in _apps:
        return _apps[key]
    pic = _known(win)[0]
    ic = QIcon()
    if pic.endswith(".app"):
        from PySide6.QtCore import QFileInfo
        from PySide6.QtWidgets import QFileIconProvider
        ic = QFileIconProvider().icon(QFileInfo(pic))
    elif pic.startswith("/"):
        ic = QIcon(pic)
    for n in (pic, str(win.get("desktopFile") or ""), str(win.get("app") or "")):
        if ic.isNull() and n and not n.startswith("/"):
            ic = QIcon.fromTheme(n)
    pm = None if ic.isNull() else ic.pixmap(QSize(size, size), dpr())
    if pm is not None and pm.isNull():
        pm = None
    if _index:   # before the index is read, look again next time
        _apps[key] = pm
    return pm
