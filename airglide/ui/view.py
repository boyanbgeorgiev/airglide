"""What the bar shows, worked out from what is going on. Plain data and no Qt, so every state can
be tested: the controller fills a `State`, `compose()` turns it into a `View`, the bar draws it.

When several things are true at once: a question, then listening, then typing, then work, then
the answer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .. import plat
from ..history import TOOL_WORDS
from .messages import problem, when_words

FULL, COMPACT = "full", "compact"
SHORT = 60           # an answer this short, given without the model, is only a small pill


@dataclass(frozen=True)
class Act:
    """A button: its id is what the bar reports when it is pressed."""
    id: str
    text: str = ""
    kind: str = "ghost"            # quiet, primary, warm, ghost; "" with only an icon
    icon: str = ""
    keys: str = ""
    tip: str = ""


@dataclass(frozen=True)
class Hint:
    keys: str
    text: str


@dataclass(frozen=True)
class RowSpec:
    text: str
    icon: str = ""
    note: str = ""
    fill: bool = False             # goes into the field instead of being sent
    act: str = ""                  # does this instead ("help")
    bold: str = ""


@dataclass
class Work:
    ask: str = ""                  # the request being worked on
    status: str = ""
    started: float = 0.0
    steps: list = field(default_factory=list)
    app: str = ""                  # the app it works in, for the person: "Zen"
    win: dict | None = None        # its window, for the icon
    deep: bool = False
    run: dict | None = None        # a task from another agent: {"t3": bool, "title": str}


@dataclass
class Shown:
    """A finished answer."""
    text: str = ""
    ask: str = ""
    seconds: float = 0.0
    steps: list = field(default_factory=list)
    t0: float = 0.0
    app: str = ""
    win: dict | None = None
    model: bool = True             # Claude took part (not a plain command)
    need: bool = False             # it waits for them
    run: dict | None = None
    more: int = 0                  # requests answered together with it
    others: str = ""               # …and what they were answered, when this one is a problem
    steps_open: bool = False


@dataclass
class State:
    now: float = 0.0
    typing: bool = False
    typed: str = ""                # what is in the field
    instant: bool = False          # the field holds a command that needs no model
    listening: bool = False
    follow: bool = False           # the microphone opened by itself after an answer; nobody spoke yet
    heard: str = ""
    recognising: bool = False
    closing: tuple | None = None   # (s left, s in all, kind), see Listener.closing
    by_hand: bool = False          # the recording ends only by hand
    engine: str = ""               # "Groq · large-v3"
    local: bool = False            # recognised on this computer
    local_why: str = ""
    local_wanted: bool = False     # ...because they chose so
    skipped: tuple | None = None   # (text, button, act): a phrase was left out, and why
    said: str = ""                 # what it answered while they still talk
    resume: str = ""               # the earlier request the next one goes on from
    target: str = ""               # the app that will get what they say
    win: dict | None = None
    work: Work | None = None
    queue: list = field(default_factory=list)      # (id, text)
    details: bool = True
    shrunk: bool = False
    question: str = ""
    spoken: bool = False           # the request came by voice
    shown: Shown | None = None
    note: tuple | None = None      # (text, icon, small text)
    arrived: bool = False          # the answer came while they were typing the next thing
    copied: bool = False           # the answer was just copied
    speaking: bool = False         # it is being read aloud
    rows: list = field(default_factory=list)       # (label, [RowSpec])
    later: float = 0.0             # a request waits for the limit to end


@dataclass
class View:
    name: str
    pill: bool = False
    slot: str = "wing"             # mic, mic-on, app, wing, sun, check, info, warn, bad
    win: dict | None = None
    input: bool = False            # the head is a text field
    title: str = ""
    title_role: str = "bar"
    title_color: str = "t1"
    title_lines: int = 1
    tag: tuple = ()                # (text, icon, colour)
    meta: str = ""
    meta_color: str = "t3"
    clock: str = ""
    acts: list = field(default_factory=list)
    line: str = "rest"
    line_args: dict = field(default_factory=dict)
    body: list = field(default_factory=list)       # (kind, *data)
    body_max: int = 0              # px; 0: what the screen allows
    follow_end: bool = False       # new text keeps the end in view
    left: list = field(default_factory=list)       # the foot
    right: list = field(default_factory=list)


CLOSE = Act("close", icon="close", kind="", tip="Скрий. Работата продължава.")
STOP = Act("stop", icon="stop", kind="", tip="Спри задачата и чакащите след нея")
MENU = Act("menu", icon="more", kind="", tip="Меню")


def mic() -> Act:
    return Act("talk", "Кажи", "quiet", "mic", tip=f"Говори ({plat.TALK_KEY})")


def pen() -> Act:
    return Act("type", "Напиши", "ghost", "pen", tip=f"Пиши ({plat.TOGGLE_KEY})")




# ---------------------------------------------------------------- words
def clock(s: float) -> str:
    s = max(0, int(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def secs(s: float, digits: int = 1) -> str:
    """2.5 -> "2,5"."""
    return f"{max(0.0, s):.{digits}f}".replace(".", ",")


def spent(s: float) -> str:
    if s < 9.95:
        return f"{secs(s).removesuffix(',0')} s"
    if s < 60:
        return f"{s:.0f} s"
    m, r = divmod(int(s + .5), 60)
    return f"{m // 60} ч {m % 60} мин" if m >= 60 else f"{m} мин" + (f" {r} s" if r else "")


def quoted(text: str) -> str:
    return "„" + " ".join(text.split()) + "“" if text.strip() else ""


def ours(text: str) -> str:
    """The person's request as shown: without the mark agent tasks carry."""
    return (text or "").removeprefix("🤖 ").strip()


def dots(*parts) -> str:
    return " · ".join(p for p in parts if p)


def many(n: int, one: str, more: str) -> str:
    return f"{n} {one if n == 1 else more}"


GENERIC = {"Кликвам", "Отварям", "Пиша", "Натискам", "Действам", "Търся", "Работя", "Влача", "Показвам", "Превключвам",
           "Натискам клавиш", "Чета текста", "Клипборд"}
WAIT_T3 = re.compile(r"^Чакам T3 Code: «(.*?)» \(([\d:]+)\)(?: — агентът: (.*))?$", re.S)


def is_thinking(status: str) -> bool:
    return not status or status.startswith(("Мисля", "Продължавам към целта"))


def now_doing(w: Work) -> tuple[str, str]:
    """(what it does now, a second line if there is more to say)."""
    s = (w.status or "").strip()
    if m := WAIT_T3.match(s):
        return f"Чакам „{m.group(1)}“ в T3 Code", ("агентът: " + " ".join(m.group(3).split())) if m.group(3) else ""
    plain = s.rstrip("…").strip()
    if plain in ("", "Мисля"):
        return ("Мисля по-задълбочено" if w.deep and not w.steps else "Мисля"), ""
    if plain in GENERIC:          # "Кликвам": the step says on what
        last = next((st for st in reversed(w.steps) if st.get("k") == "tool"), None)
        if last:
            plain = step_words("tool", " ".join(str(last.get("text", "")).split()))
    return plain.replace("«", "„").replace("»", "“"), ""


def step_words(kind: str, text: str) -> str:
    """A step for the person: tools by what they do, not by their name in the code."""
    text = text.strip()
    if m := re.match(r"([a-z][a-z0-9_]+): ", text):
        word = TOOL_WORDS.get(m.group(1))
        if word:
            text = text[m.end():] if kind == "result" else f"{word}: {text[m.end():]}"
    return text.replace("«", "„").replace("»", "“") if kind == "tool" else text


def tools(steps: list) -> int:
    return sum(1 for st in steps if st.get("k") == "tool")


def run_tag(run: dict) -> tuple:
    return ("T3 Code" if run.get("t3") else "Терминал", "hand" if run.get("t3") else "terminal", "airText")


def yes_words(question: str) -> str:
    """The yes button says what it does: "Да, изпрати го"."""
    q = question.lower()
    for stem, say in (("пратя", "изпрати го"), ("започна", "започни я"), ("затворя", "затвори го"), ("изтрия", "изтрий го"),
                      ("купя", "купи го"), ("платя", "плати го"), ("публикувам", "публикувай го"), ("натисна", "натисни го"),
                      ("send", "")):
        if stem in q:
            return f"Да, {say}" if say else "Да"
    return "Да, направи го" if q.startswith("да ") else "Да"


# ---------------------------------------------------------------- states
def compose(s: State) -> View:
    if s.question:
        return _ask(s)
    if s.listening:
        return _listen(s)
    if s.typing:
        return _type(s)
    if s.work:
        return _work(s)
    if s.shown:
        return _shown(s)
    if s.note:
        return _note(s)
    return _type(s)


def _note(s: State) -> View:
    text, icon, small = (*s.note, "", "")[:3]
    return View("note", pill=True, slot=icon or "info", title=text, meta=small, acts=[CLOSE], line="")


def _ask(s: State) -> View:
    w = s.work
    q = s.question.strip()
    how = f"Или кажи „да“ или „не“ с {plat.TALK_KEY}." if not s.listening else "Кажи „да“ или „не“."
    return View("ask", slot="app" if s.win else "sun", win=s.win, title=q, title_lines=4,
                meta=dots(w.app if w else s.target, "чакам те"), acts=[STOP, CLOSE] if w else [CLOSE], line="fork",
                body=[("fork", yes_words(q), "Не", how)])


def _listen(s: State) -> View:
    v = View("listen", slot="mic-on", title="Слушам", acts=[], line="listen" if s.heard else "ready", follow_end=True)
    left, total, kind = s.closing or (0.0, 0.0, "")
    v.meta = dots(f"в {s.target}" if s.target else "", s.engine)
    if s.local:
        v.meta, v.meta_color = dots(f"в {s.target}" if s.target else "", "разпознавам тук"), "warn"
    if s.follow and not s.heard:
        # The answer stays where it is; only its line starts to count.
        v = _shown(s, following=True) if s.shown else v
        v.name, v.slot, v.pill = "follow", "mic-on", False
        v.title, v.title_role, v.title_color = "Слушам за още", "bar", "t1"
        v.tag = ()
        v.meta = f"Спирам след {max(1, round(left))} s, ако мълчиш" if kind == "follow" else "Кажи следващото"
        v.meta_color, v.clock = "t3", ""
        if s.skipped:
            v.meta, v.meta_color = s.skipped[0], "warn"
        v.acts = [Act("finish", "Спри да слушаш", "ghost", tip="Микрофонът спира, отговорът остава"), CLOSE]
        v.right = [a for a in v.right if a.id != "talk"]          # it is on already
        v.line, v.line_args = "follow", {"left": left if kind == "follow" else total or 8, "total": total or 8}
        return v
    v.acts = [Act("drop", "Откажи", "ghost", tip="Забрави какво казах"),
              Act("finish", "Готово", "warm", keys=plat.TALK_KEY, tip="Спри микрофона и започвай")]
    v.body_max = 6 * 26 + 8
    if s.heard:
        v.body.append(("speech", s.heard, s.recognising))
        if kind == "quiet" and left > 0:
            v.name, v.line, v.line_args = "land", "land", {"left": left, "total": total}
            v.title, v.meta, v.meta_color = f"Спирам след {secs(left)} s", "Говори, ако има още", "t3"
        elif kind == "unfinished":
            v.name, v.line, v.line_args = "land", "land", {"left": left, "total": total}
            v.title, v.meta, v.meta_color = "Чакам да довършиш", f"до {secs(left, 0)} s", "t3"
        elif kind == "quiet":
            v.title, v.line, v.line_args = "Разпознавам", "land", {"left": 0.0, "total": total}
        elif s.work and s.work.started and is_thinking(s.work.status) is False:
            v.title = "Слушам и вече гледам"
        elif s.work and s.work.ask:
            v.title = "Слушам и вече мисля"
    else:
        stop = ("Спирам, когато натиснеш „Готово“." if s.by_hand else "Спирам сам, когато замълчиш.")
        v.body.append(("hint", ("Кажи какво да направя. ", "t1"), (stop, "t2")))
    if s.said:
        v.body.append(("text", s.said if len(s.said) < 280 else s.said[:280].rstrip() + "…", "ui", "t2"))
        v.body_max += 3 * 21
    elif s.work and s.work.run is None and s.heard and _same(s.work.ask, s.heard) and not is_thinking(s.work.status):
        doing, more = now_doing(s.work)            # it acts already, or holds a click until they stop
        v.body.append(("text", (more or doing).rstrip(".…") + "…", "ui", "t2"))
        v.body_max += 2 * 21
    if s.resume:
        v.body.append(_resume(s))
        v.body_max += 60
    if s.skipped:
        v.body.append(("strip", *s.skipped))
        v.body_max += 70
    elif s.local and not s.local_wanted:
        why = f"{s.local_why[:1].upper()}{s.local_why[1:]}. " if s.local_why else ""
        v.body.append(("strip", why + "Затова разпознавам тук и може да бъркам повече.", "Оправи", "settings:speech"))
        v.body_max += 70
    if s.work and s.work.ask and s.work.run is None and s.work.ask != s.heard and not _same(s.work.ask, s.heard):
        v.body.append(_work_row(s))
        v.body_max += 60
    elif s.work and s.work.run is not None:
        v.body.append(_work_row(s))
        v.body_max += 60
    return v


def _resume(s: State) -> tuple:
    text = " ".join(ours(s.resume).split())
    return ("strip", f"Продължавам от „{text if len(text) < 90 else text[:88].rstrip() + '…'}“", "Махни", "resume-off", "air", "reply")


def _same(a: str, b: str) -> bool:
    a, b = " ".join(a.split()), " ".join(b.split())
    return bool(a) and bool(b) and (a in b or b in a)


def _work_row(s: State) -> tuple:
    w = s.work
    doing, _ = now_doing(w)
    return ("work", doing, "твоето е следващо" if s.typing or s.listening else "", clock(s.now - w.started) if w.started else "")


def _type(s: State) -> View:
    text = s.typed.strip()
    v = View("type", slot="mic", input=True, line="rest")
    busy = s.work is not None
    if text:
        v.acts = [Act("send", "Добави" if busy else "Прати", "primary", "plus" if busy else "send"), CLOSE]
    else:
        v.acts = [MENU, CLOSE]
    how = "веднага, без Claude" if s.instant else "след текущата задача" if busy else "изпрати"
    v.left = [Hint(plat.TALK_KEY, "говори"), Hint("Enter", how)] if not text else [Hint("Enter", how), Hint("Esc", "скрий")]
    if busy:
        v.line, v.line_args = "work", _line_args(s)
        v.body.append(_work_row(s))
    elif s.shown and (not text or s.arrived):
        sv = _shown(s)
        v.line, v.line_args, v.body = sv.line if not sv.pill else "rest", sv.line_args, sv.body
        if sv.pill:
            v.body = [("text", s.shown.text, "body", "t1")]
        elif sv.name == "problem":                # the field took the place of the title: say it here
            v.body = [("text", sv.title, "strong", "t1"), *sv.body]
        v.left, v.right = sv.left, [a for a in sv.right if a.id not in ("type", "talk")]
        return v
    if s.resume:
        v.body.append(_resume(s))
    if s.note and not text:
        v.body.append(("strip", ". ".join(x for x in (s.note[0], *s.note[2:3]) if x) + ".", "", "", "air", s.note[1] or "info"))
    for label, rows in s.rows:
        if rows:
            v.body.append(("rows", label, rows))
    v.right = [Act("help", "Какво мога да кажа", "ghost"), Act("history", "История", "ghost")]
    return v


def _line_args(s: State) -> dict:
    w = s.work
    return {"started": w.started, "steps": w.steps, "thinking": is_thinking(w.status), "duo": w.run is not None}


def _work(s: State) -> View:
    w = s.work
    doing, more = now_doing(w)
    n, waits = tools(w.steps), len(s.queue)
    ask = ours(w.ask)
    full = s.details and not w.steps and len(ask) > 40      # until the first step: how it understood them, whole
    words = "" if full else quoted(ask)
    v = View("work", slot="app" if w.win and not (is_thinking(w.status) and not n) else "wing", win=w.win, title=doing,
             clock=clock(s.now - w.started) if w.started else "", line="work", line_args=_line_args(s))
    if s.shrunk:
        v.name, v.pill, v.line = "pill", True, ""
        v.meta = many(waits, "чака", "чакат") if waits else ""
        v.acts = [STOP, Act("grow", icon="down", kind="", tip="Покажи повече")]
        return v
    if w.run is not None:
        v.tag = run_tag(w.run)
        v.meta = dots(f"Задача от „{w.run['title']}“" if w.run.get("title") else "Задача от друг агент",
                      w.app, f"стъпка {n}" if n else "", words)
    else:
        v.meta = dots(w.app if n or w.win and w.app else "", f"стъпка {n}" if n else "",
                      "" if s.details else many(waits, "чака", "чакат") if waits else "", words)
    if more:
        v.meta = more
    v.acts = [Act("stop", "Спри", "quiet", "stop", tip=STOP.tip), Act("details", icon="up" if s.details else "down", kind="",
                        tip="Скрий стъпките" if s.details else "Покажи стъпките"), CLOSE]
    if not s.details:
        v.acts[1:1] = [Act("talk", icon="mic", kind="", tip=f"Кажи още ({plat.TALK_KEY})"), MENU]
    elif full:
        v.body.append(("text", quoted(ask[:800]), "ui", "t2"))
    if s.details and w.steps:
        v.name, v.line, v.follow_end = "steps", "bend", True
        v.line_args = {}
        v.body.append(("steps", w.steps, w.started, True))
    if s.details and s.queue:
        v.body.append(("queue", list(s.queue)))
    if s.details:
        v.left = [Act("type", "Напиши още", "ghost", "pen", tip=f"Пиши ({plat.TOGGLE_KEY})"),
                  Act("talk", "Кажи още", "ghost", "mic", tip=f"Говори ({plat.TALK_KEY})")]
        v.right = [Act("history", "История", "ghost"), MENU]
    return v


def only_done(a: Shown) -> bool:
    """„Готово.“ from a plain command: nothing in it to read again."""
    return not (a.model or a.need) and ours(a.text).rstrip(".") in ("Готово", "Done")


def refused(text: str) -> bool:
    """A plain command that did not happen, by its words (see app._run_plan and commands)."""
    return text.startswith(("Не намерих", "Няма ", "Това не мога", "Добре, не", "I couldn't", "There's no", "I can't", "OK, I won't")) \
        or text.endswith(("не е отворено.", "isn't open."))


def _shown(s: State, following: bool = False) -> View:
    a = s.shown
    if (p := problem(a.text)) is not None:
        return _problem(s, p)
    text = ours(a.text)
    n = tools(a.steps)
    if not a.model and not a.need and not a.steps and len(text) <= SHORT and "\n" not in text and not a.more and not following:
        done = text.rstrip(".") in ("Готово", "Done")
        return View("done", pill=True, slot="info" if refused(text) else "check", title=ours(a.ask) if done and a.ask else text,
                    meta=dots("готово" if done and a.ask else "", spent(a.seconds) if a.seconds else ""), acts=[CLOSE], line="")
    v = View("answer", slot="app" if a.win else "wing", win=a.win, title=ours(a.ask) or "Отговор", title_role="label",
             title_color="t2", line="flat", line_args={"seconds": a.seconds, "steps": a.steps, "t0": a.t0},
             acts=[Act("history", icon="history", kind="", tip="История"), MENU, CLOSE], body=[("answer", text)])
    v.meta = dots(a.app if n else "", f"{n} {'стъпка' if n == 1 else 'стъпки'}" if n else "",
                  spent(a.seconds) if a.seconds else "", f"и още {a.more}" if a.more else "")
    if a.run is not None:
        v.tag = run_tag(a.run)
        v.meta = dots(f"Задача от „{a.run['title']}“" if a.run.get("title") else "Задача от друг агент", v.meta)
    if a.need:
        v.name, v.slot, v.tag = "turn", "sun", ("Твой ред е", "", "sunText")
        v.line, v.line_args = "turn", {}
    v.left = [Act("copy", "Копирано" if s.copied else "Копирай", "ghost", "check" if s.copied else "copy")]
    if a.steps:
        v.left.append(Act("steps", "Скрий стъпките" if a.steps_open else "Стъпките", "ghost", "trail"))
    v.left.append(Act("speak", icon="stop" if s.speaking else "speak", kind="",
                      tip="Спри да четеш" if s.speaking else "Прочети на глас"))
    v.right = [pen(), mic()]
    if a.need and a.run is None:
        v.right = [Act("talk", icon="mic", kind="", tip=mic().tip), Act("type", icon="pen", kind="", tip=pen().tip),
                   Act("continue", "Готово, продължи", "warm", tip="Направих моето, ти карай нататък")]
    if a.steps_open:
        v.body.append(("steps", a.steps, a.t0, False))
        v.body.append(("link", "Отвори го в Историята", "history-entry"))
    return v


def _problem(s: State, p) -> View:
    a = s.shown
    acts = [Act(act, text, "primary" if i == 0 else "ghost") for i, (text, act) in enumerate(p.buttons)]
    v = View("problem", slot=p.tone, title=p.title, meta=quoted(ours(a.ask)), acts=[MENU, CLOSE], line="broken",
             line_args={"tone": p.tone}, body=[("text", p.text, "ui", "t2")], right=list(reversed(acts)))
    if s.later and p.until:
        v.body = [("text", f"Ще продължа {when_words(s.later, s.now)}. Остави компютъра включен.", "ui", "t1")]
        v.right = [Act("later-off", "Недей", "ghost")]
    if a.others:
        v.body.append(("text", ours(a.others), "body", "t1"))
    if a.steps:
        v.left = [Act("steps", "Скрий стъпките" if a.steps_open else "Какво стана", "ghost", "trail")]
        if a.steps_open:
            v.body.append(("steps", a.steps, a.t0, False))
    if a.run is not None:
        v.tag = run_tag(a.run)
        v.right = [x for x in v.right if x.id not in ("retry", "later")]
    return v


# ---------------------------------------------------------------- ideas under the empty field
IDEAS = (
    (("github", "gitlab"), ("Обобщи какво се променя тук", "Провери дали минаха тестовете")),
    (("youtube",), ("Обобщи това видео", "потърси в YouTube …")),
    (("gmail", "mail", "thunderbird", "поща", "outlook"), ("Прочети ми най-новите писма", "Напиши отговор на това писмо")),
    (("t3 code", "t3code"), ("Какво прави агентът тук", "Прати му: …")),
    (("dolphin", "nautilus", "finder", "files", "файлове"), ("Подреди тази папка", "Намери последно сваления файл")),
    (("calc", "sheets", "excel", ".xlsx", ".ods"), ("Провери сметките тук", "Обобщи таблицата")),
    (("writer", "docs", "word", "notion", ".pdf", ".docx", "okular"), ("Обобщи този документ", "Намери тук …")),
    (("konsole", "terminal", "ghostty", "kitty", "alacritty"), ("Обясни какво пише в терминала", "Какво значи тази грешка")),
    (("code", "zed", "jetbrains", "pycharm"), ("Обясни какво прави този код", "Какво значи тази грешка")),
    (("viber", "whatsapp", "telegram", "signal", "messenger", "slack", "discord"), ("Обобщи какво пропуснах тук", "Напиши отговор: …")),
    (("zen", "firefox", "chrom", "safari", "brave", "edge", "vivaldi"), ("Обобщи какво пише тук", "Намери в страницата …")),
)
ELSE = ("Какво пише тук", "Посочи къде са настройките")


def ideas(win: dict | None) -> list[str]:
    """Two things worth asking about the window in front."""
    if not win:
        return []
    app = " ".join(str(win.get(k) or "") for k in ("app", "desktopFile")).lower()
    title = str(win.get("title") or "").lower()
    browser = any(w in app for w in IDEAS[-1][0])
    for words, out in IDEAS:
        if any(w in app for w in words) or browser and any(w in title for w in words):
            return list(out)
    return list(ELSE)
