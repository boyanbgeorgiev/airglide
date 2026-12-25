"""Runs: tasks other agents (T3 Code threads, any terminal) hand to Airglide.

`airglide run "task" --context-file notes.md` puts the task in a folder of its own,
~/.local/share/airglide/runs/<id>/, wakes the running app (starting it if needed) and waits.
The app works on it with a fresh Claude Code conversation of its own (an "instance": not the
person's voice conversations), on the one desktop, after whatever is already running, and
writes the outcome back into the same folder:

    task.md       the task and the context exactly as they were handed over
    run.json      the state: queued / running / done / need_input / unfinished / stopped / failed
    report.md     what was done and found, every step and thought, how to continue
    screen.png    the screen when it finished

The command prints the report, so the agent that asked gets it as its answer. A follow-up
(`--continue <id>`) goes to the same instance while it is alive, or to a new one that gets the
earlier report as its starting point. Nothing here imports Qt: the command stays light.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .config import DATA_DIR

RUNS = DATA_DIR / "runs"
KEEP = 200                 # run folders kept (finished ones beyond this are removed)
FINAL = ("done", "need_input", "unfinished", "stopped", "failed")
WAIT = 540                 # s the command waits by default: under the 10 min a tool call may take
STEP_ICON = {"think": "💭", "say": "💬", "tool": "•", "result": "↳", "error": "⚠"}
STATUS_WORDS = {"queued": "queued", "running": "running", "done": "done", "need_input": "needs input",
                "unfinished": "stopped before the goal", "stopped": "stopped", "failed": "failed"}
INSTANCE_IDLE = 45 * 60    # an instance with nothing to do is closed after this long


# ---------------------------------------------------------------- files
def folder(rid: str) -> Path:
    return RUNS / rid


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def load(rid: str) -> dict | None:
    try:
        return json.loads((folder(rid) / "run.json").read_text())
    except (OSError, ValueError):
        return None


def update(rid: str, **fields) -> dict:
    r = load(rid) or {"id": rid}
    r.update(fields)
    _write(folder(rid) / "run.json", json.dumps(r, ensure_ascii=False, indent=1))
    return r


def stop_requested(rid: str) -> bool:
    return (folder(rid) / "stop").exists()


def ids() -> list[str]:
    try:
        return sorted(p.name for p in RUNS.iterdir() if p.is_dir())
    except OSError:
        return []


def unseen(seen: set[str]):
    """Runs not looked at before that still need the app: queued, or left running by an app that
    is gone. Every folder is read once; `seen` keeps the names."""
    for rid in ids():
        if rid in seen:
            continue
        seen.add(rid)
        r = load(rid)
        if r and r.get("status") in ("queued", "running"):
            yield r


def prune() -> None:
    names = ids()
    for rid in names[:-KEEP] if len(names) > KEEP else []:
        r = load(rid) or {}
        if r.get("status") in FINAL or not r:
            shutil.rmtree(folder(rid), ignore_errors=True)


def new_run(task: str, context: str = "", parent: str | None = None, requester: dict | None = None) -> dict:
    RUNS.mkdir(parents=True, exist_ok=True)
    prune()
    rid = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    folder(rid).mkdir()
    root = None
    if parent:
        p = load(parent)
        if p is None:
            raise SystemExit(f"No run {parent!r} (airglide runs list shows them).")
        root = p.get("root") or parent
    req = requester if requester is not None else requester_info()
    lines = [f"# Task for Airglide ({rid})", ""]
    if parent:
        lines += [f"Follow-up to run {parent}.", ""]
    lines += ["## Task", "", task.strip(), ""]
    if context.strip():
        lines += ["## Context handed over", "", context.strip(), ""]
    lines += ["## Asked by", ""] + [f"- {k}: {v}" for k, v in req.items() if v] + [""]
    _write(folder(rid) / "task.md", "\n".join(lines))
    return update(rid, id=rid, status="queued", task=task.strip(), context=context.strip(),
                  parent=parent, root=root or rid, requester=req, created=time.time())


def requester_info() -> dict:
    env = os.environ
    agent = env.get("AI_AGENT") or ("codex" if any(k.startswith("CODEX") for k in env) else "")
    return {"t3_thread": env.get("T3CODE_THREAD_ID", ""), "cwd": os.getcwd(), "agent": agent}


# ---------------------------------------------------------------- the instance's side
def prompt(r: dict, continued: bool) -> str:
    """The message a run starts its instance's turn with."""
    req = r.get("requester") or {}
    tid = req.get("t3_thread")
    who = f"the agent in T3 Code thread {tid}" if tid else "another program (a terminal or agent)"
    if r.get("parent") and continued:
        head = (f"[Follow-up from {who} — run {r['id']}, continuing run {r['parent']} in this same "
                "conversation.]")
    else:
        head = (f"[Task from {who} — run {r['id']}.] You are a separate Airglide instance it started to do "
                "something on the person's desktop. The person is not talking to you, but sees your bar and "
                "steps. Work on your own until the task is done; ask the person (confirm_with_user) only "
                "before something that cannot be undone and was not asked for.")
        if tid:
            head += (f" You may t3_read thread {tid} for more context, but do not t3_send to it: your final "
                     "answer goes back to it by itself.")
        head += ("\nYour final answer is a report for that agent, in the language of the task: what you did; "
                 "what you found, with exact values, text, URLs and error messages copied word for word; "
                 "what failed or is left; anything it should know next. End with [DONE], or with "
                 "[NEED_INPUT] and the exact question when you cannot go on without an answer (it can "
                 "answer with a follow-up).")
        if r.get("parent"):
            prev = folder(r["parent"]) / "report.md"
            try:
                earlier = prev.read_text()
            except OSError:
                earlier = ""
            if earlier:
                head += ("\n\nThis follows an earlier run whose instance is gone. Its report:\n<earlier-report>\n"
                         + earlier[-8000:] + "\n</earlier-report>")
    parts = [head]
    if r.get("context"):
        parts.append("Context from the agent:\n<context>\n" + r["context"][:30000] + "\n</context>")
    parts.append("Task:\n" + r.get("task", ""))
    return "\n\n".join(parts)


def outcome(reply: str, stopped: bool, done_tag: str = "[DONE]", need_tag: str = "[NEED_INPUT]") -> str:
    if stopped:
        return "stopped"
    if need_tag in reply:
        return "need_input"
    if done_tag in reply:
        return "done"
    low = reply.lower()
    if any(s in low for s in ("claude code спря", "claude code върна грешка", "лимитът на абонамента",
                              "не намирам claude code", "не е логнат", "нещо се обърка")):
        return "failed"
    return "unfinished"


def _step_line(st: dict) -> str:
    icon = STEP_ICON.get(st.get("k"), "•")
    text = str(st.get("text", "")).strip()
    if st.get("k") in ("think", "result", "say") and ("\n" in text or len(text) > 200):
        body = "\n".join("   " + ln for ln in text.splitlines())
        return f"- {icon}\n{body}"
    return f"- {icon} {text}"


def finish(rid: str, status: str, answer: str, steps: list | None = None, actions: list | None = None,
           screen: str = "", seconds: float = 0.0, extra: dict | None = None) -> dict:
    """Write the outcome: run.json and report.md."""
    r = update(rid, status=status, answer=answer, finished=time.time(), seconds=round(seconds, 1),
               steps=len(steps or []), screenshot=screen, report=str(folder(rid) / "report.md"),
               **(extra or {}))
    req = r.get("requester") or {}
    started = r.get("started") or r.get("created") or time.time()
    lines = [f"# Airglide run {rid}", "",
             f"- Status: **{STATUS_WORDS.get(status, status)}**",
             f"- Started: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(started))}"
             f" · took {seconds:.0f} s",
             ]
    if req.get("t3_thread"):
        title = r.get("thread_title")
        lines.append(f"- Asked by: T3 Code thread {req['t3_thread']}" + (f" «{title}»" if title else ""))
    if req.get("cwd"):
        lines.append(f"- Working folder of the asker: {req['cwd']}")
    if r.get("parent"):
        lines.append(f"- Follow-up to: {r['parent']}" + (" (same instance)" if r.get("same_instance") else
                                                         " (new instance, given the earlier report)"))
    if r.get("effort"):
        lines.append(f"- Thinking effort: {r['effort']}")
    lines += ["", "## Task", "", r.get("task", ""), "", "## Result", "", answer.strip() or "(no answer)", ""]
    if actions:
        lines += ["## Actions in brief", "", ", ".join(actions[-60:]), ""]
    if steps:
        lines += [f"## Steps and thinking ({len(steps)})", ""] + [_step_line(s) for s in steps] + [""]
    lines += ["## Files", "", f"- {folder(rid) / 'task.md'} — the task and context as handed over"]
    if screen:
        lines.append(f"- {screen} — the screen when it finished")
    lines += ["", "## Next", "",
              f"- Continue with the same instance: `airglide run --continue {rid} \"...\"`",
              f"- Status / report again: `airglide runs show {rid}`", ""]
    _write(folder(rid) / "report.md", "\n".join(lines))
    return r


# ---------------------------------------------------------------- the app
def app_running() -> bool:
    if sys.platform == "darwin":
        from .mac import wm
        try:
            wm._call("ping", timeout=1.0)
        except RuntimeError:
            return True        # it answered ("unknown method"): it is there
        except Exception:
            return False
        return True
    try:
        import dbus
        return bool(dbus.SessionBus().name_has_owner("org.airglide.Linux"))
    except Exception:
        return False


def _clean_env() -> dict:
    """The environment for starting the app from an agent's shell: none of the agent's own
    variables (an AppImage's libraries, Claude Code's session) leak into it."""
    drop = ("LD_LIBRARY_PATH", "APPDIR", "APPIMAGE", "ARGV0", "OWD", "PYTHONHOME", "PYTHONPATH")
    return {k: v for k, v in os.environ.items()
            if k not in drop and not k.startswith(("CLAUDE", "T3CODE", "CODEX", "ANTHROPIC"))
            and k not in ("AI_AGENT", "CLAUDECODE")}


def start_app() -> None:
    if sys.platform == "darwin":
        app = next((p for p in Path(sys.executable).resolve().parents if p.suffix == ".app"), None)
        app = app or Path.home() / "Applications/Airglide.app"
        subprocess.run(["open", "-g", "-a", str(app), "--args", "background"], env=_clean_env(),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    launcher = shutil.which("airglide") or str(Path.home() / ".local/bin/airglide")
    env = _clean_env()
    if shutil.which("systemd-run"):
        r = subprocess.run(["systemd-run", "--user", "--collect", "--quiet",
                            f"--unit=app-airglide-{int(time.time())}", launcher, "background"],
                           env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0:
            return
    subprocess.Popen([launcher, "background"], env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wake_app() -> bool:
    """Make sure the app is running and tell it there is a run to take."""
    if not app_running():
        print("[airglide] starting Airglide…", file=sys.stderr)
        start_app()
        for _ in range(60):
            time.sleep(0.5)
            if app_running():
                break
        else:
            return False
    try:
        if sys.platform == "darwin":
            from .mac import wm
            wm.send_command("runs")
        else:
            import dbus
            dbus.SessionBus().get_object("org.airglide.Linux", "/KWinReply").command(
                "runs", dbus_interface="org.airglide.KWinReply")
    except Exception:
        pass   # it also looks for new runs every few seconds
    return True


# ---------------------------------------------------------------- the command
def wait(rid: str, timeout: float) -> dict:
    end = time.time() + max(0.0, timeout)
    last = None
    while True:
        r = load(rid) or {}
        st = r.get("status")
        if st != last:
            extra = f" (place {r['position']} in line)" if st == "queued" and r.get("position") else ""
            print(f"[airglide] {rid}: {STATUS_WORDS.get(st, st)}{extra}", file=sys.stderr, flush=True)
            last = st
        if st in FINAL or time.time() >= end:
            return r
        time.sleep(1.0)


def show(r: dict, full: bool = False) -> int:
    rid = r.get("id", "?")
    st = r.get("status")
    if st not in FINAL:
        print(f"Run {rid} is still {STATUS_WORDS.get(st, st)}. Its folder: {folder(rid)}\n"
              f"Wait more:  airglide runs wait {rid} --timeout 540\n"
              f"Stop it:    airglide runs stop {rid}")
        return 3
    try:
        report = (folder(rid) / "report.md").read_text()
    except OSError:
        report = f"Run {rid}: {st}\n\n{r.get('answer', '')}"
    if not full and "## Steps and thinking" in report:
        # The steps in short (the report file has every one of them in full).
        head, _, rest = report.partition("## Steps and thinking")
        steps, _, tail = rest.partition("\n## Files")
        lines: list[str] = []
        for ln in steps.splitlines()[2:]:
            if ln.startswith("- "):
                lines.append(ln)
            elif ln.strip() and lines:   # the rest of a long step, on one line
                lines[-1] += " " + ln.strip()
        short = "\n".join(ln[:220] + ("…" if len(ln) > 220 else "") for ln in lines[-30:])
        more = f"(last 30 of {len(lines)}; all of them in {folder(rid) / 'report.md'})\n" if len(lines) > 30 else ""
        report = f"{head}## Steps ({len(lines)})\n\n{more}{short}\n\n## Files{tail}"
    print(report)
    return {"done": 0, "need_input": 2}.get(st, 1)


def cli(argv: list[str]) -> int:
    if argv and argv[0] == "runs":
        return _runs_cli(argv[1:])
    p = argparse.ArgumentParser(prog="airglide run", description=(
        "Hand a task to a separate Airglide instance, which does it on this computer's desktop "
        "(clicks, types, reads windows and pages, uses logged-in apps), and print its report."))
    p.add_argument("task", nargs="?", help="what to do, with what success looks like")
    p.add_argument("--context", default="", help="background the instance needs (text)")
    p.add_argument("--context-file", action="append", default=[], metavar="FILE",
                   help="read context from a file ('-' = stdin); can repeat")
    p.add_argument("--task-file", metavar="FILE", help="read the task from a file")
    p.add_argument("--continue", dest="parent", metavar="RUN_ID",
                   help="a follow-up to an earlier run (same instance while it is alive)")
    p.add_argument("--timeout", type=float, default=WAIT, help=f"seconds to wait (default {WAIT})")
    p.add_argument("--no-wait", action="store_true", help="print the run id and return at once")
    p.add_argument("--full", action="store_true", help="print every step, not only the last 30")
    a = p.parse_args(argv[1:])
    task = Path(a.task_file).read_text() if a.task_file else (a.task or "")
    if not task.strip():
        p.error("say what to do: airglide run \"task\"")
    ctx = [a.context] if a.context else []
    for f in a.context_file:
        ctx.append(sys.stdin.read() if f == "-" else f"[{f}]\n" + Path(f).read_text())
    r = new_run(task, "\n\n".join(ctx), parent=a.parent)
    rid = r["id"]
    print(f"[airglide] run {rid} — folder {folder(rid)}", file=sys.stderr, flush=True)
    if not wake_app():
        finish(rid, "failed", "Airglide did not start. Start it (airglide show) and try again.")
        return show(load(rid) or r, a.full)
    if a.no_wait:
        print(rid)
        return 0
    return show(wait(rid, a.timeout), a.full)


def _runs_cli(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="airglide runs", description="Runs handed to Airglide.")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("list", help="the latest runs")
    for name in ("show", "wait", "stop"):
        s = sub.add_parser(name)
        s.add_argument("id")
        if name == "wait":
            s.add_argument("--timeout", type=float, default=WAIT)
        if name in ("show", "wait"):
            s.add_argument("--full", action="store_true")
    a = p.parse_args(argv)
    if a.cmd in (None, "list"):
        for rid in ids()[-15:]:
            r = load(rid) or {}
            print(f"{rid}  {STATUS_WORDS.get(r.get('status'), r.get('status')):<24} "
                  f"{' '.join((r.get('task') or '').split())[:80]}")
        return 0
    rid = _find(a.id)
    if a.cmd == "stop":
        (folder(rid) / "stop").touch()
        wake_app() if app_running() else None
        r = wait(rid, 20)
        print(f"{rid}: {STATUS_WORDS.get(r.get('status'), r.get('status'))}")
        return 0
    if a.cmd == "wait":
        return show(wait(rid, a.timeout), a.full)
    return show(load(rid) or {"id": rid}, a.full)


def _find(ref: str) -> str:
    """A run id, or its unique end ('ab12')."""
    names = ids()
    if ref in names:
        return ref
    hits = [n for n in names if n.endswith(ref)]
    if len(hits) == 1:
        return hits[0]
    raise SystemExit(f"No single run matches {ref!r} (airglide runs list).")
