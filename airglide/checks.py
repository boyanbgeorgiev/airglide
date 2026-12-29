"""The check-up: what works on this computer, what does not, and the one thing that fixes it.

Every check is a small function of the host. It may be slow (network, KWin, a screenshot), so
`Runner` runs them all at the same time in threads and hands each result over by a signal; one
that hangs is reported as such and holds nobody up. No widgets here.
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, Signal

from . import config, plat


@dataclass(frozen=True)
class Result:
    state: str                 # ok, warn (works worse than it should), bad (does not work), wait (not known yet)
    title: str
    fact: str = ""             # ok, wait: how it works now, in a few words
    why: str = ""              # warn, bad: what that means for the person
    button: str = ""           # warn, bad: always one
    action: str = ""           # what the button does: see go(), fix(); "retry" and "copy:<text>" are the page's

    @property
    def problem(self) -> bool:
        return self.state in ("warn", "bad")


@dataclass(frozen=True)
class Check:
    id: str
    name: str                  # what it is called while it runs
    run: Callable              # run(host) -> Result, or None when it does not apply here
    limit: float = 10.0        # s; after that it counts as stuck


AGAIN = ("Опитай пак", "retry")
ONLY_SHORT = "Без него стават само кратките команди."


# ---------------------------------------------------------------- helpers
def took(s: float) -> str:
    """0,06 s · 0,4 s · 2 s"""
    return (f"{max(s, .01):.2f}" if s < .095 else f"{s:.1f}".removesuffix(".0")).replace(".", ",") + " s"


def model_name(m: str) -> str:
    """claude-opus-5-5 -> Opus 5.5"""
    hit = re.fullmatch(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{6,})?", m or "")
    return f"{hit[1].capitalize()} {hit[2]}" + (f".{hit[3]}" if hit[3] else "") if hit else (m or "")


PACKAGES = {"pw-record": {"dnf": "pipewire-utils", "apt": "pipewire-bin", "pacman": "pipewire", "zypper": "pipewire-tools"},
            "spectacle": {"dnf": "spectacle", "apt": "kde-spectacle", "pacman": "spectacle", "zypper": "spectacle"}}


def install_command(program: str) -> str:
    """How this Linux installs a missing program."""
    for tool, how in (("dnf", "dnf install"), ("apt", "apt install"), ("pacman", "pacman -S"), ("zypper", "zypper install")):
        if shutil.which(tool):
            return f"sudo {how} {PACKAGES[program][tool]}"
    return f"sudo dnf install {PACKAGES[program]['dnf']}"


def _out(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


# ---------------------------------------------------------------- the network
class BadKey(Exception):
    """The service answered that the key is wrong."""


class Spent(Exception):
    """The key is fine, its limit for today is not."""


_online: list = [0.0, True]
_online_lock = threading.Lock()


def online() -> bool:
    """Can we reach the services at all? Asked by several checks at once, so it is remembered a little."""
    with _online_lock:
        if time.monotonic() - _online[0] > 5:
            ok = False
            for name in ("api.anthropic.com", "api.groq.com"):
                try:
                    socket.create_connection((name, 443), 2.5).close()
                    ok = True
                    break
                except OSError:
                    continue
            _online[:] = [time.monotonic(), ok]
        return _online[1]


def _get(url: str, headers: dict) -> float:
    """Ask for something free with a key. Returns how long the answer took."""
    import httpx
    t = time.monotonic()
    r = httpx.get(url, headers=headers, timeout=httpx.Timeout(6.0, connect=4.0))
    if r.status_code == 401:
        raise BadKey
    if r.status_code != 429:         # too many requests: the key is fine
        r.raise_for_status()
    return time.monotonic() - t


def ask_groq(key: str) -> float:
    """The list of models: it checks the key and costs nothing of the daily limit."""
    return _get("https://api.groq.com/openai/v1/models", {"Authorization": f"Bearer {key}"})


def ask_anthropic(key: str) -> float:
    return _get("https://api.anthropic.com/v1/models?limit=1", {"x-api-key": key, "anthropic-version": "2023-06-01"})


def ask_cloudflare(account: str, token: str) -> float:
    """Recognise a second of silence, just as a dictation would: only that shows that the account
    and the token fit together (it costs under one of the 10,000 free neurons a day)."""
    import httpx

    from .speech import RATE, CloudflareTranscriber
    t = time.monotonic()
    try:
        CloudflareTranscriber(account, token)(bytes(2 * RATE))
    except RuntimeError as e:
        if "не е валиден" in str(e):
            raise BadKey from e
        if "лимит" in str(e):
            raise Spent from e
        raise
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (400, 404):      # there is no such account
            raise BadKey from e
        raise
    return time.monotonic() - t


# ---------------------------------------------------------------- thinking
def check_claude(host) -> Result:
    from .claude_code import claude_path, logged_in
    s = host.settings
    if s.effective_backend() == "subscription":
        if claude_path() is None:
            return Result("bad", "Claude Code го няма на този компютър", why=ONLY_SHORT, button="Как се инсталира",
                          action="install")
        if not logged_in():
            return Result("bad", "Не си влязъл в Claude", why=ONLY_SHORT, button="Влез", action="login")
        good = Result("ok", "Claude", "през абонамента ти" + (f", {model_name(s.code_model)}" if s.code_model else ""))
        return good if online() else _no_net()
    key = config.get_api_key()
    if not key and config.KEYRING_USER in config.unread:
        return Result("bad", f"{plat.KEYRING} не се отваря", "", "API ключът за Claude е там. Дотогава стават само "
                      "кратките команди.", *AGAIN)
    if not key and s.backend == "api":
        return Result("bad", "Няма API ключ за Claude", why=ONLY_SHORT, button="Добави ключ", action="settings:think")
    if not key:                          # nothing is chosen yet
        if claude_path() is not None and not logged_in():
            return Result("bad", "Не си влязъл в Claude", why=ONLY_SHORT, button="Влез", action="login")
        return Result("bad", "Claude още не е настроен", why="Влез с абонамента си или добави API ключ. Дотогава стават "
                      "само кратките команди.", button="Настрой Claude", action="settings:think")
    if not online():
        return _no_net()
    try:
        ask_anthropic(key)
    except BadKey:
        return Result("bad", "API ключът за Claude не става", why="Anthropic не го приема. Дотогава стават само кратките "
                      "команди.", button="Смени ключа", action="settings:think")
    except Exception:
        return Result("bad", "Claude не отговаря", "", "Кратките команди работят и без него.", *AGAIN)
    return Result("ok", "Claude", f"с API ключ, {model_name(s.model)}")


def _no_net() -> Result:
    return Result("bad", "Няма интернет", "", "Claude и разпознаването в облака чакат. Кратките команди работят.", *AGAIN)


# ---------------------------------------------------------------- hearing
def check_mic(host) -> Result:
    """Only asks about the microphone; nothing is recorded."""
    from .speech import mic_command
    if plat.MAC:
        from . import macperm
        ok = macperm.microphone()
        if ok is False:
            return Result("bad", "Нямам достъп до микрофона", why="macOS още не ми го е разрешил. Без него не мога да те чуя.",
                          button="Разреши", action="mac:mic")
        return Result("ok", "Микрофон", "разрешен" if ok else "macOS ще попита при първото говорене")
    program = mic_command()[0]
    if shutil.which(program) is None:
        return Result("bad", "Не мога да записвам", why="Липсва програмата за запис pw-record. Инсталира се с една команда.",
                      button="Копирай командата", action="copy:" + install_command("pw-record"))
    if shutil.which("wpctl") is None:
        return Result("ok", "Микрофон", "готов")
    vol = re.search(r"Volume:\s*([\d.]+)(.*)", _out("wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"))
    if not vol:
        return Result("bad", "Не намирам микрофон", "", "Включи микрофон или слушалки и опитай пак.", *AGAIN)
    level, muted = float(vol[1]), "MUTED" in vol[2]
    if muted or level < .05:
        return Result("bad", "Микрофонът е заглушен" if muted else "Микрофонът е намален докрай",
                      why="Няма да те чуя, докато не го пуснеш.", button="Пусни го", action="unmute")
    return Result("ok", "Микрофон", f"{mic_kind()}, сила {round(level * 100)}%".lstrip(", "))


def mic_kind() -> str:
    """Built in, USB, Bluetooth. Not its name: that often holds the name of the person."""
    node = re.search(r'node\.name = "([^"]*)"', _out("wpctl", "inspect", "@DEFAULT_AUDIO_SOURCE@"))
    name = node[1].lower() if node else ""
    return "през Bluetooth" if "bluez" in name else "през USB" if "usb" in name else "вграден" if "pci" in name else "включен"


def _service(host, name: str):
    """The running Groq or Cloudflare object: it knows whether its limit has run out."""
    cloud = getattr(host.listener, "cloud", None)
    return next((p for p in getattr(cloud, "providers", None) or [cloud] if name in type(p).__name__), None)


def _spent(service) -> bool:
    """Its limit ran out for a long time, not only for this minute."""
    try:
        return service is not None and service.wait_time() > 120
    except Exception:
        return False


def _reserve_set(host) -> bool:
    return bool(host.settings.cloudflare_account and config.get_cloudflare_token())


def _otherwise(host, net: bool = True) -> str:
    """Who turns speech into text when Groq does not, or "" when nobody does."""
    if net and _reserve_set(host):
        return "през Cloudflare"
    li = host.listener
    here = li._model is not None or have_model(str(li.model_size))
    return "през компютъра и бъркам повече" if here else ""


def check_speech(host) -> Result:
    s = host.settings
    if s.speech_service != "groq":
        return Result("ok", "Разпознаване", "само на този компютър")
    key = config.get_groq_key()
    if key and not online():             # check_claude says that there is no internet
        return Result("ok", "Разпознаване", "през компютъра, докато няма интернет")
    other = _otherwise(host)
    state = "warn" if other else "bad"
    until = f"Дотогава слушам {other}." if other else "Дотогава не мога да те чуя."
    if not key and config.GROQ_USER in config.unread:
        return Result(state, f"{plat.KEYRING} не се отваря", "", "Ключовете за разпознаване са там. " + until, *AGAIN)
    if not key:
        why = "Слушам през Cloudflare. С Groq е по-точно, и ключът е безплатен." if other == "през Cloudflare" else \
            "Слушам през компютъра и бъркам повече. Ключът е безплатен." if other else \
            "Без него не мога да те чуя. Безплатен е."
        return Result(state, "Няма ключ за Groq", why=why, button="Добави Groq", action="settings:speech")
    try:
        t = ask_groq(key)
    except BadKey:
        return Result(state, "Ключът за Groq не става", why="Groq не го приема. " + until, button="Смени ключа",
                      action="settings:speech")
    except Exception:
        return Result(state, "Groq не отговаря", "", until, *AGAIN)
    groq = _service(host, "Groq")
    if _spent(groq):
        if _reserve_set(host):
            return Result("ok", "Разпознаване", "Groq стигна лимита си, слушам през Cloudflare")
        return Result(state, "Лимитът на Groq свърши за днес", why=until, button="Добави Cloudflare", action="settings:speech")
    left = (getattr(groq, "left", None) or {}).get(s.groq_model)
    return Result("ok", "Разпознаване", f"Groq {s.groq_model.removeprefix('whisper-')}, "
                  + (f"остават {left} фрази днес" if left is not None else f"отговори за {took(t)}"))


def check_reserve(host) -> Result | None:
    if host.settings.speech_service != "groq":
        return None
    if not _reserve_set(host):
        if not config.get_groq_key() or config.CLOUDFLARE_USER in config.unread:
            return None                  # first the main one: check_speech says so
        return Result("warn", "Няма резерва за Groq", why="След лимита му слушам през компютъра и бъркам повече.",
                      button="Добави Cloudflare", action="settings:speech")
    if _spent(_service(host, "Cloudflare")):
        return Result("ok", "Резерва за Groq", "Cloudflare, лимитът му свърши за днес")
    if not online():
        return None
    try:
        t = ask_cloudflare(host.settings.cloudflare_account, config.get_cloudflare_token())
    except BadKey:
        return Result("warn", "Ключът за Cloudflare не става", why="Провери Account ID и токена. Дотогава Groq е без резерва.",
                      button="Смени ключа", action="settings:speech")
    except Spent:
        return Result("ok", "Резерва за Groq", "Cloudflare, лимитът му свърши за днес")
    except Exception:
        return Result("warn", "Cloudflare не отговаря", "", "Дотогава Groq е без резерва.", *AGAIN)
    return Result("ok", "Резерва за Groq", f"Cloudflare, отговори за {took(t)}")


SIZES = {"tiny": "75 MB", "base": "145 MB", "small": "480 MB", "medium": "1,5 GB"}
_idle: dict[int, float] = {}             # listener -> since when nobody has been loading its model


def have_model(size: str) -> bool:
    """Is the Whisper model on this computer already?"""
    home = Path(os.environ.get("HF_HOME") or Path.home() / ".cache/huggingface")
    hub = Path(os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE") or home / "hub")
    return any(hub.glob(f"models--*--faster-whisper-{size}/snapshots/*/model.bin"))


def check_offline(host) -> Result:
    name, li = "Разпознаване без интернет", host.listener
    size = str(li.model_size)
    if li._model is not None:
        _idle.pop(id(li), None)
        return Result("ok", name, f"модел {size}, зареден")
    here = have_model(size)
    if here and li.cloud is not None and not getattr(li, "load_error", ""):
        _idle.pop(id(li), None)
        return Result("ok", name, f"модел {size}, зарежда се, ако облакът не отговори")
    lock = getattr(li, "_model_lock", None)
    if lock is not None and lock.locked():
        _idle.pop(id(li), None)
        return Result("wait", name, "моделът се зарежда" if here else
                      "свалям модела" + (f", {SIZES[size]}" if size in SIZES else ""))
    # Right after the start the other services are warmed up first, then this one is loaded.
    if time.monotonic() - _idle.setdefault(id(li), time.monotonic()) < 15:
        return Result("wait", name, "чака ред да се зареди")
    cloud = li.cloud is not None
    return Result("warn" if cloud else "bad", "Не мога да слушам без интернет",
                  why="Моделът на компютъра не се зареди. " + ("Ако облакът не отговори, няма да те чуя." if cloud else
                                                               "Дотогава не мога да те чуя."),
                  button="Зареди го" if here else "Свали го", action="load")


def check_voice(host) -> Result:
    from . import voice
    mine = host.settings.only_my_voice
    if not voice.has_profile():
        if not mine:
            return Result("ok", "Гласов отпечатък", "няма, слушам всички")
        return Result("warn", "Няма гласов отпечатък", why="Чувам и чужди гласове. Прочети 4 изречения, около минута.",
                      button="Настрой гласа ми", action="voice")
    if not mine:
        return Result("ok", "Гласов отпечатък", "записан, но изключен")
    if not voice.available():
        return Result("warn", "Не мога да позная гласа ти", why="Липсва sherpa-onnx. Дотогава слушам всички.",
                      button="Копирай командата", action=f"copy:{sys.executable} -m pip install sherpa-onnx")
    if not voice.MODEL_FILE.exists():
        return Result("warn", "Не мога да позная гласа ти", why="Липсва моделът за гласове. Дотогава слушам всички.",
                      button="Свали го", action="voice-model")
    return Result("ok", "Гласов отпечатък", "слушам само теб")


# ---------------------------------------------------------------- the desktop
MAC_AGAIN = "Достъпът е разрешен, но важи, след като ме пуснеш пак."


def check_keys(host) -> Result | None:
    if hasattr(host, "read_keys"):
        host.read_keys()                 # they may have changed them, or another program let them go
    ok = host.shortcuts_ok or {}
    talk, toggle = bool(ok.get("talk")), bool(ok.get("toggle"))
    if talk and toggle:
        return Result("ok", f"{plat.TALK_KEY} и {plat.TOGGLE_KEY}", "работят навсякъде")
    if plat.MAC:
        from . import macperm
        if not macperm.accessibility():
            return None                  # check_access says so
        return Result("bad", "Клавишите още не работят", why=MAC_AGAIN)
    if not talk and not toggle:
        return Result("bad", "Клавишите не работят", why="Друга програма ги ползва. Лентата се отваря и от иконата до часовника.",
                      button="Смени клавишите", action="settings:keys")
    key, instead = (plat.TALK_KEY, "Микрофонът се пуска и от лентата.") if not talk else \
        (plat.TOGGLE_KEY, "Лентата се отваря и от иконата до часовника.")
    return Result("warn", f"{key} не работи", why="Друга програма го ползва. " + instead, button="Смени клавиша",
                  action="settings:keys")


def check_access(host) -> Result | None:
    """Mac: one permission for clicks, keys, windows and buttons by name."""
    if not plat.MAC:
        return None
    from . import macperm
    if macperm.accessibility():
        return Result("ok", "Клавиатура, мишка и прозорци", "разрешени")
    return Result("bad", "Не мога да пиша и да кликам", why="Разреши ми „Достъпност“ (Accessibility). Без нея не работи и "
                  f"{plat.TALK_KEY}.", button="Разреши", action="mac:accessibility")


def check_windows(host) -> Result | None:
    if plat.MAC:
        return None
    from . import kwin
    try:
        kwin.cursor()
    except Exception:
        return Result("bad", "Не виждам прозорците", "", "KWin не отговаря. Без него не знам къде да пиша и да кликам.",
                      *AGAIN)
    return Result("ok", "Прозорци и курсор", "KWin отговаря")


def check_screen(host) -> Result:
    """Takes a picture of the screen, only to see that it works and how fast; it is not kept."""
    from . import desktop
    if plat.MAC:
        from . import macperm
        if not macperm.screen_recording():
            return Result("bad", "Не виждам екрана", why="Разреши ми „Запис на екрана“ (Screen Recording). Дотогава "
                          "Claude работи на сляпо.", button="Разреши", action="mac:screen")
    elif os.environ.get("QT_QPA_PLATFORM") == "offscreen":     # tests, CI
        return Result("ok", "Снимки на екрана", "няма екран")
    how, t = "", time.monotonic()
    try:
        if not plat.MAC:
            how = "през KWin" if desktop.kwin_capture() or desktop.helper_capture() else ""
        if not how:
            desktop.capture()
    except FileNotFoundError:
        return Result("bad", "Не виждам екрана", why="Липсва Spectacle. Дотогава Claude работи на сляпо.",
                      button="Копирай командата", action="copy:" + install_command("spectacle"))
    except Exception:
        return Result("bad", "Не виждам екрана", "", "Снимката не стана. Дотогава Claude работи на сляпо.", *AGAIN)
    t = time.monotonic() - t
    if plat.MAC:
        return Result("ok", "Снимки на екрана", f"готови за {took(t)}")
    if not how and t > 1:
        return Result("warn", "Снимките стават бавно", f"по {took(t)}", "KWin не ми ги дава направо. Излез и влез пак в "
                      "KDE, а ако не помогне, пусни install.sh.", *AGAIN)
    return Result("ok", "Снимки на екрана", f"{how}, {took(t)}" if how else f"през Spectacle, по-бавно: {took(t)}")


UINPUT = Path("/dev/uinput")
UINPUT_RULE = ("echo 'KERNEL==\"uinput\", TAG+=\"uaccess\"' | sudo tee /etc/udev/rules.d/60-airglide-uinput.rules && "
               "sudo udevadm control --reload && sudo udevadm trigger /dev/uinput")


def _virtual_devices() -> bool:
    """The system lists our keyboard and pointer: they were made and still exist."""
    try:
        return '"airglide keyboard"' in Path("/proc/bus/input/devices").read_text()
    except OSError:
        return False


def check_input(host) -> Result | None:
    if plat.MAC:
        return None
    if _virtual_devices() or os.access(UINPUT, os.W_OK):
        return Result("ok", "Клавиатура и мишка", f"екран {host.desktop_w}×{host.desktop_h}")
    return Result("bad", "Не мога да пиша и да кликам", why="Нямам достъп до виртуалната клавиатура. Пусни командата в "
                  "терминал и ме стартирай пак.", button="Копирай командата", action="copy:" + UINPUT_RULE)


# In this order they are shown, and of two problems the first one here comes first.
CHECKS = [
    Check("claude", "Claude", check_claude, 12),
    Check("mic", "Микрофон", check_mic, 8),
    Check("voice", "Гласов отпечатък", check_voice, 8),
    Check("speech", "Разпознаване", check_speech, 14),
    Check("reserve", "Резерва за Groq", check_reserve, 14),
    Check("offline", "Разпознаване без интернет", check_offline, 6),
    Check("keys", f"{plat.TALK_KEY} и {plat.TOGGLE_KEY}", check_keys, 6),
    *([Check("access", "Клавиатура, мишка и прозорци", check_access, 6)] if plat.MAC else
      [Check("windows", "Прозорци и курсор", check_windows, 11), Check("input", "Клавиатура и мишка", check_input, 6)]),
    Check("screen", "Снимки на екрана", check_screen, 16),
]


# ---------------------------------------------------------------- running them
class Runner(QObject):
    """Runs checks in threads. `result` is (run number, check id, Result or None); a stuck check is
    first reported as such, and if it answers after all, its real result follows."""
    result = Signal(int, str, object)

    def __init__(self):
        super().__init__()               # no parent: threads may outlive the page
        self.n = 0

    def start(self, host, checks=None) -> int:
        self.n += 1
        n = self.n
        checks = list(CHECKS if checks is None else checks)
        answered = {c.id: threading.Event() for c in checks}
        t0 = time.monotonic()

        def one(c: Check):
            try:
                r = c.run(host)
            except Exception as e:
                r = Result("warn", f"{c.name}: проверката не стана", "", scrub(f"{type(e).__name__}: {e}")[:120], *AGAIN)
            answered[c.id].set()
            self._send(n, c.id, r)

        def watch():
            for c in sorted(checks, key=lambda c: c.limit):
                if not answered[c.id].wait(max(0.0, t0 + c.limit - time.monotonic())):
                    self._send(n, c.id, Result("warn", f"{c.name}: няма отговор", "", f"Чаках {took(c.limit)}. Останалите "
                                               "проверки минаха без нея.", *AGAIN))

        for c in checks:
            threading.Thread(target=one, args=(c,), daemon=True, name="check " + c.id).start()
        threading.Thread(target=watch, daemon=True, name="check watch").start()
        return n

    def _send(self, n, cid, r):
        try:
            self.result.emit(n, cid, r)
        except RuntimeError:             # the app is closing
            pass


# ---------------------------------------------------------------- what the buttons do
LINKS = {"install": "https://code.claude.com/docs/en/setup"}
TERMINALS = (("konsole", ["-e"]), ("gnome-terminal", ["--"]), ("ptyxis", ["--"]), ("kitty", []), ("alacritty", ["-e"]),
             ("foot", []), ("xterm", ["-e"]))


def open_terminal(*argv: str) -> bool:
    """Run a command in a terminal window, for what the person must do there."""
    if plat.MAC:
        import shlex
        line = shlex.join(argv).replace("\\", "\\\\").replace('"', '\\"')
        cmd = ["osascript", "-e", 'tell application "Terminal" to activate', "-e",
               f'tell application "Terminal" to do script "{line}"']
    else:
        cmd = next(([t, *flag, *argv] for t, flag in TERMINALS if shutil.which(t)), None)
    if cmd is None:
        return False
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def go(host, action: str) -> bool:
    """Take the person to where it is fixed (interface thread). False if there is no such place."""
    kind, _, arg = action.partition(":")
    if kind == "settings":
        host.open_settings(arg)
    elif kind == "voice":
        host.open_voice()
    elif kind in LINKS:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        return QDesktopServices.openUrl(QUrl(LINKS[kind]))
    elif kind == "login":
        from .claude_code import claude_path
        return open_terminal(claude_path() or "claude", "auth", "login")
    elif kind == "mac":
        from . import macperm
        macperm.open_settings(arg)
    else:
        return False
    return True


# action -> what to show meanwhile
SLOW = {"load": "зареждам модела", "voice-model": "свалям модела за гласове", "unmute": "пускам го"}


def fix(host, action: str) -> str:
    """Repair something here (slow: in a thread). Returns what to pass to host.changed(), if anything."""
    if action == "load":
        host.listener.load()
    elif action == "voice-model":
        from . import voice
        voice.download_model()
        return "speech"
    elif action == "unmute":
        subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "0"], timeout=5, check=True)
        vol = re.search(r"Volume:\s*([\d.]+)", _out("wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"))
        if vol and float(vol[1]) < .05:
            subprocess.run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SOURCE@", "0.7"], timeout=5, check=True)
    return ""


# ---------------------------------------------------------------- in words
COUNT = {1: "едно", 2: "две", 3: "три", 4: "четири", 5: "пет", 6: "шест", 7: "седем", 8: "осем", 9: "девет", 10: "десет"}


def things(n: int, word: str = "") -> str:
    """едно нещо, две неща, 12 неща"""
    return " ".join(x for x in (COUNT.get(n, str(n)), word, "нещо" if n == 1 else "неща") if x)


def verdict(results: list[Result]) -> tuple[str, str]:
    """The page's title and the sentence under it."""
    bad = sum(r.state == "bad" for r in results)
    warn = sum(r.state == "warn" for r in results)
    if bad:
        title = "Нещо важно не работи" if bad == 1 else f"{things(bad, 'важни').capitalize()} не работят"
        return title, "Бутонът до него го оправя." if bad + warn == 1 else "Започни с първото. Бутонът до всяко го оправя."
    if warn:
        return "Всичко важно работи", f"Още {things(warn)} ще " + ("помогне." if warn == 1 else "помогнат.")
    return "Всичко работи", "Няма какво да оправяш."


_SECRETS = re.compile(r"gsk_\w+|sk-ant-[\w-]+|[\w.+-]+@[\w-]+\.[\w.]+|\b[0-9a-fA-F]{32,}\b|\b[A-Za-z0-9_-]{36,}\b")


def scrub(text: str) -> str:
    """No keys, account ids, email addresses or home folders."""
    text = (text or "").replace(str(Path.home()), "~")
    text = re.sub(r"/(home|Users)/[^/\s:'\"]+", "~", text)
    return " ".join(_SECRETS.sub("…", text).split())


def system_line() -> str:
    from PySide6.QtCore import qVersion
    if plat.MAC:
        osname = f"macOS {platform.mac_ver()[0]} ({platform.machine()})"
    else:
        try:
            osname = platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
        except OSError:
            osname = "Linux"
        osname += "".join(f", {os.environ[k]}" for k in ("XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE") if os.environ.get(k))
    from . import __version__
    return f"Airglide {__version__}, {osname}, Python {platform.python_version()}, Qt {qVersion()}"


def report(results: list[Result], now: float | None = None) -> str:
    """Plain text to send to whoever helps."""
    marks = {"ok": "работи", "wait": "чака", "warn": "може по-добре", "bad": "не работи"}
    lines = [f"Airglide: проверка, {time.strftime('%d.%m.%Y %H:%M', time.localtime(now))}", system_line(), ""]
    for r in sorted(results, key=lambda r: ("bad", "warn", "wait", "ok").index(r.state)):
        lines.append(scrub(f"[{marks[r.state]}] {r.title}: {r.why or r.fact}".rstrip(": ")))
    return "\n".join(lines) + "\n"
