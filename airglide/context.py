"""What is going on on the laptop, for the model: T3 Code projects and threads,
recently used files, the state of the projects' git repositories.

Everything is read on demand (the laptop_context tool) and kept short, so a
request only pays for it when the model needs it. T3 Code's state is read from
its local database, read-only; new work is handed to T3 Code through its own
`t3` command, which queues a message for a busy thread instead of interrupting.
"""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

T3_HOME = Path(os.environ.get("T3CODE_HOME", Path.home() / ".t3"))
T3_DB = T3_HOME / "userdata" / "statev2.sqlite"
T3_CLI = T3_HOME / "bin" / "t3"
RECENT_XBEL = Path.home() / ".local/share/recently-used.xbel"


def _ago(iso: str) -> str:
    try:
        t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return ""
    s = (datetime.now(timezone.utc) - t).total_seconds()
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    return f"{int(s // 86400)} d ago"


def _db():
    # Read-only and quick to give up: T3 Code owns this database.
    return sqlite3.connect(f"file:{T3_DB}?mode=ro", uri=True, timeout=1.0)


def t3_projects() -> list[dict]:
    if not T3_DB.exists():
        return []
    with _db() as c:
        rows = c.execute("select project_id, title, workspace_root from projection_projects "
                         "where deleted_at is null and archived_at is null").fetchall()
    return [{"id": i, "title": t, "path": p} for i, t, p in rows if t != "No project"]


def t3_threads(limit: int = 8, within_days: float = 3) -> list[dict]:
    if not T3_DB.exists():
        return []
    since = datetime.fromtimestamp(time.time() - within_days * 86400, timezone.utc).isoformat()
    with _db() as c:
        rows = c.execute("""
            select t.thread_id, t.title, coalesce(p.title, ''), t.updated_at,
                   (select r.status from orchestration_v2_projection_runs r
                     where r.thread_id = t.thread_id order by r.requested_at desc limit 1)
            from orchestration_v2_projection_threads t
            left join projection_projects p on p.project_id = t.project_id
            where t.deleted_at is null and t.archived_at is null and t.updated_at > ?
            order by t.updated_at desc limit ?""", (since, limit)).fetchall()
    return [{"id": i, "title": t, "project": p, "updated": _ago(u), "status": st or ""}
            for i, t, p, u, st in rows]


def recent_files(limit: int = 8) -> list[str]:
    """From the desktop's recently-used list (what Dolphin, Kate, browsers... opened)."""
    try:
        xml = RECENT_XBEL.read_text(errors="replace")
    except OSError:
        return []
    items = re.findall(r'<bookmark href="([^"]+)"[^>]*modified="([^"]+)"', xml)
    items.sort(key=lambda x: x[1], reverse=True)
    out = []
    for href, _ in items:
        if href.startswith("file://"):
            path = urllib.parse.unquote(href[7:])
            if path not in out:
                out.append(path)
        if len(out) >= limit:
            break
    return out


def git_state(path: str) -> str:
    if not shutil.which("git") or not Path(path, ".git").exists():
        return ""
    def git(*args):
        return subprocess.run(["git", "-C", path, *args], capture_output=True, text=True,
                              timeout=3).stdout.strip()
    try:
        branch = git("rev-parse", "--abbrev-ref", "HEAD")
        changed = len([ln for ln in git("status", "--porcelain").splitlines() if ln.strip()])
        last = git("log", "-1", "--format=%s (%cr)")
    except (subprocess.SubprocessError, OSError):
        return ""
    return f"branch {branch}, {changed} changed files, last commit: {last}"


T3_APPS = ("t3code", "t3 code", "com.t3tools")


def t3_window_title(windows: list[dict] | None = None) -> str:
    """The title of the T3 Code window: "<project> / <thread title>" ('' if it is not open)."""
    if windows is None:
        try:
            from . import kwin
            windows = kwin.windows()
        except Exception:
            return ""
    for w in windows:
        if any(a in (w.get("app") or "").lower() for a in T3_APPS):
            return w.get("title") or ""
    return ""


def t3_current(windows: list[dict] | None = None) -> dict | None:
    """The thread open in the T3 Code window now: what "this chat" means."""
    title = t3_window_title(windows)
    if " / " not in title:
        return None
    project, thread = title.split(" / ", 1)
    want = thread.strip().lower()
    try:
        threads = t3_threads(limit=40, within_days=60)
    except sqlite3.Error:
        return None
    same = [t for t in threads if t["title"].strip().lower() == want]
    in_project = [t for t in same if (t["project"] or "No project").lower() == project.strip().lower()]
    return (in_project or same or [None])[0]


def snapshot(windows: list[dict] | None = None) -> str:
    """A compact text picture of the laptop: about 1-2k characters."""
    lines = []
    if windows:
        lines.append("Open windows: " + "; ".join(
            f"{w.get('app') or '?'}: {w.get('title', '')[:60]}" for w in windows[:12]))
    try:
        threads = t3_threads()
        projects = t3_projects()
    except sqlite3.Error:
        threads, projects = [], []
    cur = t3_current(windows) if windows is not None else None
    if cur:
        lines.append(f"Open in T3 Code now (\"this chat\"): «{cur['title']}» in {cur['project'] or '?'}, "
                     f"{cur['status'] or 'idle'} [id {cur['id']}] — pass thread 'current' for it.")
    if projects:
        lines.append("T3 Code projects (coding agent app): " + "; ".join(
            f"{p['title']} ({p['path']}" + (f", {g}" if (g := git_state(p["path"])) else "") + ")"
            for p in projects[:8]))
    if threads:
        lines.append("Recent T3 Code threads: " + "; ".join(
            f"«{t['title']}» in {t['project'] or '?'}, {t['status'] or 'idle'}, {t['updated']} [id {t['id'][-8:]}]"
            for t in threads))
    files = recent_files()
    if files:
        lines.append("Recently used files: " + "; ".join(files))
    return "\n".join(lines) or "Nothing known."


def vocabulary() -> str:
    """Names to help speech recognition spell things right."""
    try:
        names = [p["title"] for p in t3_projects()]
    except sqlite3.Error:
        names = []
    return ", ".join(["T3 Code", "Airglide", "Claude", "Zen", "Viber"] + names)


def _find_project(name: str) -> dict | None:
    want = name.strip().lower()
    projects = t3_projects()
    for p in projects:
        if p["title"].lower() == want or p["path"].rstrip("/").lower() == want.rstrip("/"):
            return p
    return next((p for p in projects if want in p["title"].lower()), None)


def _find_thread(ref: str) -> dict | None:
    want = ref.strip().lower()
    threads = t3_threads(limit=30, within_days=30)
    return next((t for t in threads if want == t["title"].lower() or (len(want) >= 6 and want in t["id"].lower())), None) or \
        next((t for t in threads if want in t["title"].lower()), None)


UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# thread id -> its latest run id before Airglide sent it something (to know when that is done)
_sent: dict[str, str | None] = {}


def t3_show(thread_id: str, messages: int = 12) -> dict:
    """A thread's state and latest messages, from the t3 CLI (the supported way to read it)."""
    import json
    r = subprocess.run([str(T3_CLI), "thread", "show", "--json", "--messages", str(messages), thread_id],
                       capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300] or "t3 thread show failed")
    return json.loads(r.stdout)


CURRENT = {"", "current", "this", "open", "this chat", "the open one", "текущия", "текущата", "този",
           "тази", "отворения", "отворената", "този чат"}


def _resolve_thread(ref: str) -> tuple[str, str]:
    """A thread id and title from an id, a title, or 'current' (the one open in T3 Code)."""
    ref = (ref or "").strip()
    m = UUID.search(ref.lower())
    if m:
        return m.group(0), ""
    if ref.lower() in CURRENT:
        cur = t3_current()
        if not cur:
            raise RuntimeError("No thread is open in the T3 Code window now; name the thread "
                               "(laptop_context lists them).")
        return cur["id"], cur["title"]
    t = _find_thread(ref)
    if not t:
        raise RuntimeError(f"No recent T3 Code thread matches {ref!r}")
    return t["id"], t["title"]


def t3_read(ref: str, messages: int = 12) -> str:
    """A thread's state and its latest messages, as text for the model."""
    tid, title = _resolve_thread(ref)
    d = t3_show(tid, max(1, min(int(messages or 12), 40)))
    th = d.get("thread") or {}
    title = th.get("title") or title or tid[-8:]
    status = th.get("status") or "idle"
    if th.get("pendingRequestCount"):
        status += ", waiting for the person's answer or approval"
    out = [f"T3 Code thread «{title}» (id {tid}), status: {status}."]
    for m in d.get("messages") or []:
        text = (m.get("text") or "").strip()
        if text:
            who = "Agent" if m.get("role") == "assistant" else "Person"
            out.append(f"--- {who}:\n{text[-6000:]}")
    text = "\n".join(out)
    return text if len(text) <= 24000 else "…" + text[-24000:]


def _latest_run(thread_id: str) -> str | None:
    try:
        return t3_show(thread_id, 0)["thread"].get("latestRunId")
    except Exception:
        return None


def app_link(web_link: str) -> str | None:
    """https://app.t3.codes/threads/<env>/<thread> -> t3code://threads/<env>/<thread>, the link the
    desktop app opens (it shows that thread and comes to the front)."""
    m = re.match(r"https://app\.t3\.codes/threads/([^/?#]+)/([^/?#]+)", web_link or "")
    return f"t3code://threads/{m.group(1)}/{m.group(2)}" if m else None


def t3_open(ref: str) -> str:
    """Show a thread in the T3 Code desktop app, so the person can watch it work."""
    tid, _ = _resolve_thread(ref)
    th = t3_show(tid, 0).get("thread") or {}
    url = app_link(th.get("link") or "")
    if not url:
        raise RuntimeError("This thread has no link to open")
    subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    return th.get("title") or tid[-8:]


def t3_wait(ref: str, timeout: float = 3600, poll: float = 4.0, should_stop=None, on_wait=None) -> str:
    """Wait until a thread has finished the work Airglide gave it; return the agent's answer.

    Done = not running, no active run, and (if Airglide sent it something) a newer run than the
    one before that. Returns early if the agent asks for input/approval, if should_stop() says so,
    or after timeout (then the model can call again).
    """
    tid, title = _resolve_thread(ref)
    prev = _sent.get(tid, "")
    began = time.time()
    while True:
        d = t3_show(tid)
        th = d.get("thread") or {}
        title = th.get("title") or title or tid[-8:]
        status = th.get("status") or ""
        running = status == "running" or bool(th.get("activeRunId"))
        latest = th.get("latestRunId")
        new_run = prev == "" or latest != prev
        msgs = [m for m in d.get("messages") or [] if m.get("role") == "assistant" and (m.get("text") or "").strip()]
        if th.get("pendingRequestCount"):
            last = msgs[-1]["text"] if msgs else ""
            return (f"T3 Code thread «{title}» (id {tid}) is waiting for an answer or approval from the person "
                    f"and is paused. Its last message:\n{last[-4000:]}")
        if not running and (new_run or time.time() - began > 45):
            mine = [m["text"] for m in msgs if latest and m.get("runId") == latest] or [m["text"] for m in msgs[-1:]]
            answer = "\n\n".join(mine).strip() or "(no text answer)"
            bg = th.get("pendingBackgroundTasks") or []
            note = f" It still has {len(bg)} background task(s), so it may post more later." if bg else ""
            _sent.pop(tid, None)
            return (f"T3 Code thread «{title}» (id {tid}) has finished (status: {status or 'idle'}).{note} "
                    f"The agent's answer:\n{answer[-8000:]}")
        if should_stop and should_stop():
            return (f"Stopped waiting: the person said something new. T3 Code thread «{title}» (id {tid}) "
                    "is still working; call t3_wait again when you need its result.")
        if time.time() - began > timeout:
            return (f"T3 Code thread «{title}» (id {tid}) is still working after {int(timeout / 60)} min. "
                    "Call t3_wait again to keep waiting.")
        if on_wait:
            on_wait(title, time.time() - began, msgs[-1]["text"] if msgs and running else "")
        time.sleep(poll)


def t3_start(project: str, message: str) -> str:
    """Start a new T3 Code thread in a project (by name) with a task. Returns a short result."""
    if not T3_CLI.exists():
        raise RuntimeError("T3 Code's t3 command is not installed")
    p = _find_project(project)
    if not p:
        names = ", ".join(x["title"] for x in t3_projects())
        raise RuntimeError(f"No T3 Code project called {project!r}. Projects: {names}")
    r = subprocess.run([str(T3_CLI), "thread", "start", p["id"], "-"], input=message, capture_output=True,
                       text=True, timeout=60, cwd=p["path"] if Path(p["path"]).is_dir() else None)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300] or "t3 failed")
    m = UUID.search(r.stdout.lower())
    if m:
        _sent[m.group(0)] = None   # a new thread: any finished run is the answer
        return (f"Started a T3 Code thread in {p['title']}, thread id {m.group(0)}. "
                "If the rest of the task needs its result, call t3_wait with this id.")
    return f"Started a T3 Code thread in {p['title']}: {r.stdout.strip()[:200]}"


_recent_sends: dict[tuple[str, str], float] = {}
RESEND_AFTER = 600   # the same message to the same thread again within this many seconds is a slip


def _norm_message(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def t3_send(thread: str, message: str) -> str:
    """Send a message to an existing T3 Code thread (queued if it is busy)."""
    if not T3_CLI.exists():
        raise RuntimeError("T3 Code's t3 command is not installed")
    tid, title = _resolve_thread(thread)
    key = (tid, _norm_message(message))
    when = _recent_sends.get(key)
    if when and time.time() - when < RESEND_AFTER:
        return (f"Not sent again: this exact message went to «{title or tid[-8:]}» {int(time.time() - when)} s ago. "
                "Call t3_wait (or t3_read) with this thread to get the answer.")
    before = _latest_run(tid)
    r = subprocess.run([str(T3_CLI), "thread", "send", tid, "-"], input=message, capture_output=True,
                       text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300] or "t3 failed")
    _sent[tid] = before
    _recent_sends[key] = time.time()
    return (f"Sent to T3 Code thread «{title or tid[-8:]}» (id {tid}). "
            "If the rest of the task needs its answer, call t3_wait with this id.")
