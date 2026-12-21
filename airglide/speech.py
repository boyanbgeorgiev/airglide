"""Listening (microphone + faster-whisper, on this computer) and speaking (espeak-ng)."""
from __future__ import annotations

import array
import math
import re
import shutil
import subprocess
import threading
import time

RATE = 16000
CHUNK = 1600  # 0.1 s of 16-bit mono


class Listener:
    """Records until the person stops talking (or stop() is called), then transcribes."""

    def __init__(self, model_size: str = "small", language: str = ""):
        self.model_size = model_size
        self.language = language or None
        self._model = None
        self._model_lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._stop = threading.Event()

    # Loading takes a few seconds (and downloads the model the first time).
    def load(self) -> None:
        with self._model_lock:
            if self._model is None:
                from faster_whisper import WhisperModel
                self._model = WhisperModel(self.model_size, device="cpu", compute_type="int8")

    def stop(self) -> None:
        self._stop.set()

    def record(self, on_level=None, max_seconds: float = 30.0, silence_after: float = 1.3,
               wait_for_speech: float = 6.0) -> bytes:
        """Returns raw 16 kHz mono s16 audio. on_level(0..1) is called ~10 times a second."""
        self._stop.clear()
        cmd = ["pw-record", "--rate", str(RATE), "--channels", "1", "--format", "s16", "-"]
        if not shutil.which("pw-record"):
            cmd = ["arecord", "-q", "-f", "S16_LE", "-r", str(RATE), "-c", "1", "-t", "raw", "-"]
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        audio = bytearray()
        started = time.time()
        heard_at = None
        noise = None
        try:
            while not self._stop.is_set():
                data = self._proc.stdout.read(CHUNK * 2)
                if not data:
                    break
                audio += data
                samples = array.array("h", data)
                rms = math.sqrt(sum(s * s for s in samples) / max(len(samples), 1))
                # Track the room's noise floor during the first half second.
                if noise is None or time.time() - started < 0.5:
                    noise = rms if noise is None else (noise * 0.8 + rms * 0.2)
                threshold = max(noise * 2.5, 500)
                if on_level:
                    on_level(min(1.0, rms / 6000))
                now = time.time()
                if rms > threshold:
                    heard_at = now
                if heard_at is None and now - started > wait_for_speech:
                    break
                if heard_at is not None and now - heard_at > silence_after:
                    break
                if now - started > max_seconds:
                    break
        finally:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        if heard_at is None:
            return b""
        return bytes(audio)

    def transcribe(self, pcm: bytes) -> str:
        if not pcm:
            return ""
        import numpy as np
        self.load()
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _info = self._model.transcribe(
            samples, language=self.language, beam_size=1, vad_filter=True,
            initial_prompt="Airglide, отвори, затвори, нов таб, open, close, new tab, Zen, Viber.",
        )
        text = " ".join(s.text.strip() for s in segments).strip()
        # Whisper sometimes "hears" these in silence.
        if re.fullmatch(r"(?i)\W*(thank you|thanks for watching|субтитри.*|абонирайте се.*)?\W*", text):
            return ""
        return text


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
