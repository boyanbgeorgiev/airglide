"""Backend 2: Claude Code in headless mode, on the person's Claude subscription.

Each request runs `claude -p` with only Airglide's desktop tools (an MCP server),
no built-in tools, no user settings or plugins. Usage counts toward the
subscription's limits, shared with Claude Code and claude.ai.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from .agent import SESSION_IDLE, SYSTEM as API_SYSTEM, request_context
from .config import DATA_DIR

SYSTEM = API_SYSTEM.replace(
    "with the computer tools, plus tools to open apps",
    "with the airglide tools (screenshot, click, type_text, key, scroll, drag), plus tools to open apps",
) + "\n\nCoordinates are pixels in the latest screenshot. Take a screenshot before clicking."

STATUS_FOR_TOOL = {
    "screenshot": "Гледам екрана…", "zoom": "Гледам отблизо…", "click": "Кликвам…", "type_text": "Пиша…",
    "key": "Натискам клавиш…", "scroll": "Превъртам…", "open_app": "Отварям…", "drag": "Влача…",
    "point_at": "Показвам…", "list_windows": "Гледам прозорците…", "switch_to_app": "Превключвам…",
}


def claude_path() -> str | None:
    return shutil.which("claude") or next(
        (str(p) for p in (Path.home() / ".local/bin/claude", Path.home() / ".claude/local/claude") if p.exists()), None)


def logged_in() -> bool:
    """True when Claude Code has a claude.ai login (credentials file present)."""
    return (Path.home() / ".claude/.credentials.json").exists() and claude_path() is not None


class CodeAgent:
    def __init__(self, settings, target_info):
        self.settings = settings
        self.target_info = target_info
        self.cancel = threading.Event()
        self.proc: subprocess.Popen | None = None
        self.session_id: str | None = None
        self.last_used = 0.0
        self.workdir = DATA_DIR / "claude-work"
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.mcp_file = self.workdir / "mcp.json"
        app_root = str(Path(__file__).resolve().parent.parent)
        self.mcp_file.write_text(json.dumps({"mcpServers": {"airglide": {
            "type": "stdio", "command": sys.executable, "args": ["-m", "airglide.mcp_server"],
            "env": {"PYTHONPATH": app_root}}}}))

    def reset(self) -> None:
        self.session_id = None

    def stop(self) -> None:
        self.cancel.set()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def run(self, request: str, status) -> str:
        exe = claude_path()
        if not exe:
            return "Не намирам Claude Code (командата claude). Инсталирай го или избери API ключ в Настройки."
        self.cancel.clear()
        resume = self.session_id and time.time() - self.last_used < SESSION_IDLE
        prompt = f"{request_context(self.target_info())}\n{request}"
        cmd = [exe, "-p", prompt, "--output-format", "stream-json", "--verbose",
               "--tools", "", "--strict-mcp-config", "--mcp-config", str(self.mcp_file),
               "--allowedTools", "mcp__airglide", "--permission-mode", "dontAsk",
               "--setting-sources", "", "--disable-slash-commands",
               "--system-prompt", SYSTEM, "--effort", self.settings.effort,
               "--max-turns", str(self.settings.max_steps)]
        if self.settings.code_model:
            cmd += ["--model", self.settings.code_model]
        if resume:
            cmd += ["--resume", self.session_id]
        else:
            self.session_id = str(uuid.uuid4())
            cmd += ["--session-id", self.session_id]
        env = {k: v for k, v in os.environ.items()
               if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")}
        status("Мисля…")
        self.proc = subprocess.Popen(cmd, cwd=self.workdir, env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        final, error, texts = None, None, []
        for line in self.proc.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            kind = ev.get("type")
            if kind == "assistant":
                for block in (ev.get("message") or {}).get("content") or []:
                    if block.get("type") == "text" and block.get("text", "").strip():
                        texts.append(block["text"].strip())
                        status(block["text"].strip()[:140])
                    elif block.get("type") == "tool_use":
                        short = block.get("name", "").split("__")[-1]
                        status(STATUS_FOR_TOOL.get(short, "Работя…"))
            elif kind == "result":
                if ev.get("is_error") or ev.get("subtype") != "success":
                    error = ev.get("result") or ev.get("subtype")
                else:
                    final = ev.get("result")
        self.proc.wait()
        err_text = self.proc.stderr.read() if self.proc.stderr else ""
        self.last_used = time.time()
        if self.cancel.is_set():
            return "Спрях."
        if final:
            return final.strip()
        if error == "error_max_turns":
            return "Спрях — стъпките свършиха. Кажи ми, ако да продължа."
        if error:
            low = str(error).lower()
            if "limit" in low and ("usage" in low or "reset" in low):
                return f"Лимитът на абонамента е изчерпан засега: {error}"
            if "login" in low or "auth" in low:
                return "Claude Code не е логнат. Пусни `claude` в терминал и влез с акаунта си."
            return f"Claude Code върна грешка: {str(error)[:200]}"
        if texts:
            return texts[-1]
        self.session_id = None
        return f"Claude Code спря без отговор. {err_text.strip()[:200]}"
