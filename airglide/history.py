"""A short memory of past requests, so a fresh conversation doesn't start blank.

Each finished request is one line in history.jsonl: when, what was asked, what
was done (tool calls in brief) and the answer. A new model conversation gets
the last few as a compact block (a couple of thousand characters at most);
everything within a conversation the model already has.
"""
from __future__ import annotations

import json
import re
import threading
import time

from .config import DATA_DIR

FILE = DATA_DIR / "history.jsonl"
KEEP = 300          # lines kept on disk
STEP_TEXT = {"result": 8000, "think": 3000, "say": 3000}   # longest text kept per step kind (else 1000)
_lock = threading.Lock()


# What was typed or read on the way may hold passwords, codes and keys. Nobody needs them in the steps
# later, so they are not written down there. (The request and the answer stay as they were said.)
HIDDEN = "•••"
KEYS = re.compile(r"\b(gsk_|sk-|ghp_|gho_|github_pat_|xox[abp]-|AIza|AKIA|eyJ)[\w\-.]{12,}")
PASSWORD = r"(?:парола\w*|password|passcode|passphrase|passwd|пин код\w*|pin code)"
NAMED = re.compile(rf"(?i)({PASSWORD}(?: (?:ти|ми|му|ѝ|им|for|за)\b(?: [\w.]+)?)?\W{{0,3}}(?:е|is)?\W{{1,3}})([^\s«»„“\"']{{4,64}})")
ABOUT = re.compile(r"(?i)парол|passw|passcode|passphrase|\b(?:pin|пин|cvv|cvc|2fa|otp)\b|код за потвърждение|verification code")
MAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)*\.[^\W\d_]{2,}")
ADDRESS = re.compile(r"\w+://\S+|www\.\S+|[\w-]+(\.[\w-]+)*\.[a-z]{2,}([/:?#]\S*)?"      # a site
                     r"|(~|\.{1,2})?/\S*|[\w.-]+(/[\w.-]*)+"                                # a path
                     r"|[\w-]+(\.[a-zA-Z]\w*)+")                                            # a file
# «Пиша «…»» as the person reads it (it may be cut off), and type_text(…) in the short list
SHOWN = re.compile(r"([^\W\d_][\w ]*) «([^«»]*)(»|$)")
BRIEF = re.compile(r"^(\w+)(\()(.*)(\))$", re.S)
TYPED = re.compile(r"\b(type_text|clipboard)\((\S{4,64})\)(?=[\s,.;]|$)|(?:Пиша|Клипборд) «([^\s«»]{4,64})»")
TYPES = ("Пиша", "Клипборд", "type_text", "clipboard")


def _looks_secret(v: str, digits: int = 6) -> bool:
    v = v.strip().rstrip(".,;:!?…")
    if v.isdigit():
        return digits <= len(v) <= 8       # a code
    if len(v) < 6 or re.search(r"\s", v) or MAIL.fullmatch(v) or ADDRESS.fullmatch(v):
        return False
    if not re.search(r"[^\W\d_]", v):
        return False                       # a phone number, a date, a sum
    return bool(re.search(r"\d", v) or len(v) >= 8 and re.search(r"[!@#$%^&*=+~?|\\<>]", v))


def hide(text: str) -> str:
    """A text without the secrets that can be told by their looks."""
    text = KEYS.sub(lambda m: m[1] + HIDDEN, text)
    text = NAMED.sub(lambda m: m[1] + HIDDEN if _looks_secret(m[2], 4) else m[0], text)
    return TYPED.sub(lambda m: m[0].replace(m[2] or m[3], HIDDEN) if _looks_secret(m[2] or m[3]) else m[0], text)


FIELD, MENTIONED = 2, 1


class _Hider:
    """The steps of one request, in their order: what is typed right after a password field was
    pressed is a password whatever it looks like, and so is what follows an e-mail and a Tab. After
    a thought that only mentions one, a single word is."""

    def __init__(self, typed: set[str] = frozenset()):
        self.here, self.thought = 0, ""     # FIELD, MENTIONED (in this thought) or neither
        self.mail = False                   # an e-mail was typed last
        self.typed = set(typed)             # all that was hidden where it was typed
        self.spread: set[str] = set()       # and what is hidden everywhere else too

    def _one(self, m) -> str:
        do, v = m[1], (m[2] if m.re is SHOWN else m[3]).strip()
        if do in TYPES and v:
            mail = bool(MAIL.fullmatch(v))
            plain, looks = mail or "://" in v, _looks_secret(v)
            field = self.here == FIELD and not plain
            word = self.here == MENTIONED and not plain and not re.search(r"\s", v)
            before = any(v == t or v.endswith("…") and t.startswith(v[:-1]) for t in self.typed)
            if field or word and v in self.thought or looks and (word or v.isdigit() or re.search(r"[^\w.-]", v)):
                self.spread.add(v)
            self.here, self.mail = self.here if plain else 0, mail
            if field or word or looks or before:
                self.typed.add(v)
                return m[0].replace(v, HIDDEN)
        elif do in ("Клавиш", "key"):
            if self.mail and v.lower() == "tab":
                self.here = FIELD
        elif ABOUT.search(v):
            self.here, self.mail = FIELD, False
        elif do in ("Натискам", "click_element"):        # another field; the rest (scroll, open…) says nothing
            self.here, self.mail = 0, False
        return m[0]

    def step(self, text: str, kind: str = "tool") -> str:
        if kind == "tool":
            text = (BRIEF if BRIEF.match(text) else SHOWN).sub(self._one, text)
        elif kind in ("think", "say") and ABOUT.search(text) and self.here != FIELD:
            self.here, self.thought = MENTIONED, text
        return hide(text)

    def all(self, texts: list[str]) -> list[str]:
        """Also where it was said again (in a thought, in what a tool answered)."""
        said = sorted((v for v in self.spread if len(v) >= 4), key=len, reverse=True)
        if not said:
            return texts
        again = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, said)) + r")(?!\w)")
        return [again.sub(HIDDEN, t) for t in texts]


def hide_all(steps: list[tuple[str, str]], did: list[str] = ()) -> tuple[list[str], list[str]]:
    """(kind, text) of each step, and the short list of the same steps, without the secrets."""
    h = _Hider()
    texts = h.all([h.step(text, kind) for kind, text in steps])
    short = _Hider(h.typed)
    short.spread |= h.spread
    return texts, short.all([short.step(a) for a in did])


def add(request: str, reply: str, actions: list[str], app: str = "", steps: list | None = None,
        level: str = "", seconds: float = 0.0, status: str = "", run: str = "", conv: str = "") -> None:
    """One finished request: what was asked, the answer in full, and every step (its thinking,
    what it said, each action, what T3 Code answered) for the history window.

    status: done, need (it waits for the person), stopped, failed ("" = done, as in old entries).
    run: the id of a task another agent handed over (its report is in runs.folder(run)).
    conv: the model's conversation that did it, which needs no telling about it."""
    steps = (steps or [])[-300:]
    texts, did = hide_all([(st.get("k", ""), str(st.get("text", ""))) for st in steps], [str(a) for a in actions[:80]])
    entry = {"t": time.time(), "ask": request[:4000], "did": did, "reply": reply[:20000], "app": app}
    if steps:
        entry["steps"] = [dict(st, text=t[:STEP_TEXT.get(st.get("k"), 1000)]) for st, t in zip(steps, texts)]
    if level:
        entry["level"] = level
    if seconds:
        entry["secs"] = round(seconds, 1)
    if status and status != "done":
        entry["status"] = status
    if run:
        entry["run"] = run
    if conv:
        entry["conv"] = conv
    with _lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        try:
            lines = _lines()[-(KEEP - 1):]
        except OSError:
            lines = []
        lines.append(json.dumps(entry, ensure_ascii=False))
        FILE.write_text("\n".join(lines) + "\n")


def _lines() -> list[str]:
    """The file line by line. Not splitlines(): that would also cut inside an answer, at the
    odd line ends (U+2028, U+0085) which JSON leaves as they are."""
    return [x for x in FILE.read_text().split("\n") if x]


def _entry(line: str) -> dict:
    """One line as an entry; {} when it is damaged."""
    try:
        e = json.loads(line)
    except ValueError:
        return {}
    return e if isinstance(e, dict) else {}


def clear() -> None:
    """'New conversation': earlier requests are no longer brought up."""
    with _lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with FILE.open("a") as f:
            f.write(json.dumps({"t": time.time(), "clear": True}) + "\n")


def remove(entry: dict) -> int | None:
    """Take one entry out for good. Returns its place, for put_back; None if it is not there."""
    with _lock:
        try:
            lines = _lines()
        except OSError:
            return None
        for i, line in enumerate(lines):
            e = _entry(line)
            if e and e.get("t") == entry.get("t") and e.get("ask") == entry.get("ask"):
                del lines[i]
                FILE.write_text("\n".join(lines) + "\n" if lines else "")
                return i
    return None


def put_back(entry: dict, at: int) -> None:
    """Undo remove()."""
    with _lock:
        try:
            lines = _lines()
        except OSError:
            lines = []
        lines.insert(max(0, min(at, len(lines))), json.dumps(entry, ensure_ascii=False))
        FILE.write_text("\n".join(lines) + "\n")


def recent(n: int = 8, within: float = 12 * 3600) -> list[dict]:
    try:
        lines = _lines()
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        e = _entry(line)
        if not e:
            continue
        if e.get("clear") or time.time() - e.get("t", 0) > within:
            break
        out.append(e)
        if len(out) >= n:
            break
    return list(reversed(out))


def entries(limit: int = KEEP) -> list[dict]:
    """Everything on disk, newest last, including what came before a "new conversation"."""
    try:
        lines = _lines()
    except OSError:
        return []
    out = []
    for line in lines[-limit * 2:]:
        e = _entry(line)
        if not e.get("clear") and "ask" in e:
            out.append(e)
    return out[-limit:]


def since(t: float, max_chars: int = 1500, conv: str = "") -> str:
    """Requests finished after time t, one line each, but not those of the conversation `conv`."""
    if not t:
        return ""
    lines = []
    for e in recent(10):
        if e.get("t", 0) > t and not (conv and e.get("conv") == conv):
            did = ", ".join(e.get("did") or [])
            lines.append(f"- «{e['ask'][:200]}» → did: {did[:160] or 'nothing on screen'} → "
                         f"answered: {e['reply'][:200]}")
    text = "\n".join(lines)
    return text[-max_chars:]


def summary(n: int = 10, max_chars: int = 3500) -> str:
    entries_ = recent(n)
    lines = []
    for e in entries_:
        when = time.strftime("%H:%M", time.localtime(e["t"]))
        did = ", ".join(e.get("did") or []) or "nothing on screen"
        line = f"- {when} «{e['ask'][:240]}» → did: {did[:240]} → answered: {e['reply'][:300]}"
        lines.append(line)
    text = "\n".join(lines)
    while len(text) > max_chars and lines:
        lines.pop(0)
        text = "\n".join(lines)
    return text


def brief(name: str, args: dict) -> str:
    """One tool call in a few words: open_app(Zen), type_text('здравей…'), key(ctrl+t)."""
    short = name.split("__")[-1]
    if short in ("screenshot", "zoom", "list_windows", "laptop_context"):
        return ""
    for k in ("name", "text", "combo", "key", "message", "direction", "question", "label", "project"):
        if isinstance(args.get(k), str):
            v = args[k].replace("\n", " ")
            return f"{short}({v[:40]}{'…' if len(v) > 40 else ''})"
    return short


TOOL_WORDS = {
    "screenshot": "Снимка на екрана", "zoom": "Гледам отблизо", "click": "Клик", "type_text": "Пиша",
    "key": "Клавиш", "scroll": "Превъртам", "open_app": "Отварям", "drag": "Влача", "point_at": "Показвам",
    "list_windows": "Прозорците", "switch_to_app": "Превключвам на", "laptop_context": "Какво става на лаптопа",
    "t3_start_task": "Нова задача в T3 Code", "t3_send": "Пращам на T3 Code", "open_url": "Отварям",
    "wait_until_done_speaking": "Чакам да довършиш", "t3_wait": "Чакам T3 Code", "t3_read": "Чета чата в T3",
    "find_elements": "Чета бутоните", "click_element": "Натискам", "steps": "Няколко стъпки",
    "read_text": "Чета текста", "clipboard": "Клипборд", "wait": "Изчаквам", "mouse_move": "Местя мишката",
    "confirm_with_user": "Питам те",
}


def describe(name: str, args: dict) -> str:
    """One step for the person to read: "Натискам «Save»", "Отварям play.google.com"."""
    short = name.split("__")[-1]
    word = TOOL_WORDS.get(short, short)
    if short == "steps":
        inner = [describe(st.get("tool", ""), st.get("args") or {}) for st in args.get("steps") or []
                 if isinstance(st, dict)]
        return word + ": " + "; ".join(inner)[:300]
    for k in ("url", "name", "text", "combo", "message", "thread", "project", "direction", "question",
              "label", "window", "query"):
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            v = " ".join(v.split())
            return f"{word} «{v[:120]}{'…' if len(v) > 120 else ''}»"
    if "x" in args and "y" in args:
        return f"{word} ({args['x']}, {args['y']})"
    return word
