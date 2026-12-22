"""The desktop: screenshots, apps, windows, clipboard typing."""
from __future__ import annotations

import configparser
import io
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from . import kwin

TERMINALS = {"konsole", "org.kde.konsole", "kitty", "alacritty", "foot", "wezterm",
             "org.wezfurlong.wezterm", "gnome-terminal-server", "org.gnome.ptyxis", "ptyxis",
             "xterm", "yakuake", "org.kde.yakuake", "ghostty", "com.mitchellh.ghostty"}
OWN_APP_ID = "airglide"

# Image limits for Claude 4.7 and later (computer toolset screenshots are not resized by the API).
MAX_EDGE = 2576
MAX_TOKENS = 4784


def resized_size(width: int, height: int, max_edge: int = MAX_EDGE, max_tokens: int = MAX_TOKENS):
    def fits(w, h):
        return (math.ceil(w / 28) * 28 <= max_edge and math.ceil(h / 28) * 28 <= max_edge
                and math.ceil(w / 28) * math.ceil(h / 28) <= max_tokens)
    if fits(width, height):
        return width, height
    if height > width:
        h, w = resized_size(height, width, max_edge, max_tokens)
        return w, h
    aspect = width / height
    lo, hi = 1, width
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if fits(mid, max(round(mid / aspect), 1)):
            lo = mid
        else:
            hi = mid
    return lo, max(round(lo / aspect), 1)


@dataclass
class Shot:
    jpeg: bytes         # what Claude sees
    width: int          # size of that image
    height: int
    desktop_w: int      # desktop size in pixels the input device uses
    desktop_h: int

    def to_desktop(self, x: float, y: float) -> tuple[float, float]:
        x = min(max(x, 0), self.width - 1)
        y = min(max(y, 0), self.height - 1)
        return x * self.desktop_w / self.width, y * self.desktop_h / self.height

    def to_image(self, x: float, y: float) -> tuple[int, int]:
        return round(x * self.width / self.desktop_w), round(y * self.height / self.desktop_h)


def desktop_size() -> tuple[int, int]:
    screens = kwin.screens()
    w = max(s["x"] + s["w"] for s in screens)
    h = max(s["y"] + s["h"] for s in screens)
    return int(w), int(h)


def screenshot(desktop_w: int, desktop_h: int, max_tokens: int = MAX_TOKENS, max_edge: int = MAX_EDGE) -> Shot:
    fd, path = tempfile.mkstemp(prefix="airglide-shot-", suffix=".png")
    os.close(fd)
    try:
        subprocess.run(["spectacle", "-b", "-n", "-f", "-o", path], check=True, timeout=15,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        img = Image.open(path)
        img.load()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    img = img.convert("RGB")
    # spectacle captures in physical pixels; the input device works in logical ones.
    w, h = resized_size(img.width, img.height, max_edge, max_tokens)
    if (w, h) != img.size:
        img = img.resize((w, h), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return Shot(buf.getvalue(), w, h, desktop_w, desktop_h)


def zoom(region, shot: Shot) -> bytes:
    """Returns JPEG bytes."""
    """Crop a region (in Claude's screenshot coordinates) from a fresh full-resolution capture."""
    fd, path = tempfile.mkstemp(prefix="airglide-zoom-", suffix=".png")
    os.close(fd)
    try:
        subprocess.run(["spectacle", "-b", "-n", "-f", "-o", path], check=True, timeout=15,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        img = Image.open(path).convert("RGB")
    finally:
        os.unlink(path)
    x0, y0, x1, y1 = region
    sx, sy = img.width / shot.width, img.height / shot.height
    box = (int(min(x0, x1) * sx), int(min(y0, y1) * sy), int(max(x0, x1) * sx), int(max(y0, y1) * sy))
    crop = img.crop(box)
    w, h = resized_size(crop.width, crop.height)
    if (w, h) != crop.size:
        crop = crop.resize((w, h), Image.LANCZOS)
    buf = io.BytesIO()
    crop.save(buf, "JPEG", quality=90)
    return buf.getvalue()


# ---------------------------------------------------------------- apps

def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s.lower()).replace("_", " ")
    return re.sub(r"[^\w]+", " ", s).strip()


@dataclass
class App:
    id: str
    path: str
    name: str
    names: list[str]
    exec: str


def _app_dirs() -> list[Path]:
    home = Path.home()
    data_dirs = os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":")
    dirs = [home / ".local/share/applications"]
    dirs += [Path(d) / "applications" for d in data_dirs]
    dirs += [Path("/var/lib/flatpak/exports/share/applications"),
             home / ".local/share/flatpak/exports/share/applications"]
    seen, out = set(), []
    for d in dirs:
        if d.is_dir() and d not in seen:
            seen.add(d)
            out.append(d)
    return out


_apps_cache: tuple[float, list[App]] | None = None


def apps() -> list[App]:
    global _apps_cache
    if _apps_cache and time.time() - _apps_cache[0] < 120:
        return _apps_cache[1]
    found: dict[str, App] = {}
    for d in _app_dirs():
        for f in sorted(d.rglob("*.desktop")):
            app_id = str(f.relative_to(d)).replace("/", "-")
            if app_id in found:
                continue
            cp = configparser.RawConfigParser(strict=False, interpolation=None)
            cp.optionxform = str
            try:
                cp.read(f, encoding="utf-8")
                e = cp["Desktop Entry"]
            except Exception:
                continue
            if e.get("Type", "Application") != "Application":
                continue
            if e.get("NoDisplay", "false").lower() == "true" or e.get("Hidden", "false").lower() == "true":
                continue
            names = [e.get("Name", "")]
            for key in ("Name[bg]", "GenericName", "GenericName[bg]", "X-GNOME-FullName"):
                if e.get(key):
                    names.append(e[key])
            for key in ("Keywords", "Keywords[bg]"):
                names += [k for k in e.get(key, "").split(";") if k]
            names.append(app_id.removesuffix(".desktop").split(".")[-1])
            found[app_id] = App(app_id, str(f), e.get("Name", app_id), [n for n in names if n],
                                e.get("Exec", ""))
    result = list(found.values())
    _apps_cache = (time.time(), result)
    return result


ALIASES = {
    "калкулатор": "kcalc", "calculator": "kcalc", "браузър": "browser", "браузъра": "browser",
    "терминал": "konsole", "терминала": "konsole", "terminal": "konsole",
    "файлове": "dolphin", "files": "dolphin", "file manager": "dolphin", "файловия мениджър": "dolphin",
    "настройки": "systemsettings", "settings": "systemsettings", "system settings": "systemsettings",
    "текстов редактор": "kwrite", "text editor": "kwrite", "бележник": "kwrite", "notepad": "kwrite",
    "зен": "zen", "файърфокс": "firefox", "хром": "chrome", "гугъл хром": "chrome",
    "вайбър": "viber", "спотифай": "spotify", "дискорд": "discord", "телеграм": "telegram",
    "стийм": "steam", "кейт": "kate", "долфин": "dolphin", "конзола": "konsole",
}


def find_app(query: str) -> App | None:
    q = _norm(query)
    q = _norm(ALIASES.get(q, q))
    if q in ("browser",):
        q = _norm(default_browser_name() or "firefox")
    best, best_score = None, -1.0
    for app in apps():
        for i, n in enumerate(app.names):
            nn = _norm(n)
            if not nn:
                continue
            if nn == q:
                score = 100.0
            elif q in nn.split():
                score = 70.0
            elif nn.startswith(q) or (len(nn) > 3 and q.startswith(nn)):
                score = 60.0
            elif len(q) > 3 and q in nn:
                score = 40.0
            else:
                continue
            # Prefer the main name over keywords, and short names over long ones.
            score -= min(i, 5) * 2 + len(nn) / 20
            if score > best_score:
                best, best_score = app, score
    return best


def default_browser_name() -> str | None:
    try:
        out = subprocess.run(["xdg-settings", "get", "default-web-browser"], capture_output=True,
                             text=True, timeout=3).stdout.strip()
        return out.removesuffix(".desktop") or None
    except Exception:
        return None


def launch(app: App) -> None:
    exe = shutil.which("gtk-launch")
    if exe:
        cmd = [exe, app.id.removesuffix(".desktop")]
    else:
        cmd = ["kioclient", "exec", app.path]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def is_own(w: dict | None) -> bool:
    return bool(w) and ((w.get("app") or "").lower() == OWN_APP_ID or
                        (w.get("desktopFile") or "").lower() == OWN_APP_ID)


BROWSERS = {"zen", "firefox", "chromium", "chrome", "google-chrome", "brave", "brave-browser", "vivaldi",
            "opera", "microsoft-edge", "librewolf", "floorp", "org.mozilla.firefox"}
# Apps whose window titles echo conversation or command text: a title match there is
# usually an accident (a T3 Code thread called "Google Play …" is not Google Play).
CHATTY_TITLES = {"com.t3tools.t3code", "t3code", "t3 code", "konsole", "org.kde.konsole", "kitty", "alacritty",
                 "foot", "org.gnome.ptyxis", "code", "code-oss", "cursor", "kate", "org.kde.kate"}


def find_window(query: str) -> dict | None:
    """The window for an app name, or else for a part of a window title.

    The app name wins over titles. Among title matches browsers come first and apps whose
    titles are free text (chat and terminal apps, editors) last.
    """
    q = _norm(ALIASES.get(_norm(query), query))
    app = find_app(query)
    app_keys = set()
    if app:
        app_keys = {_norm(app.id.removesuffix(".desktop")), _norm(app.name),
                    _norm(app.id.removesuffix(".desktop").split(".")[-1])}
    by_app, by_title = [], []
    for w in kwin.windows():   # topmost first
        if is_own(w):
            continue
        keys = {_norm(w.get("app") or ""), _norm(w.get("desktopFile") or ""),
                _norm((w.get("desktopFile") or "").split(".")[-1])}
        cq = re.sub(r"\W", "", q)
        if q in keys or (app_keys & keys) or (len(cq) >= 4 and any(
                re.sub(r"\W", "", k).endswith(cq) for k in keys if k)):
            by_app.append(w)
        elif len(q) > 2 and q in _norm(w.get("title", "")):
            by_title.append(w)
    if by_app:
        return by_app[0]
    def rank(w):
        a = (w.get("app") or "").lower()
        return (a in CHATTY_TITLES, a not in BROWSERS)
    by_title.sort(key=rank)
    return by_title[0] if by_title else None


def wait_for_window(query: str, timeout: float = 8.0) -> dict | None:
    end = time.time() + timeout
    while time.time() < end:
        w = find_window(query)
        if w:
            return w
        time.sleep(0.25)
    return None


# ---------------------------------------------------------------- clipboard typing

def clipboard_get() -> bytes | None:
    try:
        r = subprocess.run(["wl-paste", "--no-newline"], capture_output=True, timeout=2)
        return r.stdout if r.returncode == 0 else None
    except Exception:
        return None


def clipboard_set(data: bytes) -> None:
    subprocess.run(["wl-copy"], input=data, timeout=3)


def paste_text(vin, text: str, target: dict | None) -> None:
    """Type text in any layout (Bulgarian too) by pasting it, then put the clipboard back."""
    previous = clipboard_get()
    clipboard_set(text.encode())
    time.sleep(0.08)
    app = ((target or {}).get("app") or "").lower()
    combo = "ctrl+shift+v" if app in TERMINALS else "ctrl+v"
    vin.press(combo)
    time.sleep(0.25)
    if previous is not None:
        clipboard_set(previous)
