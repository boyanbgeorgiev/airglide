"""The desktop: screenshots, apps, windows, clipboard typing."""
from __future__ import annotations

import configparser
import io
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from . import kwin

MAC = sys.platform == "darwin"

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
    ox: float = 0.0     # desktop point at the image's top left (macOS: a screen left of / above the main one)
    oy: float = 0.0

    def to_desktop(self, x: float, y: float) -> tuple[float, float]:
        x = min(max(x, 0), self.width - 1)
        y = min(max(y, 0), self.height - 1)
        return self.ox + x * self.desktop_w / self.width, self.oy + y * self.desktop_h / self.height

    def to_image(self, x: float, y: float) -> tuple[int, int]:
        return (round((x - self.ox) * self.width / self.desktop_w),
                round((y - self.oy) * self.height / self.desktop_h))


def desktop_bounds() -> tuple[float, float, int, int]:
    """(left, top, width, height) of all screens together, in desktop pixels / points."""
    screens = kwin.screens()
    x0 = min(s["x"] for s in screens)
    y0 = min(s["y"] for s in screens)
    w = max(s["x"] + s["w"] for s in screens) - x0
    h = max(s["y"] + s["h"] for s in screens) - y0
    return x0, y0, int(w), int(h)


def desktop_size() -> tuple[int, int]:
    if MAC:
        _, _, w, h = desktop_bounds()
        return w, h
    screens = kwin.screens()
    w = max(s["x"] + s["w"] for s in screens)
    h = max(s["y"] + s["h"] for s in screens)
    return int(w), int(h)


def _mac_capture() -> Image.Image:
    """All screens in one picture (Retina pixels). Needs the Screen Recording permission."""
    try:
        import Quartz
        cg = Quartz.CGWindowListCreateImage(Quartz.CGRectInfinite, Quartz.kCGWindowListOptionOnScreenOnly,
                                            Quartz.kCGNullWindowID, Quartz.kCGWindowImageDefault)
        if cg is not None:
            w, h = Quartz.CGImageGetWidth(cg), Quartz.CGImageGetHeight(cg)
            data = Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(cg))
            return Image.frombuffer("RGBA", (w, h), bytes(data), "raw", "BGRA",
                                    Quartz.CGImageGetBytesPerRow(cg), 1)
    except Exception:
        pass
    x0, y0, w, h = desktop_bounds()
    fd, path = tempfile.mkstemp(prefix="airglide-shot-", suffix=".png")
    os.close(fd)
    try:
        subprocess.run(["screencapture", "-x", "-t", "png", f"-R{int(x0)},{int(y0)},{w},{h}", path],
                       check=True, timeout=15)
        img = Image.open(path)
        img.load()
        return img
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


KWIN_NO = ("NoAuthorized", "AccessDenied", "UnknownMethod")   # answers that mean "not this program"
KWIN_AGAIN = 60.0          # seconds after such a "no" before this process asks KWin again
_kwin_later = 0.0
way = ""                   # how the last picture was taken: "kwin", "helper", "spectacle" or "mac"


def _from_kwin(bus) -> tuple[int, int, int, bytes] | None:
    """(width, height, stride, BGRA bytes) of the whole desktop."""
    import dbus
    obj = bus.get_object("org.kde.KWin", "/org/kde/KWin/ScreenShot2", introspect=False)
    r, w = os.pipe()
    with os.fdopen(r, "rb") as f:
        try:
            # The signature in full: without it dbus-python asks KWin first, and when KWin is too busy
            # to say, it guesses "a{sb}" and gets "no such method".
            meta = obj.CaptureWorkspace({"native-resolution": True}, dbus.types.UnixFd(w), signature="a{sv}h",
                                        dbus_interface="org.kde.KWin.ScreenShot2", timeout=10)
        finally:
            os.close(w)
        data = f.read()
    width, height, stride = int(meta["width"]), int(meta["height"]), int(meta["stride"])
    if int(meta.get("format", 6)) not in (4, 5, 6) or len(data) < stride * height:   # QImage RGB32 / ARGB32(_Premultiplied)
        return None
    return width, height, stride, data


def _picture(got) -> Image.Image | None:
    return got and Image.frombuffer("RGBA", got[:2], got[3], "raw", "BGRA", got[2], 1)


def kwin_capture() -> Image.Image | None:
    """The whole desktop straight from KWin (~0.1 s; spectacle takes 1.5 s, or 6-7 s on a busy computer).

    KWin only allows this for programs whose .desktop file lists the interface; install.sh adds
    one for Airglide's own copy of the Python interpreter (airglide-python).
    """
    global _kwin_later
    if time.monotonic() < _kwin_later:
        return None
    try:
        import dbus
        return _picture(_from_kwin(dbus.SessionBus()))
    except Exception as e:
        if any(x in str(e) for x in KWIN_NO):
            _kwin_later = time.monotonic() + KWIN_AGAIN
            print(f"screenshots: KWin said no to this process ({str(e)[:120]})", file=sys.stderr, flush=True)
        return None


def _helper() -> str:
    """The interpreter KWin takes pictures for."""
    p = Path(sys.prefix) / "bin" / "airglide-python"
    return str(p) if p.exists() else ""


_helper_later = 0.0


def helper_capture() -> Image.Image | None:
    """The same picture taken by a new process, ~0.3 s. KWin knows a program by its file, so it
    refuses one that has been running since before an update replaced that file."""
    global _helper_later
    exe = _helper()
    if not exe or time.monotonic() < _helper_later:
        return None
    for again in (False, True):
        try:
            r = subprocess.run([exe, "-m", "airglide.desktop"], capture_output=True, timeout=12,
                               env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)})
            head, _, data = r.stdout.partition(b"\n")
            if r.returncode == 0 and data:
                w, h, stride = map(int, head.split())
                return _picture((w, h, stride, data))
            if again or not any(x.encode() in r.stderr for x in KWIN_NO) or not shutil.which("kbuildsycoca6"):
                break
            subprocess.run(["kbuildsycoca6"], capture_output=True, timeout=20)   # KWin finds the .desktop file through it
        except (OSError, ValueError, subprocess.SubprocessError):
            break
    _helper_later = time.monotonic() + KWIN_AGAIN
    print("screenshots: only spectacle works, which is slow", file=sys.stderr, flush=True)
    return None


def _spectacle() -> Image.Image:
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
    return img


def capture() -> Image.Image:
    global way
    if MAC:
        way = "mac"
        return _mac_capture()
    for way, take in (("kwin", kwin_capture), ("helper", helper_capture)):
        if (img := take()) is not None:
            return img
    way = "spectacle"
    return _spectacle()


def screenshot(desktop_w: int, desktop_h: int, max_tokens: int = MAX_TOKENS, max_edge: int = MAX_EDGE) -> Shot:
    ox = oy = 0.0
    if MAC:
        ox, oy, desktop_w, desktop_h = desktop_bounds()
    img = capture()
    img = img.convert("RGB")
    # spectacle captures in physical pixels; the input device works in logical ones.
    w, h = resized_size(img.width, img.height, max_edge, max_tokens)
    if (w, h) != img.size:
        img = img.resize((w, h), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return Shot(buf.getvalue(), w, h, desktop_w, desktop_h, ox, oy)


def zoom(region, shot: Shot) -> bytes:
    """Returns JPEG bytes."""
    """Crop a region (in Claude's screenshot coordinates) from a fresh full-resolution capture."""
    img = capture().convert("RGB")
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


MAC_APP_DIRS = [Path("/Applications"), Path("/Applications/Utilities"), Path("/System/Applications"),
                Path("/System/Applications/Utilities"), Path.home() / "Applications",
                Path("/System/Library/CoreServices/Applications")]


def _mac_apps() -> list[App]:
    """.app bundles: name, display name, the Bulgarian name if the app has one."""
    import plistlib
    found: dict[str, App] = {}
    for d in MAC_APP_DIRS:
        if not d.is_dir():
            continue
        for app in sorted(d.glob("*.app")):
            try:
                info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
            except Exception:
                info = {}
            bid = str(info.get("CFBundleIdentifier") or app.stem)
            if bid in found:
                continue
            names = [app.stem, str(info.get("CFBundleDisplayName") or ""), str(info.get("CFBundleName") or "")]
            for lproj in ("bg.lproj", "bg_BG.lproj"):
                strings = app / "Contents/Resources" / lproj / "InfoPlist.strings"
                if strings.exists():
                    try:
                        loc = plistlib.loads(strings.read_bytes())
                        names += [str(loc.get("CFBundleDisplayName") or ""), str(loc.get("CFBundleName") or "")]
                    except Exception:
                        pass
            names.append(bid.split(".")[-1])
            found[bid] = App(bid, str(app), app.stem, [n for n in names if n], "")
    return list(found.values())


def apps() -> list[App]:
    global _apps_cache
    if _apps_cache and time.time() - _apps_cache[0] < 120:
        return _apps_cache[1]
    if MAC:
        result = _mac_apps()
        _apps_cache = (time.time(), result)
        return result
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
    "калкулатор": "kcalc", "калкулатора": "kcalc", "calculator": "kcalc", "браузър": "browser", "браузъра": "browser",
    "терминал": "konsole", "терминала": "konsole", "terminal": "konsole",
    "файлове": "dolphin", "files": "dolphin", "file manager": "dolphin", "файловия мениджър": "dolphin",
    "настройки": "systemsettings", "settings": "systemsettings", "system settings": "systemsettings",
    "текстов редактор": "kwrite", "text editor": "kwrite", "бележник": "kwrite", "notepad": "kwrite",
    "зен": "zen", "файърфокс": "firefox", "хром": "chrome", "гугъл хром": "chrome",
    "вайбър": "viber", "спотифай": "spotify", "дискорд": "discord", "телеграм": "telegram",
    "стийм": "steam", "кейт": "kate", "долфин": "dolphin", "конзола": "konsole",
}


MAC_ALIASES = {
    "калкулатор": "calculator", "калкулатора": "calculator", "kcalc": "calculator",
    "терминал": "terminal", "терминала": "terminal", "konsole": "terminal", "конзола": "terminal",
    "файлове": "finder", "files": "finder", "file manager": "finder", "файловия мениджър": "finder",
    "finder": "finder", "файндър": "finder", "dolphin": "finder",
    "настройки": "system settings", "settings": "system settings", "systemsettings": "system settings",
    "текстов редактор": "textedit", "text editor": "textedit", "бележник": "textedit", "notepad": "textedit",
    "kwrite": "textedit", "бележки": "notes", "notes": "notes", "поща": "mail", "mail": "mail",
    "календар": "calendar", "съобщения": "messages", "сафари": "safari", "снимки": "photos",
    "музика": "music", "спотифай": "spotify", "вайбър": "viber", "телеграм": "telegram",
    "хром": "google chrome", "гугъл хром": "google chrome", "chrome": "google chrome",
    "файърфокс": "firefox", "зен": "zen", "дискорд": "discord", "слак": "slack",
    "браузър": "browser", "браузъра": "browser",
}


def find_app(query: str) -> App | None:
    q = _norm(query)
    q = _norm((MAC_ALIASES if MAC else ALIASES).get(q, q))
    if q in ("browser",):
        q = _norm((default_browser_name() or "safari").split(".")[-1] if MAC else (default_browser_name() or "firefox"))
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


_browser_name: list = []


def default_browser_name() -> str | None:
    if _browser_name:
        return _browser_name[0]
    if MAC:   # the bundle id of the app that opens https links, e.g. com.apple.safari
        try:
            from AppKit import NSBundle, NSURL, NSWorkspace
            url = NSWorkspace.sharedWorkspace().URLForApplicationToOpenURL_(NSURL.URLWithString_("https://"))
            bid = NSBundle.bundleWithURL_(url).bundleIdentifier() if url else None
            _browser_name.append(str(bid).lower() if bid else None)
        except Exception:
            _browser_name.append(None)
        return _browser_name[0]
    try:
        out = subprocess.run(["xdg-settings", "get", "default-web-browser"], capture_output=True,
                             text=True, timeout=3).stdout.strip()
        _browser_name.append(out.removesuffix(".desktop") or None)
        return _browser_name[0]
    except Exception:
        return None


def launch(app: App) -> None:
    if MAC:
        subprocess.Popen(["open", "-a", app.path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return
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
            "opera", "microsoft-edge", "librewolf", "floorp", "org.mozilla.firefox",
            "safari", "com.apple.safari", "com.google.chrome", "company.thebrowser.browser", "arc",
            "app.zen-browser.zen", "com.brave.browser", "com.microsoft.edgemac", "org.mozilla.firefox",
            "com.vivaldi.vivaldi", "com.operasoftware.opera", "app.zen-browser"}
# Apps whose window titles echo conversation or command text: a title match there is
# usually an accident (a T3 Code thread called "Google Play …" is not Google Play).
CHATTY_TITLES = {"com.t3tools.t3code", "t3code", "t3 code", "konsole", "org.kde.konsole", "kitty", "alacritty",
                 "foot", "org.gnome.ptyxis", "code", "code-oss", "cursor", "kate", "org.kde.kate"}


# The person talks to Airglide from T3 Code, so it is usually in front: it never gets typed
# text, keys or clicks by default. The assistant works there only after naming it
# (switch_to_app / open_app 'T3 Code' or window 'T3 Code'), for the rest of that request.
PROTECTED = {"com.t3tools.t3code", "t3code", "t3 code", "t3-code"}
PROTECTED_MSG = ("T3 Code is where the person talks to you from, so it is only used when named: "
                 "nothing was done there. If they explicitly asked for something in T3 Code, first call "
                 "switch_to_app 'T3 Code' (or pass window 'T3 Code'); otherwise do the task in its own app "
                 "(anything on the web in Zen).")


def is_protected(w: dict | None) -> bool:
    if not w:
        return False
    keys = {(w.get("app") or "").lower(), (w.get("desktopFile") or "").lower()}
    return any(k in PROTECTED or k.endswith(".t3code") for k in keys if k)


def names_protected(query: str) -> bool:
    return re.sub(r"[\W_]", "", (query or "").lower()) in {"t3code", "t3", "comt3toolst3code"}


def is_browser(w: dict | None) -> bool:
    if not w:
        return False
    keys = {(w.get("app") or "").lower(), (w.get("desktopFile") or "").lower()}
    return any(k in BROWSERS or k.endswith("-browser") or k.split(".")[-1] in BROWSERS for k in keys if k)


def browser_window() -> dict | None:
    """The topmost window of the default browser (Zen), or else of any browser."""
    want = _norm((default_browser_name() or "zen").split("-")[0])
    wins = [w for w in kwin.windows() if not is_own(w) and is_browser(w)]
    for w in wins:
        if want and want in _norm((w.get("app") or "") + " " + (w.get("desktopFile") or "")):
            return w
    return wins[0] if wins else None


def window_at(x: float, y: float) -> dict | None:
    """The topmost visible window under a desktop point."""
    for w in kwin.windows():   # topmost first
        if w.get("minimized"):
            continue
        if w["x"] <= x < w["x"] + w["w"] and w["y"] <= y < w["y"] + w["h"]:
            return w
    return None


def normalize_url(url: str) -> str:
    url = (url or "").strip()
    if re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I):
        return url
    if re.match(r"^[\w.-]+\.[a-z]{2,}(:\d+)?(/.*)?$", url, re.I) or url.startswith("localhost"):
        return "https://" + url
    from urllib.parse import quote_plus
    return "https://www.google.com/search?q=" + quote_plus(url)


def open_url(url: str, timeout: float = 6.0, stop=None) -> dict | None:
    """Open an address in a new tab of the default browser (Zen) and bring it to the front."""
    url = normalize_url(url)
    browser = default_browser_name() or "zen-browser"
    exe = None if MAC else (shutil.which(browser) or shutil.which("zen-browser"))
    if MAC:
        cmd = ["open", url]
    elif exe:
        cmd = [exe, url]
    elif shutil.which("gtk-launch"):
        cmd = ["gtk-launch", browser, url]
    else:
        cmd = ["xdg-open", url]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    end = time.time() + timeout
    w = None
    while time.time() < end:
        time.sleep(0.4)
        w = browser_window()
        if w or (stop is not None and stop.is_set()):
            break
    if w and not (stop is not None and stop.is_set()):
        kwin.activate(w["id"])
    return w


def find_window(query: str, allow_protected: bool = False) -> dict | None:
    """The window for an app name, or else for a part of a window title.

    The app name wins over titles. Among title matches browsers come first and apps whose
    titles are free text (chat and terminal apps, editors) last. T3 Code is left out unless
    allow_protected.
    """
    q = _norm((MAC_ALIASES if MAC else ALIASES).get(_norm(query), query))
    app = find_app(query)
    app_keys = set()
    if app:
        app_keys = {_norm(app.id.removesuffix(".desktop")), _norm(app.name),
                    _norm(app.id.removesuffix(".desktop").split(".")[-1])}
    by_app, by_title = [], []
    for w in kwin.windows():   # topmost first
        if is_own(w) or (is_protected(w) and not allow_protected):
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


def wait_for_window(query: str, timeout: float = 8.0, stop=None) -> dict | None:
    """stop: an event that ends the waiting (None then: the window is not to be brought to the front)."""
    end = time.time() + timeout
    while time.time() < end and not (stop is not None and stop.is_set()):
        w = find_window(query)
        if w:
            return w
        time.sleep(0.25)
    return None


# ---------------------------------------------------------------- clipboard typing

def clipboard_get() -> bytes | None:
    try:
        r = subprocess.run(["pbpaste"] if MAC else ["wl-paste", "--no-newline"], capture_output=True, timeout=2)
        return r.stdout if r.returncode == 0 else None
    except Exception:
        return None


def clipboard_set(data: bytes) -> None:
    subprocess.run(["pbcopy"] if MAC else ["wl-copy"], input=data, timeout=3)


def paste_text(vin, text: str, target: dict | None) -> None:
    """Type text in any layout (Bulgarian too) by pasting it, then put the clipboard back."""
    previous = clipboard_get()
    clipboard_set(text.encode())
    time.sleep(0.08)
    app = ((target or {}).get("app") or "").lower()
    combo = "cmd+v" if MAC else "ctrl+shift+v" if app in TERMINALS else "ctrl+v"
    vin.press(combo)
    time.sleep(0.25)
    if previous is not None:
        clipboard_set(previous)


if __name__ == "__main__":        # helper_capture()
    import dbus
    got = _from_kwin(dbus.SessionBus())
    if got is None:
        sys.exit("KWin sent a picture in a format it does not know")
    sys.stdout.buffer.write(b"%d %d %d\n" % got[:3] + got[3])
