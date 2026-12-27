"""Everyday requests that need no model, in Bulgarian and English.

parse() turns a request into a Plan (a list of steps plus a reply), or returns
None when the request needs a model.
"""
from __future__ import annotations

import ast
import datetime as dt
import operator
import re
import sys
from dataclasses import dataclass, field
from urllib.parse import quote_plus

MAC = sys.platform == "darwin"


@dataclass
class Step:
    do: str                 # open, switch, key, scroll, type, window, run, wait_app, url, click_name
    arg: str = ""
    risky: bool = False
    extra: dict = field(default_factory=dict)


@dataclass
class Plan:
    steps: list[Step]
    reply: str = ""
    needs_target: bool = False   # acts on the app in front


def is_bg(text: str) -> bool:
    return bool(re.search(r"[а-яА-Я]", text))


def _clean(text: str) -> str:
    t = text.strip().lower()
    t = re.sub(r"^(хей|ей|hey|ok|окей)?\s*(airglide|еърглайд|ейрглайд)[,!]?\s*", "", t)
    t = re.sub(r"^(please|моля те|моля)\s*,?\s*", "", t)
    t = re.sub(r"\s*,?\s*(please|моля те|моля)$", "", t)
    t = t.strip(" .!?…")
    return re.sub(r"\s+", " ", t)


# phrase -> (combo, risky, reply_en, reply_bg)
SHORTCUTS: list[tuple[list[str], str, bool, str, str]] = [
    (["new tab", "open a new tab", "open new tab", "нов таб", "нов раздел", "отвори нов таб",
      "отвори нов раздел", "отвори нов tab"], "ctrl+t", False, "New tab.", "Нов таб."),
    (["close tab", "close this tab", "close the tab", "затвори таба", "затвори раздела",
      "затвори този таб", "затвори този раздел", "затвори tab-а"], "ctrl+w", True, "Closed the tab.", "Затворих таба."),
    (["reopen tab", "reopen closed tab", "reopen the tab", "върни таба", "отвори пак таба",
      "отвори затворения таб", "върни затворения таб"], "ctrl+shift+t", False, "Reopened it.", "Върнах го."),
    (["next tab", "следващ таб", "следващия таб", "следващ раздел"], "ctrl+tab", False, "Next tab.", "Следващ таб."),
    (["previous tab", "last tab", "предишен таб", "предишния таб", "предишен раздел"], "ctrl+shift+tab",
     False, "Previous tab.", "Предишен таб."),
    (["new window", "нов прозорец"], "ctrl+n", False, "New window.", "Нов прозорец."),
    (["reload", "refresh", "reload the page", "refresh the page", "reload page", "презареди",
      "опресни", "обнови страницата", "презареди страницата", "рефрешни"], "f5", False, "Reloaded.", "Презаредих."),
    (["go back", "back", "назад", "върни се назад", "върни назад"], "alt+left", False, "Back.", "Назад."),
    (["go forward", "forward", "напред"], "alt+right", False, "Forward.", "Напред."),
    (["page down", "страница надолу"], "page_down", False, "", ""),
    (["page up", "страница нагоре"], "page_up", False, "", ""),
    (["go to top", "scroll to top", "top of the page", "to the top", "най-горе", "в началото",
      "отиди най-горе", "качи се най-горе"], "ctrl+home", False, "", ""),
    (["go to bottom", "scroll to bottom", "bottom of the page", "to the bottom", "най-долу",
      "в края", "отиди най-долу", "слез най-долу"], "ctrl+end", False, "", ""),
    (["copy", "copy that", "копирай", "копирай това"], "ctrl+c", False, "Copied.", "Копирах."),
    (["paste", "paste it", "постави", "пейстни", "залепи"], "ctrl+v", False, "Pasted.", "Поставих."),
    (["cut", "изрежи"], "ctrl+x", False, "Cut.", "Изрязах."),
    (["undo", "отмени", "върни", "undo that"], "ctrl+z", False, "Undone.", "Отмених."),
    (["redo", "повтори"], "ctrl+shift+z", False, "Redone.", "Повторих."),
    (["select all", "избери всичко", "маркирай всичко", "селектирай всичко"], "ctrl+a", False, "", ""),
    (["save", "save it", "save this", "запази", "запиши", "запази го"], "ctrl+s", False, "Saved.", "Запазих."),
    (["find", "search the page", "find on page", "търси в страницата", "намери в страницата"], "ctrl+f", False, "", ""),
    (["zoom in", "увеличи", "приближи"], "ctrl+equal", False, "", ""),
    (["zoom out", "намали", "отдалечи"], "ctrl+minus", False, "", ""),
    (["reset zoom", "actual size", "нормален размер"], "ctrl+0", False, "", ""),
    (["full screen", "fullscreen", "цял екран"], "f11", False, "", ""),
    (["volume up", "louder", "turn it up", "усили", "по-силно", "усили звука"], "audioraisevolume", False, "", ""),
    (["volume down", "quieter", "turn it down", "намали звука", "по-тихо"], "audiolowervolume", False, "", ""),
    (["mute", "unmute", "спри звука", "без звук", "мют"], "audiomute", False, "", ""),
    (["play", "pause", "play pause", "пусни музиката", "спри музиката", "пауза"], "audioplay", False, "", ""),
    (["next song", "next track", "skip", "следваща песен", "следващата песен"], "audionext", False, "", ""),
    (["previous song", "previous track", "предишна песен", "предишната песен"], "audioprev", False, "", ""),
    (["switch window", "превключи прозореца", "смени прозореца"], "alt+tab", False, "", ""),
]
SHORTCUT_INDEX = {p: s for s in SHORTCUTS for p in s[0]}

SCROLLS = {
    "scroll down": "down", "scroll": "down", "превърти надолу": "down", "скролни надолу": "down",
    "скролни": "down", "надолу": "down", "down": "down", "scroll down a bit": "down",
    "scroll up": "up", "превърти нагоре": "up", "скролни нагоре": "up", "нагоре": "up", "up": "up",
    "scroll left": "left", "scroll right": "right",
    "още надолу": "down", "по-надолу": "down", "малко надолу": "down", "скролни малко надолу": "down",
    "скролни още": "down", "скролни още надолу": "down", "скрол надолу": "down", "превърти": "down",
    "слез надолу": "down", "още малко надолу": "down", "scroll more": "down", "more": "down",
    "още нагоре": "up", "по-нагоре": "up", "малко нагоре": "up", "скролни малко нагоре": "up",
    "скролни още нагоре": "up", "скрол нагоре": "up", "качи се нагоре": "up", "още малко нагоре": "up",
}

# Sites they open by name: "отвори gmail" opens it in Zen without asking the model.
SITES = {
    "gmail": "mail.google.com", "джимейл": "mail.google.com", "пощата": "mail.google.com",
    "имейла": "mail.google.com", "имейлите": "mail.google.com", "mail": "mail.google.com",
    "youtube": "youtube.com", "ютуб": "youtube.com", "github": "github.com", "гитхъб": "github.com",
    "google play console": "play.google.com/console", "play console": "play.google.com/console",
    "плей конзолата": "play.google.com/console", "google play": "play.google.com/console",
    "гугъл плей": "play.google.com/console",
    "app store connect": "appstoreconnect.apple.com", "апстор конект": "appstoreconnect.apple.com",
    "chatgpt": "chatgpt.com", "чатджипити": "chatgpt.com", "чат джипити": "chatgpt.com",
    "calendar": "calendar.google.com", "календара": "calendar.google.com", "google calendar": "calendar.google.com",
    "google drive": "drive.google.com", "drive": "drive.google.com", "драйва": "drive.google.com",
    "stampr": "stampr.eu", "стампър": "stampr.eu", "стампр": "stampr.eu",
    "facebook": "facebook.com", "фейсбук": "facebook.com", "instagram": "instagram.com",
    "инстаграм": "instagram.com", "linkedin": "linkedin.com", "линкедин": "linkedin.com",
    "google maps": "maps.google.com", "maps": "maps.google.com", "картата": "maps.google.com",
    "translate": "translate.google.com", "преводача": "translate.google.com",
    "google translate": "translate.google.com", "claude": "claude.ai", "клод": "claude.ai",
    "cloudflare": "dash.cloudflare.com", "клаудфлеър": "dash.cloudflare.com",
}

ORDINALS = {"първия": 1, "първият": 1, "първи": 1, "втория": 2, "вторият": 2, "втори": 2, "третия": 3,
            "третият": 3, "трети": 3, "четвъртия": 4, "четвърти": 4, "петия": 5, "пети": 5, "шестия": 6,
            "шести": 6, "седмия": 7, "седми": 7, "осмия": 8, "осми": 8, "first": 1, "second": 2,
            "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
            "последния": 9, "последният": 9, "last": 9}
TAB_RE = re.compile(r"^(?:отиди на |отиди в |go to |switch to |open |отвори |покажи )?(?:the )?"
                    r"(?:(?P<ord>\w+) (?:таб|раздел|tab)|(?:таб|раздел|tab) (?:номер |number )?(?P<num>[1-9]))$")
SEARCH_RE = re.compile(r"^(?:потърси|търси|гугълни|намери в гугъл|намери в google|search for|search|google)"
                       r"\s+(?:в гугъл |в google |in google |for |за )?(.+)$")
YOUTUBE_RE = re.compile(r"^(?:потърси|търси|пусни|search for|search|play)\s+(?:в |in |на )(?:youtube|ютуб)\s+(.+)$"
                        r"|^(?:потърси|търси|search)\s+(.+?)\s+(?:в|in|на) (?:youtube|ютуб)$")
ENTER_RE = re.compile(r"^(?:влез в|влез на|go to)\s+(.+)$")
CLICK_RE = re.compile(r"^(?:кликни|цъкни|клик|натисни|избери|click|click on|tap|press|select)\s+"
                      r"(?:на |върху |бутона |линка |таба |button |link |on |the )*[\"„“']?(.+?)[\"“”']?$")

WINDOW_ACTIONS = {
    "close window": ("close", True), "close this window": ("close", True), "close the window": ("close", True),
    "затвори прозореца": ("close", True), "затвори този прозорец": ("close", True),
    "minimize": ("minimize", False), "minimize window": ("minimize", False), "minimize this": ("minimize", False),
    "минимизирай": ("minimize", False), "скрий прозореца": ("minimize", False), "минимизирай прозореца": ("minimize", False),
    "maximize": ("maximize", False), "maximize window": ("maximize", False), "максимизирай": ("maximize", False),
    "уголеми прозореца": ("maximize", False),
}

KEY_WORDS = {
    "enter": "return", "return": "return", "ентър": "return", "интер": "return",
    "escape": "escape", "esc": "escape", "ескейп": "escape", "tab": "tab", "таб": "tab",
    "space": "space", "спейс": "space", "интервал": "space", "backspace": "backspace",
    "бекспейс": "backspace", "delete": "delete", "делийт": "delete", "изтрий": "delete",
    "up": "up", "нагоре": "up", "down": "down", "надолу": "down", "left": "left", "наляво": "left",
    "ляво": "left", "right": "right", "надясно": "right", "дясно": "right", "home": "home", "end": "end",
    "plus": "kp_add", "плюс": "kp_add", "minus": "kp_subtract", "минус": "kp_subtract",
    "equals": "return", "равно": "return",
}
RISKY_KEYS = {"delete", "ctrl+w", "ctrl+q", "alt+f4", "ctrl+shift+w", "shift+delete",
              "ctrl+return", "ctrl+enter", "ctrl+shift+delete"}

OPEN_RE = re.compile(r"^(?:can you |could you )?(?:open|launch|start|run|отвори|пусни|стартирай|включи|отвори ми|пусни ми)\s+(?:the |up |a |ми )?(.+)$")
SWITCH_RE = re.compile(r"^(?:switch to|go to|focus|bring up|show me|превключи на|превключи към|превключи в|отиди на|отиди в|отиди към|покажи ми|покажи|върни ме в|върни ме на)\s+(?:the )?(.+)$")
PRESS_RE = re.compile(r"^(?:press|hit|tap|натисни|натисни бутона|цъкни)\s+(.+)$")
TYPE_RE = re.compile(r"^(?:type|write|напиши|въведи|пиши)\s*[:\-]?\s+(.+)$", re.S)
CALC_RE = re.compile(r"^(?:open |отвори )?(?:the )?(?:calculator|калкулатор|калкулатора)\s+(?:and|и)\s+(.+)$")

NUM_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "нула": 0, "едно": 1, "един": 1, "една": 1, "две": 2,
    "два": 2, "три": 3, "четири": 4, "пет": 5, "шест": 6, "седем": 7, "осем": 8, "девет": 9, "десет": 10,
}
OPS = [
    (r"\b(?:multiplied by|times|умножено по|по)\b|[x×*]", "*"),
    (r"\b(?:divided by|over|делено на|делено)\b|[÷/]", "/"),
    (r"\b(?:plus|плюс|and|и)\b|\+", "+"),
    (r"\b(?:minus|минус)\b|[-−]", "-"),
    (r"\b(?:to the power of|на степен)\b|\^", "**"),
]
MATH_RE = re.compile(r"^(?:what is|what's|how much is|calculate|compute|колко е|колко прави|колко правят|пресметни|сметни|изчисли)\s+(.+)$")


def _to_expr(text: str) -> str | None:
    t = " " + text.lower().replace(",", ".") + " "
    for w, n in NUM_WORDS.items():
        t = re.sub(rf"\b{w}\b", str(n), t)
    t = re.sub(r"\b(the|на квадрат)\b", lambda m: "**2" if m.group(1) == "на квадрат" else "", t)
    t = re.sub(r"(\d+(?:\.\d+)?)\s*(?:percent of|процента от|% от|% of)\s*(\d+(?:\.\d+)?)", r"(\1/100*\2)", t)
    for pat, op in OPS:
        t = re.sub(pat, f" {op} ", t)
    t = t.strip(" ?=")
    if not re.fullmatch(r"[\d\s.+\-*/()]+", t) or not re.search(r"\d", t):
        return None
    if not re.search(r"[+\-*/]", t):
        return None
    return re.sub(r"\s+", "", t)


_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow}


def safe_eval(expr: str) -> float:
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            v = ev(n.operand)
            return -v if isinstance(n.op, ast.USub) else v
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow) and abs(b) > 100:
                raise ValueError("too big")
            return _BIN[type(n.op)](a, b)
        raise ValueError("unsupported")
    return ev(ast.parse(expr, mode="eval"))


def fmt_num(v: float) -> str:
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, float):
        return f"{v:.10g}"
    return f"{v:,}".replace(",", " ")


def pretty(expr: str) -> str:
    e = expr.replace("**", "^")
    e = re.sub(r"\((\d+(?:\.\d+)?)/100\*(\d+(?:\.\d+)?)\)", r"\1% of \2", e)
    return e.replace("*", " × ").replace("/", " ÷ ").replace("+", " + ").replace("-", " − ")


def worked_out(expr: str, value: str, bg: bool) -> str:
    """The sum and its result, written the way the language writes numbers."""
    text = f"{pretty(expr)} = {value}"
    return re.sub(r"(?<=\d)\.(?=\d)", ",", text).replace("% of ", "% от ") if bg else text


def _calc_keys(expr: str) -> list[str]:
    # Digits from the main row (keypad digits turn into arrows when Num Lock is off);
    # operators from the keypad, which no keyboard layout remaps.
    keys = []
    for ch in expr:
        keys.append({"+": "kp_add", "-": "kp_subtract", "*": "kp_multiply", "/": "kp_divide",
                     ".": "kp_decimal"}.get(ch, ch if ch.isdigit() else ""))
    return [k for k in keys if k] + ["kp_enter"]


def _single(t: str, bg: bool) -> Plan | None:
    if t in SHORTCUT_INDEX:
        _, combo, risky, en, bgr = SHORTCUT_INDEX[t]
        return Plan([Step("key", combo, risky=risky)], bgr if bg else en, needs_target=True)
    if t in SCROLLS:
        return Plan([Step("scroll", SCROLLS[t])], "", needs_target=True)
    if t in WINDOW_ACTIONS:
        action, risky = WINDOW_ACTIONS[t]
        return Plan([Step("window", action, risky=risky)], "", needs_target=True)
    if t in ("what time is it", "what's the time", "колко е часът", "колко е часа", "час"):
        now = dt.datetime.now()
        return Plan([], (f"Часът е {now:%H:%M}." if bg else f"It's {now:%H:%M}."))
    if t in ("what's the date", "what day is it", "what is the date", "коя дата сме", "кой ден сме",
             "коя дата е днес", "какъв ден е днес"):
        now = dt.datetime.now()
        days_bg = ["понеделник", "вторник", "сряда", "четвъртък", "петък", "събота", "неделя"]
        return Plan([], (f"Днес е {days_bg[now.weekday()]}, {now:%d.%m.%Y}." if bg
                         else f"Today is {now:%A, %d %B %Y}."))
    if t in ("take a screenshot", "screenshot", "направи скрийншот", "снимай екрана", "снимка на екрана"):
        return Plan([Step("key", "cmd+shift+3") if MAC else Step("run", "spectacle")], "")
    if t in ("lock the screen", "lock screen", "lock", "заключи екрана", "заключи"):
        return Plan([Step("key", "ctrl+cmd+q") if MAC else Step("run", "loginctl lock-session")], "")

    m = CALC_RE.match(t)
    if m:
        rest = re.sub(r"^(?:add|събери|сумирай)\s+", "", m.group(1))
        rest = re.sub(r"^(?:multiply|умножи)\s+(.+?)\s+(?:and|by|и|по)\s+(.+)$", r"\1 по \2", rest)
        rest = re.sub(r"^(?:subtract|извади)\s+(.+?)\s+(?:from|от)\s+(.+)$", r"\2 минус \1", rest)
        expr = _to_expr(rest)
        if expr:
            value = fmt_num(safe_eval(expr))
            return Plan([Step("open", "калкулатор"), Step("wait_app", "калкулатор"),
                         Step("key", "escape"), *[Step("key", k) for k in _calc_keys(expr)]],
                        worked_out(expr, value, bg))
    m = MATH_RE.match(t)
    expr = _to_expr(m.group(1)) if m else _to_expr(t)
    if expr:
        try:
            value = fmt_num(safe_eval(expr))
        except (ValueError, ZeroDivisionError, SyntaxError):
            return Plan([], "Това не мога да го сметна." if bg else "I can't work that out.")
        return Plan([], worked_out(expr, value, bg))

    m = PRESS_RE.match(t)
    if m:
        what = m.group(1).strip()
        combos = []
        for part in re.split(r"\s*(?:,|\bthen\b|\bи\b|\band\b|\bслед това\b)\s*", what):
            part = part.strip()
            if not part:
                continue
            if part in KEY_WORDS:
                combos.append(KEY_WORDS[part])
            elif re.fullmatch(r"\d+", part):
                combos += list(part)
            elif re.fullmatch(r"[a-z0-9]", part):
                combos.append(part)
            elif re.fullmatch(r"(ctrl|control|alt|shift|super|meta)(\+[\w]+)+", part):
                combos.append(part)
            elif part in NUM_WORDS:
                combos.append(str(NUM_WORDS[part]))
            else:
                combos = []   # not keys: maybe a button by name ("натисни Изпрати")
                break
        if combos:
            return Plan([Step("key", c, risky=c in RISKY_KEYS) for c in combos], "", needs_target=True)

    m = TAB_RE.match(t)
    if m:
        n = int(m.group("num")) if m.group("num") else ORDINALS.get(m.group("ord") or "")
        if n:
            return Plan([Step("key", f"alt+{n}")], "", needs_target=True)   # Zen/Firefox on Linux: Alt+N
    m = YOUTUBE_RE.match(t)
    if m:
        q = (m.group(1) or m.group(2)).strip()
        return Plan([Step("url", "https://www.youtube.com/results?search_query=" + quote_plus(q))], "")
    m = SEARCH_RE.match(t)
    if m and not m.group(1).startswith(("в страницата", "on the page", "in the page")) \
            and not re.search(r"\s(?:в|във|на|in|on)\s+\S+$", m.group(1)):   # "потърси Иван във Viber": not the web
        return Plan([Step("url", "https://www.google.com/search?q=" + quote_plus(m.group(1).strip()))], "")
    m = CLICK_RE.match(t)
    if m and m.group(1).strip() and len(m.group(1)) <= 60:
        return Plan([Step("click_name", m.group(1).strip())], "", needs_target=True)
    m = TYPE_RE.match(t)
    if m:
        return Plan([Step("type", m.group(1))], "", needs_target=True)

    m = OPEN_RE.match(t) or SWITCH_RE.match(t) or ENTER_RE.match(t)
    site = re.sub(r"^(?:сайта на |сайта |страницата на |the site |website )", "", m.group(1)) if m else ""
    site = re.sub(r"\s+(?:в|in) (?:zen|браузъра|the browser)$", "", site)
    if site in SITES:
        return Plan([Step("url", SITES[site])], "")
    m = SWITCH_RE.match(t)
    if m and m.group(1) not in ("top", "bottom"):
        return Plan([Step("switch", m.group(1))], "")
    m = OPEN_RE.match(t)
    if m:
        name = m.group(1)
        if name in SHORTCUT_INDEX or "tab" in name or "таб" in name:
            return None
        return Plan([Step("open", name)], "")
    return None


SPLIT_RE = re.compile(r"\s*(?:,\s*(?:and|и)?\s*|\s+and then\s+|\s+then\s+|\s+след това\s+|\s+после\s+|\s+and\s+|\s+и\s+)\s*")


def parse(text: str, can_open=None) -> Plan | None:
    """can_open(name) -> bool lets 'open X and Y' check that X and Y are apps."""
    bg = is_bg(text)
    t = _clean(text)
    if not t:
        return None
    original = text.strip()
    # Typing keeps the person's original casing.
    m = TYPE_RE.match(t)
    if m:
        m2 = TYPE_RE.match(original.lower())
        start = m2.start(1) if m2 else len(original) - len(m.group(1))
        return Plan([Step("type", original[start:].strip())], "", needs_target=True)
    plan = _single(t, bg)
    if plan and not (len(plan.steps) == 1 and plan.steps[0].do == "open" and SPLIT_RE.search(t)):
        if plan.steps and plan.steps[0].do in ("open", "switch") and can_open and not can_open(plan.steps[0].arg):
            return None
        return plan
    parts = [p for p in SPLIT_RE.split(t) if p]
    if len(parts) < 2:
        if plan and can_open and plan.steps and plan.steps[0].do in ("open", "switch"):
            return plan if can_open(plan.steps[0].arg) else None
        return plan
    # "open zen and viber": the verb carries over to bare names.
    steps, replies, verb = [], [], None
    for p in parts:
        sub = _single(p, bg)
        if sub is None and verb:
            sub = _single(f"{verb} {p}", bg)
        if sub is None:
            return None
        if sub.steps and sub.steps[0].do in ("open", "switch"):
            verb = "отвори" if sub.steps[0].do == "open" else "switch to"
            if can_open and not can_open(sub.steps[0].arg):
                return None
        steps += sub.steps
        if sub.reply:
            replies.append(sub.reply)
    return Plan(steps, " ".join(replies), needs_target=any(s.do in ("key", "scroll", "type", "window") for s in steps))
