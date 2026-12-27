"""A short memory of past requests, so a fresh conversation doesn't start blank.

Each finished request is one line in history.jsonl: when, what was asked, what
was done (tool calls in brief) and the answer. A new model conversation gets
the last few as a compact block (a couple of thousand characters at most);
everything within a conversation the model already has.
"""
from __future__ import annotations

import json
import threading
import time

from .config import DATA_DIR

FILE = DATA_DIR / "history.jsonl"
KEEP = 300          # lines kept on disk
STEP_TEXT = {"result": 8000, "think": 3000, "say": 3000}   # longest text kept per step kind (else 1000)
_lock = threading.Lock()


def add(request: str, reply: str, actions: list[str], app: str = "", steps: list | None = None,
        level: str = "", seconds: float = 0.0, status: str = "", run: str = "") -> None:
    """One finished request: what was asked, the answer in full, and every step (its thinking,
    what it said, each action, what T3 Code answered) for the history window.

    status: done, need (it waits for the person), stopped, failed ("" = done, as in old entries).
    run: the id of a task another agent handed over (its report is in runs.folder(run))."""
    entry = {"t": time.time(), "ask": request[:4000], "did": actions[:80], "reply": reply[:20000], "app": app}
    if steps:
        entry["steps"] = [dict(st, text=str(st.get("text", ""))[:STEP_TEXT.get(st.get("k"), 1000)])
                          for st in steps[-300:]]
    if level:
        entry["level"] = level
    if seconds:
        entry["secs"] = round(seconds, 1)
    if status and status != "done":
        entry["status"] = status
    if run:
        entry["run"] = run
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


def since(t: float, max_chars: int = 1500) -> str:
    """Requests finished after time t (by the other conversation), one line each."""
    if not t:
        return ""
    lines = []
    for e in recent(10):
        if e.get("t", 0) > t:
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
