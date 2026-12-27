"""Listening (microphone + Whisper) and speaking (espeak-ng on Linux, say on macOS).

Dictation streams: every phrase that ends in a short pause is transcribed in
the background (Groq when there is a key, else Whisper on this computer) and
handed over at once, so the assistant can start on it while the person keeps
talking. Recording ends when they stop it, or after a few seconds of quiet.
"""
from __future__ import annotations

import array
import io
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import wave

RATE = 16000
CHUNK = 1600            # 0.1 s of 16-bit mono
PHRASE_PAUSE = 0.7      # seconds of quiet that end a phrase
QUICK_MAX = 4.0         # a first phrase shorter than this may be cut sooner (quick_first)
MIN_PHRASE = 0.5        # seconds of audio worth sending on its own
MAX_PHRASE = 12.0       # cut long phrases even without a pause
NOTHING_HEARD = 8.0     # stop when nobody has spoken this long after the start
GROQ_RPM = 9            # requests a minute per Groq model (its free tier allows 10)
# Whisper follows the style of its prompt: mixed text keeps English words in Latin letters
# while the language stays Bulgarian (tested: without a fixed language it hears Bulgarian as English).
# Whisper copies the style and spelling of its prompt: conversational Bulgarian with the
# commands they use most, English names in Latin letters, Bulgarian spelling (акаунт, not аккаунт).
MIXED_STYLE = ("Добре, Airglide, скролни надолу, още малко нагоре. Отвори Zen и T3 Code, смени таба "
               "и commit-ни промените в GitHub.")
BYTES_PER_SEC = RATE * 2

HALLUCINATIONS = re.compile(
    r"(?i)\W*(thank you|thanks for watching|субтитри.*|абонирайте се.*|благодаря за гледането.*)?\W*")
# Sentences Whisper invents from video subtitles; removed wherever they appear in a phrase.
INVENTED = re.compile(
    r"(?i)(благодаря( ви)?( много)?,? (за гледането|за вниманието|че гледахте|че ни гледахте)[^.!?]*[.!?]?"
    r"|спасибо за просмотр[^.!?]*[.!?]?|thanks? (you )?for watching[^.!?]*[.!?]?"
    r"|абонирайте се[^.!?]*[.!?]?|подпишитесь на канал[^.!?]*[.!?]?"
    r"|(редактор |автор )?субтитр(и|ов|ы)[^.!?]*[.!?]?|продолжение следует[^.!?]*[.!?]?)\s*")

# Russian instead of Bulgarian: letters Bulgarian does not have, and common Russian-only words.
RUSSIAN_WORDS = re.compile(
    r"(?i)(?<!\w)(что|это|чтобы|в основном|игнорируем|пожалуйста|сейчас|только|нужно|можно|если|"
    r"который|которые|очень|хорошо|тоже|здесь|есть|спасибо|аккаунт\w*|конечно|"
    r"потом|теперь|просто так|ладно|сделай|открой|посмотри|вообще)(?!\w)")
# Said before a phrase when the first try came out Russian: plainly Bulgarian, with Bulgarian-only
# words and articles, so Whisper stays in Bulgarian.
BULGARIAN_ANCHOR = ("Това е разговор на български. Добре, искам да ми отвориш акаунта и да скролнеш надолу. "
                    "Ще го направя сега, няма проблем.")


# Words a thought does not end on: after them, a pause is someone thinking, not someone done.
OPEN_ENDS = {
    "и", "или", "а", "но", "после", "след", "защото", "че", "ако", "когато", "като", "да", "на", "в",
    "във", "за", "с", "със", "от", "до", "по", "към", "при", "също", "още", "например", "тоест",
    "значи", "освен", "преди", "докато", "щом", "който", "която", "което", "които", "ще", "искам",
    "and", "or", "but", "then", "to", "because", "so", "with", "for", "of", "in", "on", "if", "when",
    "that", "also", "like", "the", "a", "an", "want"}
LONG_PAUSE = 5.0        # the most quiet allowed in the middle of an unfinished thought


def sounds_unfinished(text: str) -> bool:
    """The words so far stop mid-thought: a trailing comma or dash, or a word like "и", "после"."""
    t = (text or "").strip()
    if not t:
        return False
    if t[-1] in ",;:-–—…" or t.endswith("..."):
        return True
    words = re.findall(r"\w+", t.lower())
    return bool(words) and words[-1] in OPEN_ENDS


def russian_score(text: str) -> int:
    """How Russian a Bulgarian transcript looks (0 = not at all)."""
    return len(re.findall(r"[ыэёЫЭЁ]", text or "")) * 2 + len(RUSSIAN_WORDS.findall(text or ""))


def _ask(fn, *a) -> bool:
    try:
        return bool(fn(*a))
    except Exception:
        return False


def _wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def _clean(text: str) -> str:
    text = INVENTED.sub("", (text or "")).strip()
    return "" if HALLUCINATIONS.fullmatch(text) else text


def engine_label(engine: str) -> str:
    """'groq/whisper-large-v3' -> 'Groq · large-v3'; 'local:small' -> 'локален · small'."""
    if engine.startswith("local:"):
        return "локален · " + engine.split(":", 1)[1]
    service, _, model = engine.partition("/")
    names = {"groq": "Groq", "cloudflare": "Cloudflare"}
    return f"{names.get(service, service or 'облак')} · {model.removeprefix('whisper-')}" if model else (
        names.get(service, service) or "облак")


class CloudflareTranscriber:
    """Whisper large-v3-turbo on Cloudflare Workers AI: the same model as Groq's turbo, with a
    free allowance of 10,000 neurons a day (a few hours of audio). The fallback when Groq's
    daily requests run out."""
    MODEL = "@cf/openai/whisper-large-v3-turbo"

    def __init__(self, account: str, token: str, language: str = ""):
        import httpx
        self.url = f"https://api.cloudflare.com/client/v4/accounts/{account.strip()}/ai/run/{self.MODEL}"
        self.language = language
        self.last_model = "cloudflare/whisper-large-v3-turbo"
        self._blocked_until = 0.0
        self._http = httpx.Client(timeout=httpx.Timeout(20.0, connect=5.0),
                                  headers={"Authorization": f"Bearer {token.strip()}"})

    def wait_time(self) -> float:
        return max(0.0, self._blocked_until - time.time())

    def next_model(self) -> str:
        return self.last_model

    def warm(self) -> None:
        """Open the connection ahead of time (any answer will do)."""
        try:
            self._http.get("https://api.cloudflare.com/client/v4/user/tokens/verify", timeout=5.0)
        except Exception:
            pass

    def __call__(self, pcm: bytes, prompt: str = "") -> str:
        import base64
        if self.wait_time() > 0:
            raise RuntimeError("Cloudflare лимитът е изчерпан за днес")
        body = {"audio": base64.b64encode(_wav(pcm)).decode(), "task": "transcribe",
                "condition_on_previous_text": False}
        if self.language:
            body["language"] = self.language
        if prompt:
            body["initial_prompt"] = prompt
        r = self._http.post(self.url, json=body)
        if r.status_code in (401, 403):
            raise RuntimeError("Cloudflare токенът или Account ID не е валиден")
        if r.status_code == 429 or "allocation" in r.text.lower():
            # The free neurons are counted per UTC day.
            now = time.time()
            self._blocked_until = now - now % 86400 + 86400
            raise RuntimeError("Cloudflare лимитът е изчерпан за днес")
        r.raise_for_status()
        data = r.json()
        if not data.get("success", True):
            raise RuntimeError(f"Cloudflare: {data.get('errors')}")
        return ((data.get("result") or {}).get("text") or "").strip()


class CloudChain:
    """Several speech services in order of preference: the first that is free now does the
    phrase; if it fails (limit, network), the next one tries."""

    def __init__(self, providers: list):
        self.providers = providers
        self.last_model = ""

    @staticmethod
    def _wait(p) -> float:
        return p.wait_time() if hasattr(p, "wait_time") else 0.0

    def wait_time(self) -> float:
        return min(self._wait(p) for p in self.providers)

    def warm(self) -> None:
        for p in self.providers:
            if hasattr(p, "warm"):
                p.warm()

    def next_model(self) -> str:
        """The service the next phrase will most likely go to."""
        p = sorted(self.providers, key=lambda p: self._wait(p) > 0)[0]
        return p.next_model() if hasattr(p, "next_model") else getattr(p, "last_model", "")

    def __call__(self, pcm: bytes, prompt: str = "") -> str:
        errors = []
        for p in sorted(self.providers, key=lambda p: self._wait(p) > 0):   # stable: keeps preference
            try:
                text = p(pcm, prompt)
            except Exception as e:
                errors.append(str(e) or type(e).__name__)
                continue
            self.last_model = getattr(p, "last_model", "")
            return text
        raise RuntimeError("; ".join(errors) or "няма услуга за разпознаване")


class GroqTranscriber:
    """Whisper large-v3 on Groq: about a third of a second for a phrase, far better Bulgarian.

    Groq allows a few requests a minute per model, so it uses large-v3 while that has room
    and turbo (separate allowance, nearly as good) when it hasn't.
    """
    URL = "https://api.groq.com/openai/v1/audio/transcriptions"

    def __init__(self, api_key: str, model: str = "whisper-large-v3", language: str = ""):
        import httpx
        self.models = [model] + [m for m in ("whisper-large-v3", "whisper-large-v3-turbo") if m != model]
        self.language = language
        self._calls: dict[str, list[float]] = {m: [] for m in self.models}
        self._blocked: dict[str, float] = {}    # model -> until when Groq said no
        self.last_model = ""
        self.left: dict[str, int] = {}          # model -> requests left today (Groq's header)
        self._lock = threading.Lock()
        self._http = httpx.Client(timeout=httpx.Timeout(20.0, connect=5.0),
                                  headers={"Authorization": f"Bearer {api_key}"})

    def warm(self) -> None:
        """Open the connection ahead of time so the first phrase doesn't pay for it."""
        try:
            self._http.get("https://api.groq.com/openai/v1/models", timeout=5.0)
        except Exception:
            pass

    def next_model(self) -> str:
        now = time.time()
        with self._lock:
            return "groq/" + min(self.models, key=lambda m: (self._free_at(m, now) > now, self.models.index(m)))

    def _free_at(self, model: str, now: float) -> float:
        calls = [t for t in self._calls[model] if now - t < 60]
        self._calls[model] = calls
        at = calls[0] + 60 if len(calls) >= GROQ_RPM else now
        return max(at, self._blocked.get(model, 0))

    def wait_time(self) -> float:
        """Seconds until a request can go out without hitting the rate limit."""
        now = time.time()
        with self._lock:
            return max(0.0, min(self._free_at(m, now) for m in self.models) - now)

    def __call__(self, pcm: bytes, prompt: str = "") -> str:
        data = {"temperature": "0", "response_format": "json"}
        if self.language:
            data["language"] = self.language
        if prompt:
            data["prompt"] = prompt
        wav = _wav(pcm)
        last_error = None
        for _ in range(len(self.models)):
            now = time.time()
            with self._lock:
                model = min(self.models, key=lambda m: (self._free_at(m, now) > now, self.models.index(m)))
                self._calls[model].append(now)
            r = self._http.post(self.URL, data={**data, "model": model},
                                files={"file": ("speech.wav", wav, "audio/wav")})
            if r.status_code == 401:
                raise RuntimeError("Groq ключът не е валиден")
            if r.status_code == 429:
                try:
                    wait = float(r.headers.get("retry-after") or 10)
                except ValueError:
                    wait = 10.0
                with self._lock:
                    self._blocked[model] = time.time() + wait
                last_error = RuntimeError("Groq лимитът е изчерпан за момента")
                continue
            r.raise_for_status()
            self.last_model = "groq/" + model
            try:
                self.left[model] = int(r.headers.get("x-ratelimit-remaining-requests", ""))
            except ValueError:
                pass
            return (r.json().get("text") or "").strip()
        raise last_error or RuntimeError("Groq не отговори")


def mic_command() -> list[str]:
    """A process that writes the microphone to stdout: 16 kHz mono s16."""
    if sys.platform == "darwin":
        return [sys.executable, "-m", "airglide.mac.rec"]
    if shutil.which("pw-record"):
        return ["pw-record", "--rate", str(RATE), "--channels", "1", "--format", "s16", "-"]
    return ["arecord", "-q", "-f", "S16_LE", "-r", str(RATE), "-c", "1", "-t", "raw", "-"]


class Listener:
    def __init__(self, model_size: str = "small", language: str = "", cloud=None):
        self.model_size = model_size
        self.language = language or None
        self.cloud = cloud          # callable(pcm, prompt) -> text, or None for this computer only
        self.cloud_error = ""       # why the last cloud attempt failed, if it did
        self.vocabulary = ""        # names worth spelling right (their words, apps, projects), for the prompt
        self.corrections: dict[str, str] = {}   # Whisper's usual mistakes for their voice -> fixes
        self.voice_check = None     # voice.VoiceCheck: skip phrases that aren't their voice
        self.save_to = None         # path for the last dictation's audio (spoken parts only)
        self.engine = ""            # what recognised the last phrase: "groq/<model>", "cloudflare/<model>" or "local:<size>"
        self.last_voice = 0.0       # when speech was last heard (time.time())
        self.mid_phrase = False     # speech recorded but not yet cut into a phrase
        self._put = self._done = 0  # phrases cut / phrases recognised (or skipped)
        self.closing: tuple | None = None   # (when the mic closes if it stays quiet, how long it waits,
        #   why: "quiet", "unfinished" (mid-thought: waits longer), "follow" (nobody has spoken yet))
        self._model = None
        self._model_lock = threading.Lock()
        self._stop = threading.Event()
        self._discard = False

    # Loading takes a few seconds (and downloads the model the first time).
    def load(self) -> None:
        with self._model_lock:
            if self._model is None:
                from faster_whisper import WhisperModel
                self._model = WhisperModel(self.model_size, device="cpu", compute_type="int8",
                                           cpu_threads=max(2, (os.cpu_count() or 4) - 1))

    def stop(self, discard: bool = False) -> None:
        """End the dictation. discard=True throws away what wasn't handed over yet."""
        self._discard = discard
        self._stop.set()

    def _local(self, pcm: bytes, prompt: str) -> str:
        import numpy as np
        self.load()
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _ = self._model.transcribe(
            samples, language=self.language, beam_size=1, vad_filter=True,
            condition_on_previous_text=False,
            initial_prompt=(prompt[-200:] if prompt else
                            "Airglide, отвори, затвори, нов таб, open, close, new tab, Zen, Viber."),
            hotwords=(self.vocabulary[:200] or None),
        )
        return " ".join(s.text.strip() for s in segments).strip()

    def _prompt(self, before: str) -> str:
        """Style + vocabulary + the end of what was already said (Whisper reads ~200 tokens)."""
        parts = []
        if self.language in (None, "bg"):
            parts.append(MIXED_STYLE)
        if self.vocabulary:
            parts.append(self.vocabulary[:200])
        if before and not russian_score(before[-160:]):   # Russian earlier would pull this one to Russian too
            parts.append(before[-160:])
        return " ".join(parts)

    def transcribe(self, pcm: bytes, prompt: str = "") -> str:
        text = None
        self.engine = ""
        if self.cloud:
            try:
                text = self.cloud(pcm, self._prompt(prompt))
                if self.language == "bg" and russian_score(text):
                    # Came out Russian: once more, with a plainly Bulgarian lead-in; keep the better one.
                    again = self.cloud(pcm, BULGARIAN_ANCHOR + " " + self.vocabulary[:120])
                    if russian_score(again) < russian_score(text):
                        text = again
                self.engine = getattr(self.cloud, "last_model", "") or "cloud"
            except Exception as e:
                self.cloud_error = str(e) or type(e).__name__
        if text is None:
            text = self._local(pcm, prompt)
            self.engine = "local:" + str(self.model_size)
        text = _clean(text)
        if text and self.corrections:
            from .voice import apply
            text = apply(text, self.corrections)
        return text

    def engine_now(self) -> str:
        """What recognised the last phrase, or else what the next one will most likely use."""
        if self.engine:
            return self.engine
        if self.cloud is not None:
            try:
                return self.cloud.next_model() if hasattr(self.cloud, "next_model") else "cloud"
            except Exception:
                pass
        return "local:" + str(self.model_size)

    @property
    def recognising(self) -> bool:
        """Speech that has not yet come out as text (being spoken, cut or transcribed)."""
        return self.mid_phrase or self._put > self._done

    def listen(self, on_level=None, on_phrase=None, silence_stop: float = 0.0,
               max_seconds: float = 3600.0, on_rejected=None, give_up: float = 0.0,
               quick_first: float = 0.0, unfinished=None, long_pause: float = LONG_PAUSE) -> str:
        """Record until stop() or silence_stop seconds of quiet after speech (0 = only stop()).

        The quiet that ends it is longer while the last phrase is still being recognised, and
        when the words so far sound unfinished (sounds_unfinished, or unfinished(text) says so):
        then up to long_pause, so a pause to think does not end the dictation.

        give_up > 0: also stop if nobody has started talking after that many seconds.
        quick_first > 0: a short first phrase (a command) is cut after this much quiet instead of
        PHRASE_PAUSE, so it is recognised, and acted on, sooner.

        on_phrase(text) gets each new piece of text as soon as it is recognised.
        Returns the whole text ('' if discarded or nothing was said).
        """
        self._stop.clear()
        self._discard = False
        self.cloud_error = ""
        self.last_voice, self.mid_phrase, self._put, self._done = time.time(), False, 0, 0
        self.engine = ""   # a new dictation: show what it will use until a phrase says otherwise
        cmd = mic_command()
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        texts: list[str] = []
        spoken: list[bytes] = []
        jobs: queue.Queue = queue.Queue()

        def keep(pcm: bytes) -> bool:
            """Only their voice, when there is a voice profile."""
            if not self.voice_check:
                return True
            try:
                ok, score = self.voice_check.check(pcm, lenient=not give_up)
            except Exception:
                return True
            if not ok and on_rejected:
                on_rejected(score)
            return ok

        def worker():
            done = False
            while not done:
                pcm = jobs.get()
                if pcm is None:
                    return
                got = 1
                spoken.append(pcm)
                batch = [pcm] if keep(pcm) else []
                if not batch:
                    self._done += got
                    continue
                if self.cloud:
                    # Keep under Groq's request rate: phrases that come meanwhile go together.
                    while not self._discard and (wait := self.cloud.wait_time()) > 0:
                        try:
                            nxt = jobs.get(timeout=min(wait, 1.0))
                        except queue.Empty:
                            continue
                        if nxt is None:
                            done = True
                            break
                        got += 1
                        spoken.append(nxt)
                        if keep(nxt):
                            batch.append(nxt)
                if self._discard:
                    return
                while not done:   # and whatever is already waiting
                    try:
                        nxt = jobs.get_nowait()
                    except queue.Empty:
                        break
                    if nxt is None:
                        done = True
                    else:
                        got += 1
                        spoken.append(nxt)
                        if keep(nxt):
                            batch.append(nxt)
                try:
                    t = self.transcribe(bytes(int(0.2 * BYTES_PER_SEC)).join(batch), " ".join(texts))
                except Exception:
                    t = ""
                if t and not self._discard:
                    texts.append(t)
                    if on_phrase:
                        on_phrase(t)
                self._done += got

        th = threading.Thread(target=worker, daemon=True)
        th.start()

        phrase = bytearray()
        started = time.time()
        noise = None
        heard_any = False
        heard_in_phrase = False
        quiet_since = None
        last_loud = started
        # Read in a thread so stop() takes effect at once, even between audio chunks.
        chunks: queue.Queue = queue.Queue()
        threading.Thread(target=lambda: [chunks.put(d) for d in iter(lambda: proc.stdout.read(CHUNK * 2), b"")]
                         + [chunks.put(None)], daemon=True).start()
        try:
            while not self._stop.is_set() and time.time() - started < max_seconds:
                try:
                    data = chunks.get(timeout=0.2)
                except queue.Empty:
                    continue
                if data is None:
                    break
                phrase += data
                samples = array.array("h", data)
                rms = math.sqrt(sum(s * s for s in samples) / max(len(samples), 1))
                # Follow the background level: drop quickly to quiet, rise only slowly with speech.
                if noise is None:
                    noise = min(rms, 600.0)
                elif rms < noise:
                    noise = noise * 0.7 + rms * 0.3
                else:
                    noise += (rms - noise) * 0.005
                if on_level:
                    on_level(min(1.0, rms / 6000))
                loud = rms > max(noise * 2.5, 500)
                now = time.time()
                if loud:
                    heard_any = heard_in_phrase = True
                    quiet_since = None
                    last_loud = self.last_voice = now
                elif quiet_since is None:
                    quiet_since = now
                length = len(phrase) / BYTES_PER_SEC
                need = PHRASE_PAUSE
                if quick_first and self._put == 0 and length < QUICK_MAX:
                    need = quick_first
                paused = quiet_since is not None and now - quiet_since >= need
                if heard_in_phrase and length >= MIN_PHRASE and (paused or length >= MAX_PHRASE):
                    self._put += 1
                    jobs.put(bytes(phrase))
                    phrase = bytearray()
                    heard_in_phrase = False
                elif not heard_in_phrase and length > 3.0:
                    phrase = phrase[-int(0.5 * BYTES_PER_SEC):]  # keep a little lead-in only
                self.mid_phrase = heard_in_phrase
                quiet, closing = now - last_loud, None
                if silence_stop and heard_any and quiet >= min(0.4, silence_stop):
                    so_far = " ".join(texts)
                    unsaid = sounds_unfinished(so_far) or bool(unfinished and _ask(unfinished, so_far))
                    total = max(long_pause, silence_stop) if unsaid else silence_stop
                    closing = (last_loud + total, total, "unfinished" if unsaid else "quiet")
                    if quiet >= silence_stop:
                        thinking = self._put > self._done or heard_in_phrase or unsaid
                        if not thinking or quiet >= max(long_pause, silence_stop):
                            break   # they are done
                elif give_up and not heard_any:
                    closing = (started + give_up, give_up, "follow")
                self.closing = closing
                if give_up and not heard_any and now - started >= give_up:
                    break   # a follow-up nobody used
                if silence_stop and not heard_any and now - started >= max(NOTHING_HEARD, silence_stop):
                    break   # nobody is talking
        finally:
            self.closing = None
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
        if self._discard:
            self.mid_phrase = False
            jobs.put(None)
            return ""
        if heard_in_phrase:
            self._put += 1
            jobs.put(bytes(phrase))
        self.mid_phrase = False
        jobs.put(None)
        th.join()
        if self.save_to and spoken:
            try:
                with open(self.save_to, "wb") as f:   # for checking recognition on their real voice
                    f.write(_wav(bytes(int(0.3 * BYTES_PER_SEC)).join(spoken)))
            except OSError:
                pass
        return " ".join(texts).strip()


def record_phrase(on_level=None, quiet: float = 1.3, max_seconds: float = 20.0,
                  stop: threading.Event | None = None) -> bytes:
    """Record one spoken phrase: from the first sound until `quiet` seconds of silence."""
    cmd = mic_command()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    audio = bytearray()
    noise, heard, last_loud, started = None, False, time.time(), time.time()

    def watch():
        """A microphone that sends nothing would keep the read below waiting for ever."""
        while proc.poll() is None and time.time() - started < max_seconds and not (stop and stop.is_set()):
            time.sleep(.1)
        if proc.poll() is None:
            proc.terminate()
    threading.Thread(target=watch, daemon=True).start()
    try:
        while time.time() - started < max_seconds and not (stop and stop.is_set()):
            data = proc.stdout.read(CHUNK * 2)
            if not data:
                break
            samples = array.array("h", data)
            rms = math.sqrt(sum(x * x for x in samples) / max(len(samples), 1))
            if noise is None:
                noise = min(rms, 600.0)
            elif rms < noise:
                noise = noise * 0.7 + rms * 0.3
            else:
                noise += (rms - noise) * 0.005
            if on_level:
                on_level(min(1.0, rms / 6000))
            now = time.time()
            if rms > max(noise * 2.5, 500):
                heard, last_loud = True, now
            audio += data
            if not heard:
                audio = audio[-int(0.4 * BYTES_PER_SEC):]   # a little lead-in only
            elif now - last_loud >= quiet:
                break
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
    return bytes(audio) if heard else b""


class Speaker:
    def __init__(self):
        self._proc: subprocess.Popen | None = None

    def say(self, text: str) -> None:
        self.stop()
        bg = bool(re.search(r"[а-яА-Я]", text or ""))
        clean = re.sub(r"[*_`#>]", "", text or "")
        if not clean:
            return
        if sys.platform == "darwin":
            cmd = ["say", "-r", "190"] + (["-v", "Daria"] if bg else []) + [clean]   # Daria: macOS Bulgarian voice
        elif shutil.which("espeak-ng"):
            cmd = ["espeak-ng", "-v", "bg" if bg else "en-us", "-s", "165", clean]
        else:
            return
        self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    @property
    def speaking(self) -> bool:
        return bool(self._proc and self._proc.poll() is None)

    def stop(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
        self._proc = None
