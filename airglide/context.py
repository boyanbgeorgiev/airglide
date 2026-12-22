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
    return f"Started a T3 Code thread in {p['title']}: {r.stdout.strip()[:200]}"


def t3_send(thread: str, message: str) -> str:
    """Send a message to an existing T3 Code thread (queued if it is busy)."""
    if not T3_CLI.exists():
        raise RuntimeError("T3 Code's t3 command is not installed")
    t = _find_thread(thread)
    if not t:
        raise RuntimeError(f"No recent T3 Code thread matches {thread!r}")
    r = subprocess.run([str(T3_CLI), "thread", "send", t["id"], "-"], input=message, capture_output=True,
                       text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300] or "t3 failed")
    return f"Sent to T3 Code thread «{t['title']}»."
