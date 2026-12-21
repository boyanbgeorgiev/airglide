"""Settings in ~/.config/airglide/settings.json; the API key in the desktop keyring."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "airglide"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "airglide"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
KEY_FILE = CONFIG_DIR / "api_key"  # only used when no keyring works; mode 0600
KEYRING_SERVICE = "airglide"
KEYRING_USER = "anthropic-api-key"


@dataclass
class Settings:
    backend: str = ""                # "subscription" (Claude Code), "api" (API key), "" = pick
    code_model: str = ""             # model for the subscription backend; "" = the plan's default
    model: str = "claude-opus-5-5"   # model for the API-key backend
    effort: str = "low"              # low is quick enough to feel like an assistant
    speak_replies: bool = False
    whisper_model: str = "small"     # tiny, base, small, medium
    voice_language: str = "bg"       # Bulgarian also keeps English words in Latin; "" = detect
    max_steps: int = 30              # model turns per request
    confirm_risky: bool = True       # ask before closing, deleting, sending
    extra: dict = field(default_factory=dict)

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
        return cls(**known)

    def save(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False))
        tmp.replace(SETTINGS_FILE)


def get_api_key() -> str | None:
    env = os.environ.get("ANTHROPIC_API_KEY")
    if env:
        return env
    try:
        import keyring
        value = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
        if value:
            return value
    except Exception:
        pass
    try:
        value = KEY_FILE.read_text().strip()
        return value or None
    except OSError:
        return None


def set_api_key(value: str) -> str:
    """Store the key. Returns where it went ('keyring' or 'file')."""
    value = value.strip()
    try:
        import keyring
        keyring.set_password(KEYRING_SERVICE, KEYRING_USER, value)
        if keyring.get_password(KEYRING_SERVICE, KEYRING_USER) == value:
            if KEY_FILE.exists():
                KEY_FILE.unlink()
            return "keyring"
    except Exception:
        pass
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value)
    return "file"
