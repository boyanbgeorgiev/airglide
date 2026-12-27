"""Errors and limits in plain words: what happened, what still works, and the button that helps.

The parts that do the work answer with fixed sentences ("Лимитът на абонамента е изчерпан
засега: …"). `problem()` recognises them, so the bar and the history can show them as what they
are instead of as an ordinary answer. No Qt here.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

INSTANT = "Дотогава работят командите без Claude: „отвори Gmail“, „нов таб“, „15% от 200“."


@dataclass
class Problem:
    kind: str                     # limit, credit, key, access, login, missing, many, network, mic, crash, other
    title: str
    text: str = ""
    tone: str = "warn"            # warn: a limit or something to set up; bad: it failed
    buttons: list[tuple[str, str]] = field(default_factory=list)      # (label, action), the first is the main one
    until: float = 0.0            # when a limit ends, if it is known
    raw: str = ""                 # the message as it came, for „Копирай“


RETRY = ("Опитай пак", "retry")


def problem(text: str) -> Problem | None:
    """The problem an answer reports, or None for an ordinary answer."""
    t = (text or "").strip().removeprefix("🤖 ")
    low = t.lower()
    p = _problem(t, low)
    if p is not None:
        p.raw = t
    return p


def _after(t: str) -> str:
    return " ".join(t.split(":", 1)[1].split())[:200] if ":" in t else ""


def _problem(t: str, low: str) -> Problem | None:
    if low.startswith("лимитът на абонамента е изчерпан"):
        until = reset_time(t)
        said = _after(t).rstrip(".")
        when = f"Подновява се {when_words(until)}. " if until else f"{said}. " if said else ""      # else what Claude said
        buttons = [(f"Продължи {when_words(until)}", "later")] if until else [RETRY]
        return Problem("limit", "Лимитът ти в Claude свърши", when + INSTANT, "warn",
                       buttons + [("Ползвай API ключ", "settings:think")], until)
    if low.startswith("ключът работи, но в anthropic"):
        return Problem("credit", "Кредитът в Anthropic свърши", "Зареди го и опитай пак. Кратките команди работят и без него.",
                       "warn", [("Отвори Billing", "billing"), RETRY])
    if low.startswith("api ключът не е валиден"):
        return Problem("key", "API ключът не става", "Смени го и опитай пак.", "bad", [("Смени ключа", "settings:think")])
    if low.startswith("ключът няма достъп до този модел"):
        return Problem("access", "Ключът няма достъп до този модел", "Избери друг модел и опитай пак.", "bad",
                       [("Избери модел", "settings:think")])
    if low.startswith("за това ми трябва модел"):
        return Problem("missing", "За това ми трябва Claude", "Влез с абонамента си или добави API ключ. Без него мога: "
                       "„отвори …“, „нов таб“, „превърти надолу“, сметки.", "warn", [("Настрой", "settings:think")])
    if low.startswith("не намирам claude code"):
        return Problem("missing", "Claude Code го няма на този компютър", "Инсталирай го или избери API ключ.", "warn",
                       [("Настрой", "settings:think"), ("Как се инсталира", "install")])
    if low.startswith("claude code не е логнат"):
        return Problem("login", "Не си влязъл в Claude", "Влез веднъж с акаунта си в терминала и опитай пак.", "warn",
                       [("Влез", "login"), RETRY])
    if low.startswith("твърде много заявки"):
        return Problem("many", "Твърде много заявки наведнъж", "Изчакай малко и опитай пак.", "warn", [RETRY])
    if low.startswith("няма връзка с anthropic"):
        return Problem("network", "Няма връзка с Claude", "Провери интернета. Кратките команди работят.", "bad", [RETRY])
    if low.startswith("микрофонът не проработи"):
        return Problem("mic", "Микрофонът не тръгна", _after(t) or "Може да го ползва друга програма.", "bad",
                       [("Провери", "check"), RETRY])
    if low.startswith(("claude code спря неочаквано", "claude code върна грешка", "грешка от модела", "нещо се обърка",
                       "задачата не стана")):
        net = any(w in low for w in ("connection", "network", "getaddrinfo", "timed out", "enotfound", "econn"))
        if net:
            return Problem("network", "Няма връзка с Claude", "Провери интернета. Кратките команди работят.", "bad", [RETRY])
        detail = t.split(".", 1)[1].strip() if low.startswith("claude code спря") and "." in t else _after(t)
        if detail == "Опитай пак.":
            detail = "Claude Code спря по средата."
        title = "Задачата не стана" if low.startswith("задачата") else "Нещо се обърка"
        return Problem("other", title, detail or t[:200], "bad", [RETRY, ("Копирай", "copy")])
    return None


def status_of(reply: str, need: bool = False, stopped: bool = False) -> str:
    """How a request ended, for the history: done, need, stopped, failed."""
    if stopped or (reply or "").strip().removeprefix("🤖 ").startswith(("Спрях.", "Спряно")):
        return "stopped"
    if need:
        return "need"
    return "failed" if problem(reply) else "done"


# ---------------------------------------------------------------- when a limit ends
MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def reset_time(text: str, now: float | None = None) -> float:
    """"resets 6pm", "resets Dec 30, 3:30pm", "limit reached|1735300000" -> when, or 0."""
    now = time.time() if now is None else now
    if m := re.search(r"\|\s*(\d{10})\b", text):
        return float(m.group(1))
    m = re.search(r"reset\w*\s+(?:at\s+|on\s+)?(?:([a-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(?:at\s+)?)?"
                  r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", text, re.I)
    if not m:
        return 0.0
    month, day, hour, minute, half = m.groups()
    h = int(hour) % 12 + (12 if (half or "").lower() == "pm" else 0) if half else int(hour)
    if h > 23 or not half and not minute:
        return 0.0
    lt = list(time.localtime(now))
    lt[3:6] = [h, int(minute or 0), 0]
    lt[8] = -1
    if month and month.lower() in MONTHS:
        lt[1], lt[2] = MONTHS[month.lower()], int(day)
    try:
        t = time.mktime(tuple(lt))
        if t <= now:
            lt[2 if not month else 0] += 1
            t = time.mktime(tuple(lt))
    except (ValueError, OverflowError):
        return 0.0
    return t


DAYS = ("понеделник", "вторник", "сряда", "четвъртък", "петък", "събота", "неделя")
MONTH_NAMES = ("януари", "февруари", "март", "април", "май", "юни", "юли", "август", "септември", "октомври", "ноември",
               "декември")


def when_words(t: float, now: float | None = None) -> str:
    """"в 18:00", "утре в 9:00", "на 30 декември в 15:30"."""
    now = time.time() if now is None else now
    a = time.localtime(t)
    clock = f"в {a.tm_hour}:{a.tm_min:02d}"
    d = day_diff(t, now)
    return clock if d == 0 else f"утре {clock}" if d == 1 else f"на {a.tm_mday} {MONTH_NAMES[a.tm_mon - 1]} {clock}"


def day_diff(t: float, now: float) -> int:
    """How many calendar days t is after now (negative: before)."""
    a, b = time.localtime(t), time.localtime(now)
    noon = lambda x: time.mktime((x.tm_year, x.tm_mon, x.tm_mday, 12, 0, 0, 0, 0, -1))
    return round((noon(a) - noon(b)) / 86400)


def day_name(t: float, now: float | None = None) -> str:
    """"Днес", "Вчера", "Четвъртък, 24 декември"."""
    now = time.time() if now is None else now
    a, d = time.localtime(t), day_diff(t, now)
    date = f"{a.tm_mday} {MONTH_NAMES[a.tm_mon - 1]}"
    if a.tm_year != time.localtime(now).tm_year:
        date += f" {a.tm_year}"
    return {0: "Днес", -1: "Вчера"}.get(d) or f"{DAYS[a.tm_wday].capitalize()}, {date}"


def ago(t: float, now: float | None = None) -> str:
    """A short time for a list: "10:44", "вчера", "24 дек"."""
    now = time.time() if now is None else now
    a, d = time.localtime(t), day_diff(t, now)
    if d == 0:
        return f"{a.tm_hour}:{a.tm_min:02d}"
    return "вчера" if d == -1 else f"{a.tm_mday} {MONTH_NAMES[a.tm_mon - 1][:3]}"
