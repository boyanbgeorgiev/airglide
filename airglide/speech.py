"""Listening (microphone + Whisper) and speaking (espeak-ng).

Dictation runs until the person stops it. While they talk, every phrase that
ends in a short pause is transcribed on this computer in the background, so
the text appears as they go. When a cloud transcriber is set (Groq), the
spoken parts are sent to it once at the end for the accurate final text; the
local text is the fallback when it can't be reached.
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
import threading
import time
import wave

RATE = 16000
CHUNK = 1600            # 0.1 s of 16-bit mono
PHRASE_PAUSE = 0.7      # seconds of quiet that end a phrase
MIN_PHRASE = 0.5        # seconds of audio worth sending on its own
MAX_PHRASE = 20.0       # cut long phrases even without a pause
BYTES_PER_SEC = RATE * 2

HALLUCINATIONS = re.compile(
    r"(?i)\W*(thank you|thanks for watching|субтитри.*|абонирайте се.*|благодаря за гледането.*)?\W*")


def _wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return buf.getvalue()


class GroqTranscriber:
    """Whisper large-v3 on Groq: about a second for a phrase, far better Bulgarian."""
    URL = "https://api.groq.com/openai/v1/audio/transcriptions"

    def __init__(self, api_key: str, model: str = "whisper-large-v3", language: str = ""):
        import httpx
        self.model = model
        self.language = language
        self._http = httpx.Client(timeout=httpx.Timeout(30.0, connect=5.0),
                                  headers={"Authorization": f"Bearer {api_key}"})

    def warm(self) -> None:
        """Open the connection ahead of time so the first dictation doesn't pay for it."""
        try:
            self._http.get("https://api.groq.com/openai/v1/models", timeout=5.0)
        except Exception:
            pass

    def __call__(self, pcm: bytes) -> str:
        data = {"model": self.model, "temperature": "0", "response_format": "json"}
        if self.language:
            data["language"] = self.language
        r = self._http.post(self.URL, data=data, files={"file": ("speech.wav", _wav(pcm), "audio/wav")})
        if r.status_code == 401:
            raise RuntimeError("Groq ключът не е валиден")
        if r.status_code == 429:
            raise RuntimeError("Groq лимитът е изчерпан за момента")
        r.raise_for_status()
        return (r.json().get("text") or "").strip()


class Listener:
    def __init__(self, model_size: str = "small", language: str = "", cloud=None):
        self.model_size = model_size
        self.language = language or None
        self.cloud = cloud          # callable(pcm) -> text, or None for local only
        self.cloud_error = ""       # why the last cloud attempt failed, if it did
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
        """End the dictation. discard=True throws the words away."""
        self._discard = discard
        self._stop.set()

    def _transcribe(self, pcm: bytes, prompt: str) -> str:
        import numpy as np
        self.load()
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _ = self._model.transcribe(
            samples, language=self.language, beam_size=1, vad_filter=True,
            condition_on_previous_text=False,
            initial_prompt=(prompt[-200:] if prompt else
                            "Airglide, отвори, затвори, нов таб, open, close, new tab, Zen, Viber."),
        )
        text = " ".join(s.text.strip() for s in segments).strip()
        return "" if HALLUCINATIONS.fullmatch(text) else text

    def listen(self, on_level=None, on_partial=None, max_seconds: float = 600.0) -> str:
        """Record until stop(); returns the whole text ('' if discarded or silent)."""
        self._stop.clear()
        self._discard = False
        cmd = ["pw-record", "--rate", str(RATE), "--channels", "1", "--format", "s16", "-"]
        if not shutil.which("pw-record"):
            cmd = ["arecord", "-q", "-f", "S16_LE", "-r", str(RATE), "-c", "1", "-t", "raw", "-"]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        texts: list[str] = []
        spoken: list[bytes] = []    # the phrases with speech in them, for the cloud pass
        jobs: queue.Queue = queue.Queue()
        finished = threading.Event()

        def worker():
            while True:
                pcm = jobs.get()
                if pcm is None or finished.is_set():
                    return
                try:
                    t = self._transcribe(pcm, " ".join(texts))
                except Exception:
                    t = ""
                if t and not finished.is_set():
                    texts.append(t)
                    if on_partial:
                        on_partial(" ".join(texts))

        th = threading.Thread(target=worker, daemon=True)
        th.start()

        phrase = bytearray()
        started = time.time()
        noise = None
        heard_in_phrase = False
        quiet_since = None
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
                if noise is None or time.time() - started < 0.5:
                    noise = rms if noise is None else (noise * 0.8 + rms * 0.2)
                if on_level:
                    on_level(min(1.0, rms / 6000))
                loud = rms > max(noise * 2.5, 500)
                now = time.time()
                if loud:
                    heard_in_phrase = True
                    quiet_since = None
                elif quiet_since is None:
                    quiet_since = now
                length = len(phrase) / BYTES_PER_SEC
                paused = quiet_since is not None and now - quiet_since >= PHRASE_PAUSE
                if heard_in_phrase and length >= MIN_PHRASE and (paused or length >= MAX_PHRASE):
                    spoken.append(bytes(phrase))
                    jobs.put(bytes(phrase))
                    phrase = bytearray()
                    heard_in_phrase = False
                elif not heard_in_phrase and length > 3.0:
                    phrase = phrase[-int(0.5 * BYTES_PER_SEC):]  # keep a little lead-in only
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
        if self._discard:
            finished.set()
            jobs.put(None)
            return ""
        if heard_in_phrase:
            spoken.append(bytes(phrase))
            jobs.put(bytes(phrase))
        jobs.put(None)
        self.cloud_error = ""
        if self.cloud and spoken:
            gap = bytes(int(0.3 * BYTES_PER_SEC))
            try:
                text = self.cloud(gap.join(spoken))
                finished.set()   # the local preview is no longer needed
                return "" if HALLUCINATIONS.fullmatch(text) else text
            except Exception as e:
                self.cloud_error = str(e) or type(e).__name__
        th.join()
        return " ".join(texts).strip()


class Speaker:
    def __init__(self):
        self._proc: subprocess.Popen | None = None

    def say(self, text: str) -> None:
        self.stop()
        if not text or not shutil.which("espeak-ng"):
            return
        voice = "bg" if re.search(r"[а-яА-Я]", text) else "en-us"
        clean = re.sub(r"[*_`#>]", "", text)
        self._proc = subprocess.Popen(["espeak-ng", "-v", voice, "-s", "165", clean],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
        self._proc = None
