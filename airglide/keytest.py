"""Does a key work? One small call to the service it is for, and the answer in plain words.

groq(), cloudflare() and anthropic() take up to 12 s: call them from a thread. They never raise,
and never put the key into the message. No Qt here.
"""
from __future__ import annotations

import base64
import re
import time
from typing import NamedTuple

from . import speech

TIMEOUT, CONNECT = 12.0, 5.0
SILENCE = bytes(speech.BYTES_PER_SEC // 2)      # half a second of nothing: the cheapest thing to transcribe
ANTHROPIC_URL = "https://api.anthropic.com/v1/models"


class Result(NamedTuple):
    ok: bool
    kind: str            # ok; key (refused), account, limit, access, network, empty, other
    message: str
    seconds: float

    @property
    def valid(self) -> bool:
        """The service knows this key, even if it has no room for more today."""
        return self.kind in ("ok", "limit")


def seconds_words(s: float) -> str:
    """0,4 s"""
    return f"{max(s, .1):.1f}".replace(".", ",").removesuffix(",0") + " s"


def account_id(text: str) -> str:
    """The Account ID in what they pasted: it may be the whole address of the Cloudflare dashboard."""
    text = (text or "").strip()
    m = re.search(r"(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])", text, re.I)
    return m.group(0).lower() if m else text


def groq(key: str, model: str = "whisper-large-v3") -> Result:
    key = (key or "").strip()
    if bad := _unsendable(key):
        return bad
    return _ask("POST", speech.GroqTranscriber.URL, _groq_says, headers={"Authorization": f"Bearer {key}"},
                data={"model": model, "temperature": "0", "response_format": "json"},
                files={"file": ("speech.wav", speech._wav(SILENCE), "audio/wav")})


def cloudflare(account: str, token: str) -> Result:
    account, token = account_id(account), (token or "").strip()
    if not account:
        return Result(False, "empty", "Липсва Account ID", 0.0)
    if not re.fullmatch(r"[\w-]+", account, re.A):
        return Result(False, "account", "Това не е Account ID", 0.0)
    if bad := _unsendable(token, "Токенът не става", "Липсва токен"):
        return bad
    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{speech.CloudflareTranscriber.MODEL}"
    return _ask("POST", url, _cloudflare_says, headers={"Authorization": f"Bearer {token}"},
                json={"audio": base64.b64encode(speech._wav(SILENCE)).decode(), "task": "transcribe"})


def anthropic(key: str) -> Result:
    """Reads the list of models: costs nothing, so it cannot tell whether there is credit left."""
    key = (key or "").strip()
    if bad := _unsendable(key):
        return bad
    return _ask("GET", ANTHROPIC_URL, _anthropic_says, headers={"x-api-key": key, "anthropic-version": "2023-06-01"})


def _unsendable(key: str, no: str = "Ключът не става", none: str = "Липсва ключ") -> Result | None:
    """Empty, or with letters no key has (a sentence, Cyrillic): not worth a call."""
    if not key:
        return Result(False, "empty", none, 0.0)
    if not re.fullmatch(r"[!-~]+", key):
        return Result(False, "key", no, 0.0)
    return None


def _ask(method: str, url: str, says, **what) -> Result:
    import httpx
    t0 = time.monotonic()
    try:
        r = httpx.request(method, url, timeout=httpx.Timeout(TIMEOUT, connect=CONNECT), **what)
    except httpx.TimeoutException:
        return Result(False, "network", "Няма отговор", time.monotonic() - t0)
    except httpx.TransportError:
        return Result(False, "network", "Няма връзка", time.monotonic() - t0)
    except Exception as e:
        return Result(False, "other", f"Проверката не стана ({type(e).__name__})", time.monotonic() - t0)
    took = time.monotonic() - t0
    kind, message = says(r)
    return Result(kind == "ok", kind, f"Работи, {seconds_words(took)}" if kind == "ok" else message, took)


def _text(r) -> str:
    try:
        return (r.text or "").lower()
    except Exception:
        return ""


def _groq_says(r) -> tuple[str, str]:
    if r.status_code == 401:
        return "key", "Ключът не става"
    if r.status_code == 429:
        return "limit", _limit(r)
    return _others(r)


def _cloudflare_says(r) -> tuple[str, str]:
    text = _text(r)
    if r.status_code == 429 or "allocation" in text:
        return "limit", "Лимитът за днес свърши"
    if "could not route" in text or "7003" in text:
        return "account", "Account ID не става"
    if r.status_code == 401 or r.status_code == 403 or r.status_code == 400 and "invalid request headers" in text:
        return "key", "Токенът или Account ID не става"
    if r.status_code == 200:
        try:
            if r.json().get("success", True) is False:
                return "other", "Cloudflare върна грешка"
        except Exception:
            return "other", "Cloudflare върна нещо неочаквано"
    return _others(r)


def _anthropic_says(r) -> tuple[str, str]:
    if r.status_code == 401:
        return "key", "Ключът не става"
    if r.status_code == 429:
        return "limit", _limit(r)
    return _others(r)


def _limit(r) -> str:
    """For the day, or only for this minute."""
    try:
        wait = float(r.headers.get("retry-after") or 0)
    except (TypeError, ValueError):
        wait = 0.0
    return "Лимитът за днес свърши" if wait > 300 or "per day" in _text(r) else "Лимитът свърши за момента"


def _others(r) -> tuple[str, str]:
    code = r.status_code
    if code == 200:
        return "ok", "Работи"
    if code == 403:
        return "access", "Ключът няма достъп"
    if code >= 500:
        return "other", f"Услугата има проблем в момента ({code})"
    return "other", f"Проверката не стана ({code})"
