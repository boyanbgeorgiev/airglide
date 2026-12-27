"""Fitting recognition to one person: their voice print, their words, their corrections.

- Voice print: a speaker-embedding model (WeSpeaker ResNet34, ONNX, run by sherpa-onnx on
  the CPU, ~0.15 s a phrase) turns a phrase into a 256-number vector. The person reads a few
  sentences once; their average vector is the profile. During dictation a phrase that does not
  sound like them (TV, other people) is skipped. Everything stays on this computer.
- Their words (project and app names…) go into Whisper's prompt so it spells them right.
- Corrections: what Whisper heard against what they actually read shows its usual mistakes
  for their voice ("Т3 код" for "T3 Code"); those are fixed in every later transcript. They
  can also be added by hand.
"""
from __future__ import annotations

import collections
import difflib
import json
import queue
import re
import threading
from pathlib import Path

import numpy as np

from .config import DATA_DIR

VOICE_DIR = DATA_DIR / "voice"
MODEL_FILE = VOICE_DIR / "wespeaker_en_voxceleb_resnet34_LM.onnx"
MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
             "wespeaker_en_voxceleb_resnet34_LM.onnx")
PROFILE_FILE = VOICE_DIR / "profile.json"
CORRECTIONS_FILE = VOICE_DIR / "corrections.json"
SAMPLES_DIR = VOICE_DIR / "samples"
RATE = 16000
MIN_CHECK_SECONDS = 0.8     # shorter phrases ("да") are too short to judge: let them through

SENTENCES = [
    "Отвори Zen и влез в YouTube.",
    "Пусни нова задача в T3 Code за проекта Airglide.",
    "Добави в календара среща за утре в десет часа.",
    "Open the settings and change the language to English.",
    "Направи нов branch и commit-ни промените в GitHub.",
    "Изпрати съобщение на Иван във Viber, че закъснявам с пет минути.",
    "Колко е четиристотин и двадесет делено на седем?",
    "Превърти надолу и отвори първия резултат в Google.",
    "Airglide, скролни надолу, още малко надолу, после нагоре.",
    "Смени таба и отвори ChatGPT в Zen, а после се върни в T3 Code.",
    # Everyday commands, short and long.
    "Затвори таба, върни се назад и презареди страницата.",
    "Стоп. Да, пусни го. Не, другото.",
    "Направи тази задача и я прати на агента в T3 Code.",
    "Изчакай агента да свърши и качи файловете в Google Play конзолата.",
    "Отвори последния имейл в Gmail и копирай кода за потвърждение.",
    "Пиши на Мартин във Viber, че ще се обадя след половин час.",
    "Скролни нагоре до началото и маркирай целия текст.",
    # Numbers, dates, codes.
    "Кодът е едно, осем, пет, пет, три, нула. Телефонът е нула осемстотин осемдесет и девет.",
    "Сложи среща в календара за петък, двадесет и седми декември, в четиринадесет и тридесет.",
    # Mixed Bulgarian and English, as in work on code.
    "Deploy-ни последния build и провери логовете в терминала.",
    "Отвори pull request-а в GitHub и виж дали тестовете минават.",
    "Can you open the developer console and check the account details?",
    "Качи иконата и screenshot-ите в App Store Connect.",
    # Projects and apps.
    "Отвори Notion и провери задачите за тази седмица в Jira.",
    "Отвори проекта Airglide и пусни нова задача за Android версията.",
]
# Words they say all the time: mistakes on these are learned too, not only on "my words".
COMMAND_WORDS = ["Airglide", "надолу", "нагоре", "скролни", "таба", "Zen", "ChatGPT", "T3 Code",
                 "Gmail", "Viber", "Google Play", "GitHub", "агента", "Notion", "Jira", "Safari", "Chrome"]


def sentences(my_words: list[str]) -> list[str]:
    out = list(SENTENCES)
    if my_words:
        out.append("Моите думи са: " + ", ".join(my_words) + ".")
    return out


def parse_words(text: str) -> list[str]:
    return [w.strip() for w in re.split(r"[,;\n]", text or "") if w.strip()]


# ---------------------------------------------------------------- voice print

def available() -> bool:
    try:
        import sherpa_onnx  # noqa: F401
    except ImportError:
        return False
    return True


def download_model() -> None:
    if MODEL_FILE.exists():
        return
    import httpx
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = MODEL_FILE.with_suffix(".part")
    with httpx.stream("GET", MODEL_URL, follow_redirects=True, timeout=60) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_bytes(1 << 16):
                f.write(chunk)
    tmp.replace(MODEL_FILE)


class Embedder:
    def __init__(self, model: Path = MODEL_FILE):
        import sherpa_onnx
        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(model), num_threads=2)
        self._ex = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)

    def __call__(self, pcm: bytes) -> np.ndarray:
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        s = self._ex.create_stream()
        s.accept_waveform(RATE, samples)
        s.input_finished()
        e = np.array(self._ex.compute(s), dtype=np.float32)
        return e / (np.linalg.norm(e) or 1.0)


# Phrases read in one quiet sitting score 0.8-0.95 against each other, but the same person
# dictating later (other room, other mic distance, a short phrase) often scores only 0.4-0.5.
# Other people mostly stay under 0.3, so the bar sits there whatever the setup scores were.
MAX_THRESHOLD = 0.38
LENIENT_DROP = 0.15     # when they pressed the hotkey themselves, they are the one talking


def threshold_for(own: list[float]) -> float:
    return round(float(np.clip(min(own) - 0.4, 0.28, MAX_THRESHOLD)), 3)


def build_profile(embeddings: list[np.ndarray]) -> dict:
    """Average voice print, and a threshold from how alike their own phrases are."""
    E = np.stack(embeddings)
    mean = E.mean(axis=0)
    mean /= np.linalg.norm(mean)
    own = []
    for i in range(len(E)):
        others = np.delete(E, i, axis=0).mean(axis=0)
        own.append(float(E[i] @ (others / np.linalg.norm(others))))
    threshold = threshold_for(own)
    return {"embedding": mean.round(6).tolist(), "threshold": round(threshold, 3),
            "own_scores": [round(x, 3) for x in own]}


def save_profile(profile: dict) -> None:
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    PROFILE_FILE.write_text(json.dumps(profile))


def has_profile() -> bool:
    return PROFILE_FILE.exists()


class VoiceCheck:
    """Says whether a phrase sounds like the person who made the profile."""

    def __init__(self):
        p = json.loads(PROFILE_FILE.read_text())
        self.profile = np.array(p["embedding"], dtype=np.float32)
        self.threshold = min(float(p["threshold"]), MAX_THRESHOLD)   # older profiles were stricter
        self._embed = Embedder()

    def score(self, pcm: bytes) -> float:
        return float(self._embed(pcm) @ self.profile)

    def accept(self, pcm: bytes, lenient: bool = False) -> bool:
        return self.check(pcm, lenient)[0]

    def check(self, pcm: bytes, lenient: bool = False) -> tuple[bool, float | None]:
        """(accepted, score). lenient: the mic was turned on by them, not by itself."""
        if len(pcm) / (2 * RATE) < MIN_CHECK_SECONDS:
            return True, None
        score = self.score(pcm)
        bar = max(0.2, self.threshold - LENIENT_DROP) if lenient else self.threshold
        print(f"voice check: {score:.2f} (needs {bar:.2f})", flush=True)
        return score >= bar, score


# ---------------------------------------------------------------- who is talking now

WINDOW, HOP = 2.0, 1.0      # a phrase still being recorded is judged on its last 2 s, every 1-2 s
FIRST = 1.0                 # and for the first time after this much sound (1 s already tells voices apart)
OWN, OTHER = 0.25, 0.18     # a piece is theirs from OWN up and somebody else's under OTHER; between is unsure
SURE = 0.32                 # so clearly theirs that it counts even in a phrase that fails as a whole
OWN_PAD = 0.6               # seconds kept around their words when a phrase is cut
OTHER_GAP = 3.0             # this much of somebody else in the middle of a phrase is cut out
LAST_LOOK = 0.4             # the microphone closes over somebody else's talk only after this much more of it
# In a quiet room their pieces score 0.5-0.8 and never under OTHER. While a film talks along about as loud
# as they do, they score 0.2-0.4 and one piece in three looks like a stranger; 6 s together hardly ever do.
CLEAR = 0.42                # three in four of their pieces are above this: two strange ones are enough to go by
CLEAR_ONE = 0.55            # one or two pieces are above this: the same
LONG, ENOUGH = 6.0, 5.0     # else it takes two looks at the last 6 s, at least 5, before anything is decided


class Phrase:
    """A stretch of sound being recorded, and whose voice its pieces are."""

    def __init__(self, pcm: bytes = b"", loud: list[bool] | None = None, start: float = 0.0):
        self.pcm = bytearray(pcm)
        self.loud = loud or []                              # one for every 0.1 s
        self.marks: list[tuple[float, float, float]] = []   # (from s, to s, score)
        self.asked = 0.0                                    # judged, or waiting to be, up to here (s)
        self.held: tuple[float, float] | None = None        # see WhoTalks.hold
        self.before: Phrase | None = None                   # the part it was split from
        self.began = self.loud.index(True) / 10 if True in self.loud else None   # its first sound (s)
        self.start = start                                  # time.time() at its first sound
        self.end = 0.0                                      # time.time() at its end, once it is cut

    def add(self, data: bytes, loud: bool, now: float) -> None:
        if loud and self.began is None:
            self.began, self.start = self.seconds, now
        self.pcm += data
        self.loud.append(loud)

    @property
    def seconds(self) -> float:
        return len(self.pcm) / (2 * RATE)

    @property
    def sound_end(self) -> float:
        """Where its last sound ends (s)."""
        return (len(self.loud) - self.loud[::-1].index(True)) / 10 if True in self.loud else 0.0

    def piece(self, a: float, b: float) -> bytes:
        return bytes(self.pcm[int(a * RATE) * 2:int(b * RATE) * 2])


class WhoTalks:
    """Tells the person's voice from others' while the microphone is on.

    A video or people in the room are speech too: they kept the microphone open for minutes after
    the person had finished, and got mixed with their words into one long phrase. So a phrase is
    judged while it is still being recorded, `other` says that somebody else is talking now, and
    `own_at` when the person was last heard. All judging is done in order in one thread, which hands
    on what is theirs with accepted(pcm) and accepted(None) at the end.
    """

    def __init__(self, check: "VoiceCheck", lenient: bool, accepted, rejected):
        self.check, self.lenient = check, lenient
        self._accepted, self._rejected = accepted, rejected
        self.other = False
        self.own_at = 0.0           # 0: not heard yet
        self._other_at = 0.0
        self._strange = 0           # pieces in a row that were somebody else
        self._theirs_so_far: list[float] = []               # the scores of the pieces that were all theirs
        self._last: tuple = (None, OWN)                     # the last piece: its phrase and score
        self._sound: collections.deque = collections.deque(maxlen=int(LONG * 10))    # (when, 0.1 s of a phrase)
        self._strangers: list[float] = []                   # when the last long looks were, that were not them
        self._closing: tuple[float, float] | None = None    # see hold
        self._jobs: queue.Queue = queue.Queue()
        self._open: list[Phrase] = []                       # complete phrases waiting to be judged
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    # -- from the recorder
    def heard(self, ph: Phrase, now: float) -> None:
        """More sound came: judge the last piece when it is time (and it holds speech)."""
        if ph.began is None:
            return
        self._sound.append((now, bytes(ph.pcm[-RATE // 5:])))
        at = ph.seconds
        sure = bool(ph.marks) and ph.marks[-1][2] >= SURE and not self.other
        if at < (ph.asked + (2 * HOP if sure else HOP) if ph.asked else ph.began + FIRST):
            return
        recent = ph.loud[int(max(ph.began, at - WINDOW) * 10):]
        if sum(recent) >= .4 * len(recent) and self._jobs.qsize() < 2:   # a slow computer skips some
            self._ask(ph, now)

    def _ask(self, ph: Phrase, now: float) -> None:
        at = ph.asked = ph.seconds
        a = max(0.0, at - WINDOW, ph.began - .2)
        self._jobs.put(("piece", ph, ph.piece(a, at), (a, at), now))

    def cut(self, ph: Phrase, last_loud: float) -> None:
        """A phrase is complete: is it theirs?"""
        ph.end = last_loud
        self._open.append(ph)
        self._jobs.put(("phrase", ph, None, None, last_loud))

    def split(self, ph: Phrase, now: float) -> tuple[Phrase, Phrase] | None:
        """They finished and somebody else goes on without a pause: (their part, the rest)."""
        if not self.other or not self._sure_of_it(now):
            return None
        mine = [m for m in ph.marks if m[2] >= OWN]
        if not mine or mine[-1][1] + OWN_PAD > ph.seconds - .3:
            return None
        at = int((mine[-1][1] + OWN_PAD) * 10) / 10
        n = round(at * 10)
        a = Phrase(ph.piece(0, at), ph.loud[:n], ph.start)
        b = Phrase(ph.piece(at, ph.seconds), ph.loud[n:], now - (ph.seconds - at))
        a.marks = [m for m in ph.marks if m[0] < at]
        b.marks = [(max(0.0, m[0] - at), m[1] - at, m[2]) for m in ph.marks if m[1] > at]
        b.asked, b.before = max(0.0, ph.asked - at), a
        return a, b

    def maybe_them(self, ph: Phrase) -> bool:
        """The sound of this phrase may be theirs, as far as is known yet."""
        return ph.began is not None and (not self.other or not ph.marks or ph.marks[-1][2] >= OTHER)

    def hold(self, ph: Phrase, now: float) -> bool:
        """The microphone is about to close over somebody else's talk. True: not yet, the newest sound
        may be theirs. Sound that starts from now on does not count, or one more sentence of a film
        after another would keep it open."""
        if not self.other:
            return True             # it has just turned out to be them
        if self._closing is None or self._closing[0] != self.own_at:
            self._closing = (self.own_at, now)
        since = self._closing[1]
        if any(p.start <= since for p in list(self._open)):
            return True
        if ph.began is None or ph.start > since:
            return False
        if ph.held is None or ph.held[0] != self.own_at:
            ph.held = (self.own_at, ph.seconds)
        look = max(ph.held[1] + LAST_LOOK, ph.began + FIRST)
        if ph.marks and ph.marks[-1][1] >= min(look, ph.sound_end) and ph.marks[-1][2] < OTHER:
            return not self._sure_of_it(now)
        if ph.seconds >= (look if ph.asked < look else ph.asked + HOP) and self._jobs.empty():
            self._ask(ph, now)
        return True

    def _clear(self) -> bool:
        last = sorted(self._theirs_so_far[-8:])
        return last[len(last) // 4] >= CLEAR if len(last) > 2 else bool(last) and last[0] >= CLEAR_ONE

    def _sure_of_it(self, now: float) -> bool:
        """Somebody else is talking, and it is not them talking along with it."""
        if self._clear():
            return True
        looks = [t for t in list(self._strangers) if t > self.own_at]
        if len(looks) > 1 and now - looks[-1] < 1.5:
            return True
        sound = [d for t, d in self._sound if t > self.own_at]
        if len(sound) >= ENOUGH * 10 and self._jobs.empty() and not (looks and now - looks[-1] < HOP):
            self._jobs.put(("long", None, b"".join(sound), None, now))
        return False

    def close(self) -> None:
        self._jobs.put(None)

    # -- the judging thread
    def _run(self) -> None:
        try:
            while (job := self._jobs.get()) is not None:
                kind, ph, pcm, span, when = job
                if kind == "piece":
                    try:
                        score = self.check.score(pcm)
                    except Exception:
                        continue
                    self._piece(ph, score, when)
                    ph.marks.append((*span, score))
                    continue
                if kind == "long":
                    self._long(pcm, when)
                    continue
                part, score = self._judge(ph)
                if part is None:
                    self._rejected(score)
                else:
                    self._accepted(part)
                self._open.remove(ph)
        finally:
            self._accepted(None)

    def _long(self, pcm: bytes, when: float) -> None:
        try:
            theirs = self.check.score(pcm) >= OTHER
        except Exception:
            theirs = False
        if theirs:
            self.own_at, self._strange = max(self.own_at, when), 0
            if when >= self._other_at:
                self.other = False
        else:
            self._strangers = [*self._strangers[-1:], when]

    def _piece(self, ph: Phrase, score: float, when: float) -> None:
        last, self._last = self._last[1] if self._last[0] is ph else None, (ph, score)
        if score >= OWN and (last is None or last >= OWN):
            self._theirs_so_far.append(score)
        elif score < OWN and last is not None and last >= OWN and self._theirs_so_far:
            self._theirs_so_far.pop()                       # half of it was already somebody else
        if score >= OWN:
            self.own_at, self._strange = max(self.own_at, when), 0
            if when >= self._other_at:
                self.other = False
        elif score >= OTHER:
            self._strange = 0
        else:
            self._strange += 1
            if self._strange >= 2 and when > self.own_at:
                self.other, self._other_at = True, when

    def _judge(self, ph: Phrase) -> tuple[bytes | None, float]:
        """(their part of the phrase, None if there is none; the score)."""
        pcm, marks = bytes(ph.pcm), ph.marks
        try:
            end = ph.sound_end
            if any(m[2] < OTHER for m in marks) and end - marks[-1][1] >= .4:    # its end is not judged yet
                a = max(0.0, end - WINDOW)
                marks.append((a, end, self.check.score(ph.piece(a, end))))
            best = max((m[2] for m in marks), default=0.0)
            mean = sum(m[2] for m in marks) / len(marks) if marks else 0.0
            if len(marks) >= 3 and best < OTHER and self._clear():
                ok, score = False, mean
            elif len(marks) >= 2 and min(m[2] for m in marks) >= max(SURE, self.check.threshold):
                ok, score = True, mean                # already known, piece by piece
            else:
                ok, score = self.check.check(pcm, self.lenient)
                if score is None and self.other:      # too short to judge well, amid somebody else's talk
                    score = self.check.score(pcm)
                    ok = score >= OWN
                elif not ok and ph.before and mean >= OTHER:   # a weak rest of a phrase: as one with the start
                    ok = self.check.check(bytes(ph.before.pcm) + pcm, self.lenient)[0]
        except Exception:
            return pcm, 0.0
        until = ph.end
        if ok or best >= SURE:
            spans = self._theirs(ph)
            mine = [i for i, m in enumerate(marks) if m[2] >= OWN]
            if mine:                 # weak ones in the middle of their words: something talks along
                self._theirs_so_far += [m[2] for m in marks[mine[0]:mine[-1]] if m[2] < OWN
                                        and any(a < (m[0] + m[1]) / 2 < b for a, b in spans)]
            until = ph.end - (ph.seconds - spans[-1][1])
            known = max((m[1] for m in marks if m[2] >= OTHER), default=ph.seconds)
            if sum(m[0] >= known - HOP and m[2] < OTHER for m in marks) > 1:   # kept, but hardly them any more
                until = min(until, ph.end - max(0.0, ph.sound_end - known))
            pcm = b"".join(ph.piece(a, b) for a, b in spans)
            if (kept := len(pcm) / (2 * RATE)) < ph.seconds - .1:
                print(f"voice: kept {kept:.1f} s of {ph.seconds:.1f} s, the rest is somebody else", flush=True)
            self.own_at, self._strange = max(self.own_at, until), 0
            if until > self._other_at:
                self.other = False
            return pcm, float(score or 0.0)
        if ph.end > self.own_at:
            self.other, self._other_at, self._strange = True, max(self._other_at, ph.end), 2
        return None, float(score or 0.0)

    def _somebody_else(self, ph: Phrase, a: float, b: float) -> bool:
        """This stretch, strange piece by piece, is so as a whole too."""
        return (self._clear() or b - a >= ENOUGH) and self.check.score(ph.piece(a, b)) < OTHER

    def _theirs(self, ph: Phrase) -> list[tuple[float, float]]:
        """The phrase without the long stretches that are surely somebody else: only what was judged so,
        piece after piece, is left out. What is unsure stays, it may be them far from the microphone."""
        marks, spans, at, i = sorted(ph.marks), [], 0.0, 0
        while i < len(marks):
            j = i
            while j < len(marks) and marks[j][2] < OTHER:
                j += 1
            if j - i >= 2 and j - i < len(marks):
                a = marks[i - 1][1] + OWN_PAD if i else 0.0
                b = marks[j][0] - OWN_PAD if j < len(marks) else ph.seconds
                if b - a >= (OTHER_GAP if i and j < len(marks) else OTHER_GAP - OWN_PAD) and self._somebody_else(ph, a, b):
                    if a > at:
                        spans.append((at, a))
                    at = b
            i = max(j, i + 1)
        if ph.seconds > at:
            spans.append((at, ph.seconds))
        return spans


# ---------------------------------------------------------------- corrections

def _tokens(text: str) -> list[str]:
    return [t.strip(".,!?;:„“\"'()") for t in text.split() if t.strip(".,!?;:„“\"'()")]


def _norm(t: str) -> str:
    return t.lower().replace("ё", "е")


def learn(expected: str, heard: str, my_words: list[str]) -> dict[str, str]:
    """Mistakes on their words in one read sentence: {what Whisper wrote: what they said}."""
    e, h = _tokens(expected), _tokens(heard)
    sm = difflib.SequenceMatcher(None, [_norm(x) for x in e], [_norm(x) for x in h], autojunk=False)
    found = {}
    words = [_norm(w) for w in list(my_words) + COMMAND_WORDS]
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "replace":
            continue
        # Same number of words on both sides: learn word by word ("Skydive скрони" -> two fixes),
        # so each fix also applies on its own later; otherwise the phrase as a whole ("Т3 код").
        block = (" ".join(e[i1:i2]), " ".join(h[j1:j2]))
        whole_name = any(" " in w and w in _norm(block[0]) for w in words)   # "T3 Code" stays together
        pairs = (list(zip(e[i1:i2], h[j1:j2])) if i2 - i1 == j2 - j1 > 1 and not whole_name else [block])
        for right, wrong in pairs:
            if len(wrong) < 3 or len(wrong) > 40 or len(right.split()) > 4:
                continue
            if any(w in _norm(right) for w in words):
                found[wrong] = right
    return found


def accuracy(expected: str, heard: str) -> float:
    e, h = [_norm(x) for x in _tokens(expected)], [_norm(x) for x in _tokens(heard)]
    return difflib.SequenceMatcher(None, e, h, autojunk=False).ratio() if e else 0.0


# Mistakes seen on their dictations: written to the corrections file the first time, so
# they can be edited or removed in "Настрой гласа ми…".
DEFAULT_CORRECTIONS = {
    "Недобе": "надолу", "Недоби": "надолу", "Дадол": "надолу", "Дадолу": "надолу",
    "на дол": "надолу", "на Добе": "надолу", "Надобе": "надолу", "Нагорье": "нагоре",
    "SetupR Glide": "Set Up Airglide", "Setup Glide": "Set Up Airglide", "Setup R Glide": "Set Up Airglide",
    "Air Glide": "Airglide", "Airglade": "Airglide", "Еър глайд": "Airglide", "Ейр глайд": "Airglide",
    "Еърглайд": "Airglide", "Ейрглайд": "Airglide", "Skydive": "Airglide", "Скайдайв": "Airglide",
    "Т3 Code": "T3 Code", "Т3": "T3", "Ти три код": "T3 Code", "T3 Код": "T3 Code",
    "аккаунт": "акаунт", "аккаунта": "акаунта", "аккаунтът": "акаунтът", "аккаунти": "акаунти",
    "скрони": "скролни", "скромнеш": "скролнеш", "скръвам": "скролвам", "скрол ни": "скролни",
    "нов тапа": "нов таб", "таповете": "табовете",
}


def load_corrections() -> dict[str, str]:
    if not CORRECTIONS_FILE.exists():
        save_corrections(DEFAULT_CORRECTIONS)
    try:
        return dict(json.loads(CORRECTIONS_FILE.read_text()))
    except (OSError, ValueError):
        return dict(DEFAULT_CORRECTIONS)


def save_corrections(mapping: dict[str, str]) -> None:
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    CORRECTIONS_FILE.write_text(json.dumps(mapping, ensure_ascii=False, indent=1))


def parse_corrections(text: str) -> dict[str, str]:
    out = {}
    for line in (text or "").splitlines():
        if "→" in line or "->" in line:
            wrong, right = re.split(r"→|->", line, maxsplit=1)
            if wrong.strip() and right.strip():
                out[wrong.strip()] = right.strip()
    return out


def format_corrections(mapping: dict[str, str]) -> str:
    return "\n".join(f"{w} → {r}" for w, r in mapping.items())


def apply(text: str, mapping: dict[str, str]) -> str:
    def fix(right):
        def sub(m):
            # Keep a capital at the start of a sentence ("Недобе." -> "Надолу.").
            if m.group(0)[:1].isupper() and right[:1].islower():
                return right[:1].upper() + right[1:]
            return right
        return sub
    for wrong, right in sorted(mapping.items(), key=lambda kv: -len(kv[0])):
        text = re.sub(r"(?<!\w)" + re.escape(wrong) + r"(?!\w)", fix(right), text, flags=re.IGNORECASE)
    return text
