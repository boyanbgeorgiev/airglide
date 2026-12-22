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
KEEP = 200          # lines kept on disk
_lock = threading.Lock()


def add(request: str, reply: str, actions: list[str], app: str = "") -> None:
    entry = {"t": time.time(), "ask": request[:400], "did": actions[:12], "reply": reply[:300], "app": app}
    with _lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        try:
            lines = FILE.read_text().splitlines()[-(KEEP - 1):]
        except OSError:
            lines = []
        lines.append(json.dumps(entry, ensure_ascii=False))
        FILE.write_text("\n".join(lines) + "\n")


def clear() -> None:
    """'New conversation': earlier requests are no longer brought up."""
    with _lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with FILE.open("a") as f:
            f.write(json.dumps({"t": time.time(), "clear": True}) + "\n")


def recent(n: int = 8, within: float = 12 * 3600) -> list[dict]:
    try:
        lines = FILE.read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("clear") or time.time() - e.get("t", 0) > within:
            break
        out.append(e)
        if len(out) >= n:
            break
    return list(reversed(out))


def summary(n: int = 8, max_chars: int = 2000) -> str:
    entries = recent(n)
    lines = []
    for e in entries:
        when = time.strftime("%H:%M", time.localtime(e["t"]))
        did = ", ".join(e.get("did") or []) or "nothing on screen"
        line = f"- {when} «{e['ask'][:160]}» → did: {did[:200]} → answered: {e['reply'][:140]}"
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
