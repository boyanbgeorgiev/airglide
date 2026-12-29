"""Settings in ~/.config/airglide/settings.json; the API key in the desktop keyring."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import ClassVar

from .kwallet import Closed, KWallet

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "airglide"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "airglide"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
KEY_FILE = CONFIG_DIR / "api_key"  # only used when no keyring works; mode 0600
KEYRING_SERVICE = "airglide"
KEYRING_USER = "anthropic-api-key"
GROQ_USER = "groq-api-key"
CLOUDFLARE_USER = "cloudflare-ai-token"
SETTINGS_VERSION = 3


def keep_private() -> None:
    """The history and the recordings are for this person's account only."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.chmod(0o700)


@dataclass
class Settings:
    backend: str = ""                # "subscription" (Claude Code), "api" (API key), "" = pick
    code_model: str = ""             # model for the subscription backend; "" = the plan's default
    model: str = "claude-opus-5-5"   # model for the API-key backend
    effort: str = "low"              # quick requests: low is quick enough to feel like an assistant
    deep_effort: str = "high"        # tasks with a goal (several steps, "keep going", T3 Code work)
    think_mode: str = "auto"         # "auto": quick or deep by the request; "quick" / "deep": always that
    speak_replies: bool = False
    whisper_model: str = "small"     # local model: tiny, base, small, medium (live preview / offline)
    speech_service: str = "groq"     # "groq" = accurate final text from Groq; "local" = only on this computer
    groq_model: str = "whisper-large-v3"
    cloudflare_account: str = ""     # Account ID for Workers AI (the speech fallback after Groq)
    voice_language: str = "bg"       # Bulgarian also keeps English words in Latin; "" = detect
    voice_stream: bool = False       # True: act on each phrase while they talk; False: after the mic stops
    my_words: str = "T3 Code"   # names to spell right (into Whisper's prompt)
    only_my_voice: bool = True       # with a voice profile: skip phrases in other voices
    send_pause: float = 4.0          # while dictating, messages are sent only after this much quiet (or the mic is off)
    follow_up: bool = True           # after a spoken request is done, listen again for a few seconds
    silence_stop: float = 2.5        # end recording after this much quiet; 0 = only by hand (toggle key)
    reply_hide: float = 0.0          # hide an answer after this many seconds; 0 = it stays until closed
    max_steps: int = 80              # model turns per request (API backend)
    confirm_risky: bool = False      # ask before closing, deleting, sending (off: approve everything)
    extra: dict = field(default_factory=dict)

    # How the interface looks and behaves; kept in `extra`, so older versions leave it alone.
    UI: ClassVar[dict] = {
        "theme": "system",         # system, dark, light
        "text_scale": 1.0,         # 1.0, 1.15, 1.3
        "less_motion": False,
        "details_open": True,      # the steps are shown under the line while it works
        "auto_shrink": True,       # a long task becomes a small pill after 30 s without the mouse
        "suggestions": True,       # ideas and recent requests under the empty field
        "welcomed": False,         # the first-run window was closed or finished
        "t3_readable": True,       # start T3 Code so that its buttons and text can be read (t3app.py)
    }

    def ui(self, name: str):
        return self.extra.get(name, self.UI[name])

    def set_ui(self, name: str, value) -> None:
        if self.ui(name) != value:
            self.extra[name] = value
            self.save()

    def effective_backend(self) -> str:
        if self.backend in ("subscription", "api"):
            return self.backend
        from .claude_code import logged_in
        return "subscription" if logged_in() else "api"

    @classmethod
    def load(cls) -> "Settings":
        try:
            data = json.loads(SETTINGS_FILE.read_text())
        except (OSError, ValueError):
            return cls()
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        s = cls(**known)
        if int(s.extra.get("v", 0)) < SETTINGS_VERSION:
            s._migrate(int(s.extra.get("v", 0)))
        return s

    def _migrate(self, old: int) -> None:
        """Bring settings saved by an older version up to date (once)."""
        if old < 3 and self.silence_stop and self.silence_stop < 2.0:
            self.silence_stop = 2.5   # 1 s cut them off mid-thought: room to think between sentences
        self.extra["v"] = SETTINGS_VERSION
        try:
            self.save()
        except OSError:
            pass

    def save(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False))
        tmp.replace(SETTINGS_FILE)


unread: set[str] = set()        # the keys that could not be looked for: KWallet stayed closed
wallet = KWallet()


def on_kde() -> bool:
    return (sys.platform.startswith("linux") and "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")
            and "PYTHON_KEYRING_BACKEND" not in os.environ)


def _keyrings():
    """Where the keys may be, KWallet first."""
    kde = on_kde() and wallet.open()
    if kde:
        yield wallet
    import keyring
    found = keyring.get_keyring()
    for ring in getattr(found, "backends", None) or [found]:
        if not (kde and type(ring).__module__ == "keyring.backends.kwallet"):
            yield ring


def _get_secret(user: str, env: str, path: Path) -> str | None:
    value = os.environ.get(env) or _in_file(path)
    if not value:
        try:
            value = next(filter(None, (_quiet(r.get_password, KEYRING_SERVICE, user) for r in _keyrings())), None)
        except Closed:
            unread.add(user)
            return None
        except Exception:           # no keyring
            pass
    unread.discard(user)
    return value or None


def _in_file(path: Path) -> str:
    """The file is there only when no keyring took the key, so it is newer than what a keyring has."""
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _quiet(fn, *a):
    try:
        return fn(*a)
    except Exception:
        return None


def _set_secret(user: str, path: Path, value: str) -> str:
    """Store a secret. Returns where it went ('keyring' or 'file')."""
    value = value.strip()
    try:
        for ring in _keyrings():
            _quiet(ring.set_password, KEYRING_SERVICE, user, value)
            if _quiet(ring.get_password, KEYRING_SERVICE, user) == value:
                path.unlink(missing_ok=True)
                unread.discard(user)
                return "keyring"
    except Exception:
        pass
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value)
    unread.discard(user)
    return "file"


def forget_secret(user: str, path: Path) -> bool:
    """Take a secret out of every place it may be in. False: KWallet stayed closed, it may still be there."""
    _quiet(path.unlink)
    try:
        for ring in _keyrings():
            _quiet(ring.delete_password, KEYRING_SERVICE, user)
    except Closed:
        return False
    except Exception:               # no keyring
        pass
    return True


def get_api_key() -> str | None:
    return _get_secret(KEYRING_USER, "ANTHROPIC_API_KEY", KEY_FILE)


def set_api_key(value: str) -> str:
    return _set_secret(KEYRING_USER, KEY_FILE, value)


def get_groq_key() -> str | None:
    return _get_secret(GROQ_USER, "GROQ_API_KEY", CONFIG_DIR / "groq_key")


def set_groq_key(value: str) -> str:
    return _set_secret(GROQ_USER, CONFIG_DIR / "groq_key", value)


def get_cloudflare_token() -> str | None:
    return _get_secret(CLOUDFLARE_USER, "CLOUDFLARE_AI_TOKEN", CONFIG_DIR / "cloudflare_token")


def set_cloudflare_token(value: str) -> str:
    return _set_secret(CLOUDFLARE_USER, CONFIG_DIR / "cloudflare_token", value)
