"""What is going on on the laptop, for the model: T3 Code projects and threads,
recently used files, the state of the projects' git repositories.

Everything is read on demand (the laptop_context tool) and kept short, so a
request only pays for it when the model needs it. T3 Code's state is read from
its local database, read-only; new work is handed to T3 Code through its own
`t3` command, which queues a message for a busy thread instead of interrupting.
"""
from __future__ import annotations

import json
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


def t3_threads(limit: int = 8, within_days: float = 3, helpers: bool = False) -> list[dict]:
    """The person's own threads, newest first. The threads that agents open for their helpers
    ("review:service", "Workflow · …") are left out, or are the only ones with helpers=True: there are
    hundreds of them, and they pushed the real ones off the list."""
    if not T3_DB.exists():
        return []
    since = datetime.fromtimestamp(time.time() - within_days * 86400, timezone.utc).isoformat()
    with _db() as c:
        rows = c.execute("""
            select t.thread_id, t.title, coalesce(p.title, ''), t.updated_at,
                   (select r.status from orchestration_v2_projection_runs r
                     where r.thread_id = t.thread_id order by r.requested_at desc limit 1),
                   (select substr(json_extract(m.payload_json, '$.text'), 1, 400)
                      from orchestration_v2_projection_messages m
                     where m.thread_id = t.thread_id and m.role = 'user'
                       and coalesce(json_extract(m.payload_json, '$.createdBy'), 'user') = 'user'
                     order by m.created_at desc limit 1)
            from orchestration_v2_projection_threads t
            left join projection_projects p on p.project_id = t.project_id
            where t.deleted_at is null and t.archived_at is null and t.updated_at > ?
              and (coalesce(json_extract(t.payload_json, '$.lineage.relationshipToParent'), '') = 'subagent') = ?
            order by t.updated_at desc limit ?""", (since, helpers, limit)).fetchall()
    return [{"id": i, "title": t, "project": p, "updated": _ago(u), "status": st or "",
             "asked": " ".join((ask or "").split())}
            for i, t, p, u, st, ask in rows]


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
    for helpers in (False, True):       # an agent's helper can be open too
        try:
            threads = t3_threads(limit=200 if helpers else 40, within_days=60, helpers=helpers)
        except sqlite3.Error:
            return None
        same = [t for t in threads if t["title"].strip().lower() == want]
        in_project = [t for t in same if (t["project"] or "No project").lower() == project.strip().lower()]
        if same:
            return (in_project or same)[0]
    return None


def snapshot(windows: list[dict] | None = None) -> str:
    """A compact text picture of the laptop: about 1-2k characters."""
    lines = []
    if windows:
        lines.append("Open windows: " + "; ".join(
            f"{w.get('app') or '?'}: {w.get('title', '')[:60]}" for w in windows[:12]))
    try:
        threads = t3_threads(within_days=14)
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
        lines.append("Recent T3 Code threads (choose by project and topic, not by which is newest):\n" + "\n".join(
            f"- «{t['title']}» in {t['project'] or '?'}, {t['status'] or 'idle'}, {t['updated']} [id {t['id'][-8:]}]"
            + (", you used it in this conversation" if t["id"] in _used else "")
            + (f"; they last wrote: “{t['asked'][:110]}”" if t.get("asked") else "")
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
    threads = t3_threads(limit=60, within_days=60)
    t = next((t for t in threads if want == t["title"].lower() or (len(want) >= 6 and want in t["id"].lower())), None) or \
        next((t for t in threads if want in t["title"].lower()), None)
    if t:
        return t
    in_project = [t for t in threads if want == (t["project"] or "").lower()]
    if len(in_project) > 1:     # a message to the wrong one can't be taken back
        raise RuntimeError(f"{ref!r} is a project with several threads, so choose one of them by its topic and pass its "
                           "id: " + "; ".join(f"«{t['title']}» [id {t['id'][-8:]}], {t['updated']}"
                                              + (f", they last wrote “{t['asked'][:80]}”" if t.get("asked") else "")
                                              for t in in_project[:8]))
    return in_project[0] if in_project else None


UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# thread id -> its latest run id before Airglide sent it something (to know when that is done)
_sent: dict[str, str | None] = {}


# threads Airglide has read, written to or waited for in this conversation
_used: dict[str, float] = {}


def t3_show(thread_id: str, messages: int = 12) -> dict:
    """A thread's state and latest messages: from T3 Code's database (milliseconds). The t3 command
    gives the same but takes seconds (it starts the whole app), so it is only asked when the
    database can't be read or doesn't have the thread."""
    try:
        d = _show_db(thread_id, messages)
        if d:
            return d
    except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError) as e:
        print("T3 Code's database:", e, file=sys.stderr)
    return _show_cli(thread_id, messages)


def _show_cli(thread_id: str, messages: int) -> dict:
    r = subprocess.run([str(T3_CLI), "thread", "show", "--json", "--messages", str(messages), thread_id],
                       capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300] or "t3 thread show failed")
    return json.loads(r.stdout)


# How a run looks when it has no more work to do; with anything else it is still going.
RUN_OVER = {"completed", "failed", "cancelled", "interrupted", "rolled_back"}
REQUEST_OVER = {"resolved", "cancelled", "expired", "rejected", "failed", "interrupted"}


def _show_db(thread_id: str, messages: int) -> dict | None:
    """The part of `t3 thread show --json` that Airglide uses, read from the database."""
    if not T3_DB.exists():
        return None
    with _db() as c:
        row = c.execute("select title, json_extract(payload_json, '$.lineage.relationshipToParent') "
                        "from orchestration_v2_projection_threads "
                        "where thread_id = ? and deleted_at is null", (thread_id,)).fetchone()
        if not row:
            return None
        runs = c.execute("select run_id, status, json_extract(payload_json, '$.queueHeld') "
                         "from orchestration_v2_projection_runs where thread_id = ? "
                         "order by ordinal desc limit 20", (thread_id,)).fetchall()
        asks = c.execute("select status from orchestration_v2_projection_runtime_requests "
                         "where thread_id = ? and resolved_at is null", (thread_id,)).fetchall()
        bg = c.execute("select payload_json from orchestration_v2_projection_provider_threads "
                       "where thread_id = ? order by updated_at desc limit 1", (thread_id,)).fetchone()
        # Helpers and commands that go on after the agent has ended its turn.
        items = c.execute("""
            select i.type, json_extract(i.payload_json, '$.nativeItemRef.nativeId')
            from orchestration_v2_projection_turn_items i
            left join orchestration_v2_projection_runs r on r.run_id = i.run_id
            where i.thread_id = ? and i.type in ('subagent', 'command_execution', 'dynamic_tool')
              and i.status in ('pending', 'running', 'waiting') and coalesce(r.status, '') <> 'rolled_back'
              and not (i.type = 'dynamic_tool' and coalesce(json_extract(i.payload_json, '$.input.persistent'), 0))""",
                          (thread_id,)).fetchall()
        # In the order of the runs: a message written while the agent was busy belongs to the next one.
        # Notes that T3 Code itself puts in as "user" (a background task has ended) are left out.
        msgs = c.execute("""
            select m.role, m.run_id, m.payload_json from orchestration_v2_projection_messages m
            left join orchestration_v2_projection_runs r on r.run_id = m.run_id
            where m.thread_id = ? and not (? and m.role = 'user'
                  and coalesce(json_extract(m.payload_json, '$.createdBy'), 'user') = 'agent'
                  and coalesce(json_extract(m.payload_json, '$.creationSource'), '') in ('provider', 'server'))
            order by coalesce(r.ordinal, 0) desc, m.created_at desc, m.rowid desc limit ?""",
                         (thread_id, row[1] != "subagent", max(0, messages))).fetchall()
    # A message held in the queue (the thread was stopped, or it failed) waits for the person, not for the agent.
    held = next((i for i, st, h in runs if st == "queued" and h), None)
    runs = [(i, st) for i, st, h in runs if not (st == "queued" and h)]
    active = next((i for i, st in reversed(runs) if st not in RUN_OVER), None)
    latest = next(((i, st) for i, st in runs if st != "rolled_back"), (None, "idle"))
    tasks = (json.loads(bg[0]).get("pendingBackgroundTasks") or []) if bg else []
    if not active:
        known = {t.get(k) for t in tasks for k in ("taskId", "nativeItemId")}
        tasks = tasks + [{"taskId": i, "kind": "subagent" if t == "subagent" else "command"}
                         for t, i in items if i not in known]
    status = "running" if active else latest[1]
    if status == "completed" and any(t.get("awaited") or t.get("kind") in ("subagent", "background_task") for t in tasks):
        status = "waiting"
    return {"thread": {
                "threadId": thread_id, "title": row[0], "link": _thread_link(thread_id),
                "status": status, "latestRunId": latest[0], "activeRunId": active, "heldRunId": held,
                "pendingRequestCount": sum(st not in REQUEST_OVER for st, in asks) if active else 0,
                "pendingBackgroundTasks": tasks},
            "messages": [{"role": r, "runId": run, "text": json.loads(p).get("text") or ""}
                         for r, run, p in reversed(msgs)]}


def _thread_link(thread_id: str) -> str:
    try:
        env = (T3_HOME / "userdata" / "environment-id").read_text().strip()
    except OSError:
        return ""
    return f"https://app.t3.codes/threads/{env}/{thread_id}" if env else ""


CURRENT = {"", "current", "this", "open", "this chat", "the open one", "текущия", "текущата", "този",
           "тази", "отворения", "отворената", "този чат"}


def _resolve_thread(ref: str) -> tuple[str, str]:
    """A thread id and title from an id, a title, or 'current' (the one open in T3 Code)."""
    tid, title = _find_ref(ref)
    _used[tid] = time.time()
    return tid, title


def _find_ref(ref: str) -> tuple[str, str]:
    ref = (ref or "").strip()
    m = UUID.search(ref.lower())
    if m or ref.startswith("thread:"):
        found = _by_id(ref, m.group(0) if m else ref)
        if found or m:
            return found or (m.group(0), "")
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


def _by_id(ref: str, uuid: str) -> tuple[str, str] | None:
    """The thread with this id. An imported one is called "import:claudeAgent:<uuid>"."""
    if not T3_DB.exists():
        return None
    try:
        with _db() as c:
            return c.execute("select thread_id, title from orchestration_v2_projection_threads where deleted_at is null "
                             "and (thread_id in (?, ?) or thread_id like '%:' || ?) "
                             "order by thread_id = ? desc, thread_id = ? desc limit 1",
                             (ref, uuid, uuid, ref, uuid)).fetchone()
    except sqlite3.Error:
        return None


HELD = ("a message is held in its queue in T3 Code (the thread was stopped or had failed), and only the person can "
        "send it on from there")


def t3_read(ref: str, messages: int = 12) -> str:
    """A thread's state and its latest messages, as text for the model."""
    tid, title = _resolve_thread(ref)
    d = t3_show(tid, max(1, min(int(messages or 12), 40)))
    th = d.get("thread") or {}
    title = th.get("title") or title or tid[-8:]
    status = th.get("status") or "idle"
    if th.get("pendingRequestCount"):
        status += ", waiting for the person's answer or approval"
    if th.get("heldRunId"):
        status += f"; {HELD}"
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
    url = app_link(th.get("link") or "") or app_link((_show_cli(tid, 0).get("thread") or {}).get("link") or "")
    if not url:
        raise RuntimeError("This thread has no link to open")
    subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    return th.get("title") or tid[-8:]


def t3_wait(ref: str, timeout: float = 3600, poll: float = 1.5, should_stop=None, on_wait=None) -> str:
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
        if not running and not new_run and th.get("heldRunId") and time.time() - began > 5:
            _sent.pop(tid, None)
            return f"T3 Code thread «{title}» (id {tid}) is not working: {HELD}. So there is no answer to wait for."
        if not running and (new_run or time.time() - began > 45):
            mine = [m["text"] for m in msgs if latest and m.get("runId") == latest] or [m["text"] for m in msgs[-1:]]
            answer = "\n\n".join(mine).strip() or "(no text answer)"
            bg = th.get("pendingBackgroundTasks") or []
            note = f" It still has {len(bg)} background task(s), so it may post more later." if bg else ""
            if th.get("heldRunId"):
                note += f" Also, {HELD}."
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
