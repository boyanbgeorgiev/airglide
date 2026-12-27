"""Listening (microphone + Whisper) and speaking (espeak-ng on Linux, say on macOS).

Dictation streams: every phrase that ends in a short pause is transcribed in
the background (Groq when there is a key, else Whisper on this computer) and
handed over at once, so the assistant can start on it while the person keeps
talking. Recording ends when they stop it, or after a few seconds of quiet.
"""
from __future__ import annotations

import array
import difflib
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
    r"(?i)\W*(thank you|thanks for watching|субтитри.*|абонирайте се.*|благодаря за гледането.*|"
    r"благодаря ви( много)?)?\W*")
THANKS = re.compile(r"(?i)\W*благодаря ви( много)?\W*")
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


def _words(text: str) -> str:
    return " ".join(re.findall(r"\w+", (text or "").lower()))


def is_echo(text: str, said: str) -> bool:
    """Whisper gave back its own prompt or the phrase before (it does that on noise), not new words."""
    t = _words(text)
    return len(t.split()) >= 3 and (t in _words(MIXED_STYLE) or t in _words(BULGARIAN_ANCHOR)
                                    or _words(said).endswith(t))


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

    def warm(self) -> bool:
        """Open the connection ahead of time (any answer will do). Did it answer?"""
        try:
            return self._http.get("https://api.cloudflare.com/client/v4/user/tokens/verify", timeout=5.0).status_code < 500
        except Exception:
            return False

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

    def warm(self) -> bool:
        return any([p.warm() for p in self.providers if hasattr(p, "warm")])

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

    def warm(self) -> bool:
        """Open the connection ahead of time so the first phrase doesn't pay for it. Will it work?"""
        try:
            return self._http.get("https://api.groq.com/openai/v1/models", timeout=5.0).status_code == 200
        except Exception:
            return False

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


def background(level: float | None, rms: float, judged: bool = True) -> float:
    """The level of the background after one more 0.1 s of sound: it falls at once when it gets quiet
    (after a loud noise, quiet speech would count as background for seconds), and rises slowly, or
    long speech would become the background.

    judged: whose voice it is gets told apart (voice.WhoTalks). Otherwise the short dips of an uneven
    noise must not pull it down, or the noise after each of them would keep the microphone on."""
    if level is None:
        return min(rms, 600.0)
    if rms < level:
        return level * .25 + rms * .75 if judged or rms < level / 8 else level * .7 + rms * .3
    return level + (rms - level) * .005


class Dictation:
    """One turn of the microphone. What is left of a cancelled one is still being recognised when the
    next has begun: it has its own state, so its words and its counting stay out of the next."""

    def __init__(self):
        self.discard = False
        self.put = self.done = 0        # phrases cut / phrases recognised (or skipped)
        self._lock = threading.Lock()

    def finished(self, phrases: int) -> None:
        with self._lock:
            self.done += phrases

    @property
    def waiting(self) -> bool:
        return self.put > self.done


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
        self._now = Dictation()
        self.closing: tuple | None = None   # (when the mic closes if it stays quiet, how long it waits,
        #   why: "quiet", "unfinished" (mid-thought: waits longer), "follow" (nobody has spoken yet))
        self._model = None
        self._model_lock = threading.Lock()     # held while it is being downloaded or loaded
        self.load_error = ""        # why the local model did not load, if it did not
        self._model_used = 0.0      # when the local model was last needed (time.time())
        self._stop = threading.Event()

    # Loading takes a few seconds (and downloads the model the first time).
    def load(self) -> None:
        with self._model_lock:
            self._model_used = time.time()
            if self._model is not None:
                return
            from faster_whisper import WhisperModel
            how = dict(device="cpu", compute_type="int8", cpu_threads=max(2, (os.cpu_count() or 4) - 1))
            self.load_error = ""
            try:
                try:    # from the disk, without a word to the internet: it may be just what does not work now
                    self._model = WhisperModel(self.model_size, local_files_only=True, **how)
                except Exception:       # not there, or not whole
                    self._model = WhisperModel(self.model_size, **how)
            except Exception as e:
                self.load_error = str(e) or type(e).__name__
                raise

    def fetch(self) -> None:
        """Download the local model without loading it: ready for when the cloud does not answer."""
        from faster_whisper import download_model
        with self._model_lock:
            download_model(self.model_size)

    def unload(self, idle: float = 0.0) -> bool:
        """Give the local model's memory back (about half a gigabyte) when it has not been needed for
        `idle` seconds. It loads again by itself."""
        if self._model is None or time.time() - self._model_used < idle or not self._model_lock.acquire(blocking=False):
            return False
        try:
            self._model = None
        finally:
            self._model_lock.release()
        import gc
        gc.collect()
        if sys.platform.startswith("linux"):
            try:                    # the C library keeps most of it for itself unless it is asked
                import ctypes
                ctypes.CDLL(None).malloc_trim(0)
            except (OSError, AttributeError):
                pass
        return True

    def stop(self, discard: bool = False) -> None:
        """End the dictation. discard=True throws away what wasn't handed over yet."""
        self._now.discard = discard
        self._stop.set()

    def _local(self, pcm: bytes, prompt: str) -> str:
        import numpy as np
        self.load()
        model = self._model
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _ = model.transcribe(
            samples, language=self.language, beam_size=1, vad_filter=True,
            condition_on_previous_text=False,
            initial_prompt=(prompt[-200:] if prompt else
                            "Airglide, отвори, затвори, нов таб, open, close, new tab, Zen, Viber."),
            hotwords=(self.vocabulary[:200] or None),
        )
        text = " ".join(s.text.strip() for s in segments).strip()
        self._model_used = time.time()
        return text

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
        """prompt: what was said before this phrase in the same dictation."""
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
                elif is_echo(text, prompt):
                    # Its own prompt or the last phrase again: once more without them. What was really
                    # said comes out much the same both times (the first spells the names better).
                    again = self.cloud(pcm, self.vocabulary[:200])
                    if (difflib.SequenceMatcher(None, _words(text), _words(again)).ratio() < .5
                            and russian_score(again) <= russian_score(text)):     # Russian: it was speech
                        text = "" if _words(again) in _words(self.vocabulary) else again
                self.engine = getattr(self.cloud, "last_model", "") or "cloud"
            except Exception as e:
                self.cloud_error = str(e) or type(e).__name__
        if text is None:
            text = self._local(pcm, prompt)
            self.engine = "local:" + str(self.model_size)
        thanks = THANKS.fullmatch(text or "") and prompt and self.voice_check
        text = _clean(text) or (text.strip() if thanks else "")     # invented, unless their own voice said it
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
        return self.mid_phrase or self._now.waiting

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
        this = self._now = Dictation()
        self.cloud_error = ""
        self.last_voice, self.mid_phrase = time.time(), False
        self.engine = ""   # a new dictation: show what it will use until a phrase says otherwise
        cmd = mic_command()
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        texts: list[str] = []
        spoken: list[bytes] = []
        jobs: queue.Queue = queue.Queue()

        def rejected(score: float):
            this.finished(1)
            if on_rejected and not this.discard:
                on_rejected(score)

        who = None              # tells their voice from others', when there is a voice profile
        if self.voice_check:
            from .voice import WhoTalks
            who = WhoTalks(self.voice_check, lenient=not give_up, accepted=jobs.put, rejected=rejected)

        def worker():
            done = False
            while not done:
                pcm = jobs.get()
                if pcm is None:
                    return
                batch = [pcm]
                if self.cloud:
                    # Keep under Groq's request rate: phrases that come meanwhile go together.
                    while not this.discard and (wait := self.cloud.wait_time()) > 0:
                        try:
                            nxt = jobs.get(timeout=min(wait, 1.0))
                        except queue.Empty:
                            continue
                        if nxt is None:
                            done = True
                            break
                        batch.append(nxt)
                if this.discard:
                    return
                while not done:   # and whatever is already waiting
                    try:
                        nxt = jobs.get_nowait()
                    except queue.Empty:
                        break
                    if nxt is None:
                        done = True
                    else:
                        batch.append(nxt)
                try:
                    t = self.transcribe(bytes(int(0.2 * BYTES_PER_SEC)).join(batch), " ".join(texts))
                except Exception:
                    t = ""
                if t and not this.discard:
                    texts.append(t)
                    if on_phrase:
                        on_phrase(t)
                this.finished(len(batch))

        th = threading.Thread(target=worker, daemon=True)
        th.start()

        from .voice import Phrase
        phrase = Phrase()
        started = time.time()
        noise = None
        heard_any = False
        heard_in_phrase = False
        quiet_since = None
        last_loud = started

        def cut(ph: Phrase, ended: float):
            """A phrase is complete: to be recognised, if it is theirs."""
            this.put += 1
            spoken.append(bytes(ph.pcm))
            if who:
                who.cut(ph, ended)
            else:
                jobs.put(bytes(ph.pcm))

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
                samples = array.array("h", data)
                rms = math.sqrt(sum(s * s for s in samples) / max(len(samples), 1))
                noise = background(noise, rms, judged=bool(who))
                if on_level:
                    on_level(min(1.0, rms / 6000))
                loud = rms > max(noise * 2.5, 500)
                now = time.time()
                phrase.add(data, loud, now)
                if loud:
                    heard_any = heard_in_phrase = True
                    quiet_since = None
                    last_loud = now
                elif quiet_since is None:
                    quiet_since = now
                length = phrase.seconds
                need = PHRASE_PAUSE
                if quick_first and this.put == 0 and length < QUICK_MAX:
                    need = quick_first
                paused = quiet_since is not None and now - quiet_since >= need
                if who and heard_in_phrase:
                    who.heard(phrase, now)
                if heard_in_phrase and length >= MIN_PHRASE and (paused or length >= MAX_PHRASE):
                    cut(phrase, last_loud)
                    phrase = Phrase()
                    heard_in_phrase = False
                elif heard_in_phrase and who and (parts := who.split(phrase, now)):
                    cut(parts[0], now - parts[1].seconds)     # theirs; somebody else goes on talking
                    phrase = parts[1]
                elif not heard_in_phrase and length > 3.0:
                    phrase = Phrase(phrase.piece(length - 0.5, length), [False] * 5)   # a little lead-in only
                # Whose sound counts: while somebody else is talking, only what is known to be theirs.
                other = bool(who and who.other)
                spoke, spoke_at = (who.own_at > 0, who.own_at or started) if other else (heard_any, last_loud)
                if spoke:
                    self.last_voice = max(self.last_voice, spoke_at)
                self.mid_phrase = heard_in_phrase and (not who or who.maybe_them(phrase))
                quiet, closing, over = now - spoke_at, None, False
                if silence_stop and spoke and quiet >= min(0.4, silence_stop):
                    so_far = " ".join(texts)
                    unsaid = sounds_unfinished(so_far) or bool(unfinished and _ask(unfinished, so_far))
                    total = max(long_pause, silence_stop) if unsaid else silence_stop
                    closing = (spoke_at + total, total, "unfinished" if unsaid else "quiet")
                    if quiet >= silence_stop:       # they are done, unless there is more to wait for
                        over = (not (this.waiting or self.mid_phrase or unsaid)
                                or quiet >= max(long_pause, silence_stop))
                elif give_up and not spoke:
                    closing = (started + give_up, give_up, "follow")
                if give_up and not spoke and now - started >= give_up:
                    over = True     # a follow-up nobody used
                if silence_stop and not spoke and now - started >= max(NOTHING_HEARD, silence_stop):
                    over = True     # nobody is talking
                hold = over and other and who.hold(phrase, now)
                if over and not hold:
                    break
                self.closing = None if hold or (other and self.mid_phrase) else closing
        finally:
            self.closing = None
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
        end = who.close if who else lambda: jobs.put(None)
        if this.discard:
            self.mid_phrase = False
            end()
            return ""
        if heard_in_phrase:
            cut(phrase, last_loud)
        self.mid_phrase = False
        end()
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
            noise = background(noise, rms)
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
