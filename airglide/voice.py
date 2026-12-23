"""Fitting recognition to one person: their voice print, their words, their corrections.

- Voice print: a speaker-embedding model (WeSpeaker ResNet34, ONNX, run by sherpa-onnx on
  the CPU, ~0.15 s a phrase) turns a phrase into a 256-number vector. The person reads a few
  sentences once; their average vector is the profile. During dictation a phrase that does not
  sound like them (TV, other people) is skipped. Everything stays on this computer.
- Their words (StampR, T3 Code, Ритъм…) go into Whisper's prompt so it spells them right.
- Corrections: what Whisper heard against what they actually read shows its usual mistakes
  for their voice ("Стампер" for "StampR"); those are fixed in every later transcript. They
  can also be added by hand.
"""
from __future__ import annotations

import difflib
import json
import re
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
    "Отвори Zen и влез в StampR.",
    "Пусни нова задача в T3 Code за проекта toplo v2.",
    "Добави в Ритъм задача за утре в десет часа.",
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
    "Сложи среща в Ритъм за петък, двадесет и седми декември, в четиринадесет и тридесет.",
    # Mixed Bulgarian and English, as in work on code.
    "Deploy-ни последния build и провери логовете в терминала.",
    "Отвори pull request-а в GitHub и виж дали тестовете минават.",
    "Can you open the developer console and check the account details?",
    "Качи иконата и screenshot-ите в App Store Connect.",
    # Their projects and apps.
    "В StampR провери сертификата и времевия печат от B-Trust.",
    "Отвори проекта toplo v2 и пусни нова задача за Android версията.",
]
# Words they say all the time: mistakes on these are learned too, not only on "my words".
COMMAND_WORDS = ["Airglide", "надолу", "нагоре", "скролни", "таба", "Zen", "ChatGPT", "T3 Code", "StampR",
                 "Gmail", "Viber", "Google Play", "GitHub", "агента", "Ритъм", "B-Trust", "toplo"]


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
    "Stumper": "StampR", "Stamper": "StampR", "Стампър": "StampR", "Стампер": "StampR",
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
