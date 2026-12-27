"""Backend 2: Claude Code in headless mode, on the person's Claude subscription.

One `claude -p` process stays running (started ahead of time), so a request
pays no start-up cost and follow-ups keep their context. It has only
Airglide's desktop tools (an MCP server): no built-in tools, no user settings
or plugins. Usage counts toward the subscription's limits, shared with
Claude Code and claude.ai.

While a request runs, more of it can be sent (send_more): Claude Code takes
it in at its next step, and echoes each message back when it does
(--replay-user-messages), so run() knows when everything has been answered.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from . import plat
from .agent import SESSION_IDLE, Withdrawn, request_context, system_prompt
from .config import DATA_DIR

def code_system(settings) -> str:
    return _for_code(system_prompt(settings))


def _for_code(text: str) -> str:
    return text.replace(
        "with the computer tools, plus tools to open apps",
        "with the airglide tools (screenshot, click, type_text, key, scroll, drag), plus tools to open apps",
    ) + ("\n\nCoordinates are pixels in the latest screenshot; take one before clicking by position. "
         "When you already know the next few actions, do them in one call with steps. To see the result "
         "of an action, pass screenshot_after to it instead of calling screenshot separately.")

STOP_WAIT = 2.0      # seconds for Claude Code to stop by itself before its process is ended

# Two levels: quick requests think little; tasks with a goal think more and keep their
# conversation much longer (Claude Code compacts it by itself), so "continue" carries on.
LEVELS = {
    "quick": {"idle": SESSION_IDLE, "shots": 40},
    "deep": {"idle": 45 * 60, "shots": 0},     # 0: no limit
    "run": {"idle": 45 * 60, "shots": 0},      # an instance doing a task handed over by another agent
}
THINKING = ["--thinking=adaptive", "--thinking-display=summarized"]   # summaries of its thinking, for the person
RESULT_KEEP = {"t3_wait": 8000, "t3_read": 8000, "read_text": 1500, "laptop_context": 1500, "clipboard": 600}

STATUS_FOR_TOOL = {
    "screenshot": "Гледам екрана…", "zoom": "Гледам отблизо…", "click": "Кликвам…", "type_text": "Пиша…",
    "key": "Натискам клавиш…", "scroll": "Превъртам…", "open_app": "Отварям…", "drag": "Влача…",
    "point_at": "Показвам…", "list_windows": "Гледам прозорците…", "switch_to_app": "Превключвам…",
    "laptop_context": "Гледам какво става на лаптопа…", "t3_start_task": "Пращам към T3 Code…",
    "t3_send": "Пращам към T3 Code…", "open_url": "Отварям в Zen…",
    "wait_until_done_speaking": "Чакам да довършиш…", "t3_wait": "Чакам T3 Code…",
    "find_elements": "Чета бутоните…", "click_element": "Натискам…", "steps": "Действам…",
    "read_text": "Чета текста…", "clipboard": "Клипборд…", "t3_read": "Чета чата в T3 Code…",
    "wait": "Изчаквам…", "confirm_with_user": "Питам те…", "mouse_move": "Местя мишката…",
}


def claude_path() -> str | None:
    return shutil.which("claude") or next(
        (str(p) for p in (Path.home() / ".local/bin/claude", Path.home() / ".claude/local/claude",
                          Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")) if p.exists()), None)


_keychain = [0.0, False]         # when it was asked, and what it said


def logged_in() -> bool:
    """Is there a claude.ai login? Claude Code keeps it in a file; on a Mac in the keychain, which is
    asked only whether it is there, and not each time."""
    if claude_path() is None:
        return False
    if (Path.home() / ".claude/.credentials.json").exists():
        return True
    if not plat.MAC:
        return False
    if time.monotonic() - _keychain[0] > (120 if _keychain[1] else 3) or not _keychain[0]:
        try:
            there = subprocess.run(["security", "find-generic-password", "-s", "Claude Code-credentials"],
                                   capture_output=True, timeout=3).returncode == 0
        except (OSError, subprocess.SubprocessError):
            there = False
        _keychain[:] = [time.monotonic(), there]
    return _keychain[1]


class CodeAgent(Withdrawn):
    no_thinking_flags = False   # this Claude Code does not know --thinking (an older version)

    def __init__(self, settings, target_info, level: str = "quick"):
        self.settings = settings
        self.target_info = target_info
        self.level = level if level in LEVELS else "quick"
        self.on_trace = None     # on_trace(kind, text): its thinking, what it says, each step
        self.last_request = 0.0  # when this conversation last got a request (for "meanwhile")
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.events: queue.Queue = queue.Queue()
        self.gen = 0             # which process an event came from
        self.last_used = 0.0
        self.shots = 0
        self.stderr_tail: list[str] = []
        self.turn_lock = threading.Lock()
        self.in_turn = False     # run() is reading this process's answers
        self.sent = 0            # messages written in this run
        self.taken = 0           # of those, how many Claude Code has taken in
        self.fresh = True        # the process has had no request yet: give it the history
        self.actions: list[str] = []   # what the last run did, in brief
        self.running: dict[str, str] = {}   # steps that have not come back yet: tool_use id -> what it does
        self.broken = ""         # the step the person's stop came in the middle of
        self.conv = ""           # which conversation this is, for the history
        self.workdir = DATA_DIR / "claude-work"
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.mcp_file = self.workdir / "mcp.json"
        app_root = str(Path(__file__).resolve().parent.parent)
        self.mcp_file.write_text(json.dumps({"mcpServers": {"airglide": {
            "type": "stdio", "command": sys.executable, "args": ["-m", "airglide.mcp_server"],
            "env": {"PYTHONPATH": app_root}}}}))

    # ------------------------------------------------------------ process
    def _spawn(self) -> None:
        exe = claude_path()
        if not exe:
            raise FileNotFoundError("claude")
        cmd = [exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
               "--tools", "", "--strict-mcp-config", "--mcp-config", str(self.mcp_file),
               "--allowedTools", "mcp__airglide", "--permission-mode", "dontAsk",
               "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
               "--replay-user-messages",
               "--system-prompt", code_system(self.settings), "--effort", self.effort()]
        if not CodeAgent.no_thinking_flags:
            cmd += THINKING
        if self.settings.code_model:
            cmd += ["--model", self.settings.code_model]
        env = {k: v for k, v in os.environ.items()
               if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")}
        env.setdefault("MCP_TOOL_TIMEOUT", str(65 * 60 * 1000))   # t3_wait may block up to an hour
        self.gen += 1
        gen = self.gen
        self.stderr_tail = []
        proc = subprocess.Popen(cmd, cwd=self.workdir, env=env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)

        def read_out():
            for line in proc.stdout:
                self.events.put((gen, line))
            self.events.put((gen, None))

        def read_err():
            for line in proc.stderr:
                self.stderr_tail = (self.stderr_tail + [line.rstrip()])[-20:]

        threading.Thread(target=read_out, daemon=True).start()
        threading.Thread(target=read_err, daemon=True).start()
        self.proc = proc
        self.shots = 0
        self.fresh = True
        self.broken, self.conv = "", uuid.uuid4().hex[:8]

    def _kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def effort(self) -> str:
        if self.level in ("deep", "run"):
            return getattr(self.settings, "deep_effort", "high") or "high"
        return self.settings.effort or "low"

    def warm(self) -> None:
        """Start the process now so the first request does not wait for it."""
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                try:
                    self._spawn()
                except FileNotFoundError:
                    pass

    def _rewarm(self) -> None:
        threading.Thread(target=self.warm, daemon=True).start()

    def reset(self) -> None:
        with self.lock:
            self._kill()
        self._rewarm()

    def close(self) -> None:
        with self.lock:
            self._kill()

    def stop(self) -> None:
        self.cancel.set()

    # ------------------------------------------------------------ requests
    def _write(self, proc, text: str) -> None:
        msg = {"type": "user", "message": {"role": "user", "content": text}}
        proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def send_more(self, text: str) -> bool:
        """Add to the request that is running. False when none is (send it with run())."""
        with self.turn_lock:
            if not self.in_turn or self.proc is None or self.proc.poll() is not None:
                return False
            try:
                self._write(self.proc, text)
            except (BrokenPipeError, OSError):
                return False
            self.sent += 1
            return True

    def run(self, request: str, status, on_answer=None) -> str:
        """Run a request until it and everything added with send_more() is answered.

        on_answer(text) gets each answer but the last (more pieces can mean more answers).
        """
        if not claude_path():
            return "Не намирам Claude Code (командата claude). Инсталирай го или избери API ключ в Настройки."
        self.cancel.clear()
        self.actions = []
        if self.called_off and self.called_off():     # before it got here
            return "Спрях."
        lv = LEVELS[self.level]
        for attempt in range(2):
            with self.lock:
                stale = time.time() - self.last_used > lv["idle"] and self.last_used > 0
                if self.proc is not None and (stale or (lv["shots"] and self.shots >= lv["shots"])):
                    self._kill()   # start a fresh conversation
                if self.proc is None or self.proc.poll() is not None:
                    self._spawn()
                proc, gen = self.proc, self.gen
                with self.turn_lock:
                    try:
                        ctx = request_context(self.target_info(), self.fresh,
                                              since=0.0 if self.fresh else self.last_request, conv=self.conv)
                        back = self.taken_back() + self._broken_off()
                        self._write(proc, f"{ctx}\n{'' if self.fresh else back}{request}")
                    except (BrokenPipeError, OSError):
                        self._kill()
                        return "Claude Code спря неочаквано. Опитай пак."
                    self.in_turn, self.sent, self.taken = True, 1, 0
                    self.fresh = False
                    self.actions = []
                    self.last_request = time.time()
            try:
                answer = self._read(gen, status, on_answer)
            finally:
                with self.turn_lock:
                    self.in_turn = False
            if answer is not _RETRY_PLAIN:
                return answer
            CodeAgent.no_thinking_flags = True   # an older Claude Code: once more without them
        return "Claude Code спря неочаквано. Опитай пак."

    def _broken_off(self) -> str:
        """Claude Code writes down a step that was stopped as "rejected, not done". It may well have been."""
        step, self.broken = self.broken, ""
        return (f"(The person stopped you in the middle of this step: {step}. Its result says that it was rejected, "
                "which is not so: it may have been done, all of it or a part. Look before you do any of it again.)\n"
                if step else "")

    def _interrupt(self, gen: int) -> bool:
        """Stop what it is doing but keep the conversation. True when it has stopped."""
        with self.turn_lock:
            self.in_turn = False                 # nothing more goes into this request
            proc = self.proc
            # A piece it has not read yet would start a new turn by itself after the stop. (It says that it
            # has read the request itself only with its first words, after the first thinking.)
            if proc is None or proc.poll() is not None or max(self.taken, 1) < self.sent:
                return False
            try:
                proc.stdin.write(json.dumps({"type": "control_request", "request_id": f"stop-{time.time():.3f}",
                                             "request": {"subtype": "interrupt"}}) + "\n")
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                return False
        end = time.time() + STOP_WAIT
        while (left := end - time.time()) > 0:
            try:
                ev_gen, line = self.events.get(timeout=left)
            except queue.Empty:
                break
            if ev_gen != gen:
                continue
            if line is None:
                return False
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") == "result":
                return True
            if ev.get("type") == "user" and ev.get("isReplay"):
                self.taken += 1
        return False

    def _trace(self, kind: str, text: str) -> None:
        if self.on_trace and text:
            try:
                self.on_trace(kind, text)
            except Exception:
                pass

    def _read(self, gen: int, status, on_answer) -> str:
        status("Мисля…")
        texts: list[str] = []
        self.running = {}
        tools: dict[str, str] = {}   # tool_use id -> tool name, to label the results
        while True:
            if self.cancel.is_set():
                # The conversation stays, so that "продължи" goes on from here. If Claude Code does not
                # stop at once, its process is ended; a fresh one starts in the background.
                if not self._interrupt(gen):
                    with self.lock:
                        self._kill()
                    self._rewarm()
                else:
                    self.broken = "; ".join(self.running.values())[:600]
                self.last_used = time.time()
                return "Спрях."
            try:
                ev_gen, line = self.events.get(timeout=0.2)
            except queue.Empty:
                continue
            if ev_gen != gen:
                continue
            if line is None:
                with self.lock:
                    self._kill()
                err = " ".join(self.stderr_tail)[-300:]
                low = err.lower()
                if "--thinking" in low and ("unknown" in low or "error" in low) and not CodeAgent.no_thinking_flags:
                    return _RETRY_PLAIN
                if "login" in low or "auth" in low:
                    return "Claude Code не е логнат. Пусни `claude` в терминал и влез с акаунта си."
                return f"Claude Code спря неочаквано. {err}".strip()
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            kind = ev.get("type")
            if kind == "user" and ev.get("isReplay"):
                self.taken += 1
            elif kind == "user":
                for block in (ev.get("message") or {}).get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        self.running.pop(block.get("tool_use_id"), None)
                        self._trace_result(tools.get(block.get("tool_use_id"), ""), block)
            elif kind == "assistant":
                for block in (ev.get("message") or {}).get("content") or []:
                    if block.get("type") == "thinking" and (block.get("thinking") or "").strip():
                        self._trace("think", block["thinking"].strip())
                    elif block.get("type") == "text" and block.get("text", "").strip():
                        texts.append(block["text"].strip())
                        self._trace("say", block["text"].strip())
                        status(block["text"].strip()[:400])
                    elif block.get("type") == "tool_use":
                        short = block.get("name", "").split("__")[-1]
                        tools[block.get("id", "")] = short
                        from .history import brief, describe
                        if (b := brief(short, block.get("input") or {})):
                            self.actions.append(b)
                        if short == "screenshot":
                            self.shots += 1
                        what = describe(short, block.get("input") or {})
                        if short not in ("screenshot", "zoom"):       # nothing was changed by looking
                            self.running[block.get("id", "")] = what
                        self._trace("tool", what)
                        status(STATUS_FOR_TOOL.get(short, "Работя…"))
            elif kind == "result":
                self.last_used = time.time()
                ok = not ev.get("is_error") and ev.get("subtype") == "success"
                with self.turn_lock:
                    more = ok and self.taken < self.sent   # a piece came in after this answer began
                    if not more:
                        self.in_turn = False
                if more:
                    if on_answer:
                        on_answer((ev.get("result") or "").strip())
                    texts = []
                    continue
                if ok:
                    return (ev.get("result") or (texts[-1] if texts else "Готово.")).strip()
                error = str(ev.get("result") or ev.get("subtype") or "")
                low = error.lower()
                if "limit" in low and ("usage" in low or "reset" in low):
                    return f"Лимитът на абонамента е изчерпан засега: {error}"
                if error == "error_max_turns":
                    return "Спрях — стъпките свършиха. Кажи ми, ако да продължа."
                return f"Claude Code върна грешка: {error[:200]}"

    def _trace_result(self, tool: str, block: dict) -> None:
        """What a tool gave back, in short: errors always; the text of reading tools (T3 Code's
        answers in full, for the history)."""
        content = block.get("content")
        if isinstance(content, list):
            text = "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
        else:
            text = str(content or "")
        text = text.strip()
        if block.get("is_error"):
            self._trace("error", f"{tool}: {text[:500]}" if tool else text[:500])
        elif tool in RESULT_KEEP and text:
            self._trace("result", f"{tool}: {text[:RESULT_KEEP[tool]]}")


_RETRY_PLAIN = object()   # _read: the process did not take the thinking flags
