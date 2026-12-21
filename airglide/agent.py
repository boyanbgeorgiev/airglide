"""The model half: Claude sees the screen and works in apps through the computer toolset.

The loop is written by hand (not the SDK tool runner) so every action can be
checked, confirmed with the person, or stopped before it runs.
"""
from __future__ import annotations

import base64
import datetime as dt
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import anthropic

from . import desktop, kwin
from .commands import RISKY_KEYS
from .inputdev import BTN_LEFT, BTN_MIDDLE, BTN_RIGHT, VirtualInput

HALT = "Not executed: an earlier computer action in this turn failed."
SESSION_IDLE = 600          # seconds before a follow-up starts a fresh conversation
SESSION_MAX_SHOTS = 12      # screenshots before the next request starts fresh

SYSTEM = """You are Airglide, a desktop assistant on the person's Fedora laptop (KDE Plasma 6, Wayland). They type or speak short requests in Bulgarian or English. You see the screen through screenshots and work in their apps with the computer tools, plus tools to open apps, switch windows and point at things.

How to work:
- Do the task in their apps rather than explaining how to do it. For a question about something on screen, take a screenshot, answer, and use point_at when showing where something is helps.
- Prefer open_app, switch_to_app and keyboard shortcuts over hunting with the mouse. After an action whose result matters, take a screenshot to check it before saying it is done.
- Requests that are just questions (facts, maths, writing help) need no screenshot; answer directly.
- The small dark bar titled Airglide near the bottom of a screen is you. Never click or type into it.
- Typing goes through the clipboard, so any language and symbols work.
- Before anything consequential, call confirm_with_user and stop if they say no: sending a message or email, posting, deleting, buying, submitting a form, closing something that may hold unsaved work, changing system settings. Writing a draft without sending it needs no confirmation.
- If something blocks you (a login, a captcha, a missing app), stop and say what is needed.

Your final reply appears in a small bubble and may be read aloud: one to three short sentences, plain text, no markdown or lists, in the language of the request."""

CUSTOM_TOOLS = [
    {
        "name": "open_app",
        "description": "Start an installed application by name (for example 'Zen', 'kcalc', 'Dolphin', 'Viber', 'калкулатор'). If it is already open, brings its window to the front. Returns which app was started or an error if no app matches.",
        "input_schema": {"type": "object", "properties": {"name": {"type": "string"}},
                         "required": ["name"], "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "switch_to_app",
        "description": "Bring an open window to the front by app name or part of its title. Fails if no such window is open.",
        "input_schema": {"type": "object", "properties": {"name": {"type": "string"}},
                         "required": ["name"], "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "list_windows",
        "description": "List open windows (app, title, whether active, position in screenshot pixels), topmost first.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "point_at",
        "description": "Show the person where something is: draws a pointer with a short label at a point in screenshot pixel coordinates, without clicking.",
        "input_schema": {"type": "object", "properties": {
            "x": {"type": "integer"}, "y": {"type": "integer"},
            "label": {"type": "string", "description": "A few words shown next to the pointer."}},
            "required": ["x", "y", "label"], "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "confirm_with_user",
        "description": "Ask the person to approve a consequential action before doing it (sending, deleting, buying, submitting, closing unsaved work, changing settings). Returns 'approved' or 'declined'.",
        "input_schema": {"type": "object", "properties": {
            "question": {"type": "string", "description": "A short question in the person's language, naming exactly what will happen."}},
            "required": ["question"], "additionalProperties": False},
        "strict": True,
    },
]
TOOLS = [{"type": "computer_toolset_20260801"}, *CUSTOM_TOOLS]


@dataclass
class Env:
    """What the agent needs from the app around it. Callbacks are thread-safe."""
    vin: VirtualInput
    desktop_w: int
    desktop_h: int
    status: Callable[[str], None]
    confirm: Callable[[str], bool]
    point: Callable[[float, float, str], None]
    focus_target: Callable[[], dict | None]   # puts keyboard focus back on the person's app
    target_info: Callable[[], dict | None]


class Cancelled(Exception):
    pass


@dataclass
class Session:
    messages: list = field(default_factory=list)
    last_used: float = 0.0
    shots: int = 0


class Agent:
    def __init__(self, settings, api_key: str, env: Env):
        self.settings = settings
        self.env = env
        self.client = anthropic.Anthropic(api_key=api_key, max_retries=2, timeout=120)
        self.session = Session()
        self.shot: desktop.Shot | None = None
        self.cancel = threading.Event()
        self.use_fallbacks = True
        self.confirmed = False

    def reset(self) -> None:
        self.session = Session()

    # ------------------------------------------------------------ loop
    def run(self, request: str) -> str:
        self.cancel.clear()
        self.confirmed = False
        s = self.session
        if time.time() - s.last_used > SESSION_IDLE or s.shots >= SESSION_MAX_SHOTS:
            s = self.session = Session()
        s.last_used = time.time()
        try:
            c = kwin.cursor()
            self.env.vin.pos = c
        except Exception:
            pass

        target = self.env.target_info()
        context = f"[{dt.datetime.now():%A %d %B %Y, %H:%M}"
        if target:
            context += f"; app in front: {target.get('app')} — \"{target.get('title', '')[:80]}\""
        context += "]"
        s.messages.append({"role": "user", "content": f"{context}\n{request}"})

        final = ""
        for _ in range(self.settings.max_steps):
            self._check()
            self.env.status("Мисля…")
            resp = self._create(s.messages)
            s.messages.append({"role": "assistant", "content": resp.content})
            if resp.stop_reason == "refusal":
                final = "Не мога да помогна с това."
                break
            texts = [b.text for b in resp.content if b.type == "text" and b.text.strip()]
            uses = [b for b in resp.content if b.type == "tool_use"]
            if texts and uses:
                self.env.status(texts[-1][:140])
            if not uses:
                final = "\n".join(texts).strip()
                if resp.stop_reason == "max_tokens" and not final:
                    final = "Отговорът стана твърде дълъг."
                break
            results = []
            failed = False
            for tu in uses:
                is_computer = getattr(tu, "toolset_name", None) == "computer"
                if self.cancel.is_set():
                    results.append(self._result(tu, "Stopped by the person.", error=True))
                    continue
                if failed and is_computer:
                    results.append(self._result(tu, HALT, error=True))
                    continue
                try:
                    results.append(self._execute(tu))
                except Cancelled:
                    results.append(self._result(tu, "Stopped by the person.", error=True))
                except Exception as e:  # report it to the model, which can adapt
                    failed = failed or is_computer
                    results.append(self._result(tu, f"Error: {e}", error=True))
            s.messages.append({"role": "user", "content": results})
            if self.cancel.is_set():
                # Keep the transcript valid; the model gets the "stopped" results next time.
                return "Спрях."
        else:
            final = final or "Спрях — стъпките свършиха. Кажи ми, ако да продължа."
        s.last_used = time.time()
        return final or "Готово."

    def _create(self, messages):
        kwargs = dict(
            model=self.settings.model,
            max_tokens=16000,
            system=SYSTEM,
            tools=TOOLS,
            messages=messages,
            thinking={"type": "adaptive"},
            output_config={"effort": self.settings.effort},
            cache_control={"type": "ephemeral"},
        )
        if self.use_fallbacks:
            try:
                return self.client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
            except anthropic.BadRequestError as e:
                if "fallback" not in str(e).lower():
                    raise
                self.use_fallbacks = False
        return self.client.beta.messages.create(**kwargs)

    def _check(self) -> None:
        if self.cancel.is_set():
            raise Cancelled()

    @staticmethod
    def _result(tu, content, error: bool = False) -> dict:
        r = {"type": "tool_result", "tool_use_id": tu.id, "content": content}
        if getattr(tu, "toolset_name", None):
            r["toolset_name"] = tu.toolset_name
        if error:
            r["is_error"] = True
        return r

    @staticmethod
    def _image(data: bytes) -> list:
        return [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                             "data": base64.b64encode(data).decode()}}]

    # ------------------------------------------------------------ actions
    def _xy(self, coord) -> tuple[float, float]:
        if self.shot is None:
            self.shot = desktop.screenshot(self.env.desktop_w, self.env.desktop_h)
        return self.shot.to_desktop(float(coord[0]), float(coord[1]))

    def _risky(self, what: str) -> None:
        if not self.settings.confirm_risky or self.confirmed:
            return
        if not self.env.confirm(what):
            raise RuntimeError("The person declined this action. Do not retry it; ask what they want instead.")
        self.confirmed = True

    def _execute(self, tu) -> dict:
        self._check()
        name, args = tu.name, dict(tu.input or {})
        vin = self.env.vin
        if getattr(tu, "toolset_name", None) == "computer":
            return self._computer(tu, name, args, vin)
        if name == "open_app":
            self.env.status(f"Отварям {args['name']}…")
            w = desktop.find_window(args["name"])
            if w:
                kwin.activate(w["id"])
                return self._result(tu, f"Already open; brought \"{w['title']}\" to the front.")
            app = desktop.find_app(args["name"])
            if not app:
                return self._result(tu, f"No installed app matches '{args['name']}'.", error=True)
            desktop.launch(app)
            w = desktop.wait_for_window(app.name, timeout=10) or desktop.wait_for_window(args["name"], 2)
            if w:
                kwin.activate(w["id"])
            return self._result(tu, f"Started {app.name}." + ("" if w else " Its window has not appeared yet."))
        if name == "switch_to_app":
            w = desktop.find_window(args["name"])
            if not w:
                return self._result(tu, f"No open window matches '{args['name']}'.", error=True)
            kwin.activate(w["id"])
            return self._result(tu, f"Switched to \"{w['title']}\".")
        if name == "list_windows":
            lines = []
            shot = self.shot or desktop.screenshot(self.env.desktop_w, self.env.desktop_h)
            self.shot = shot
            for w in kwin.windows():
                if desktop.is_own(w):
                    continue
                x, y = shot.to_image(w["x"], w["y"])
                x2, y2 = shot.to_image(w["x"] + w["w"], w["y"] + w["h"])
                lines.append(f"- {w['app']}: \"{w['title']}\"{' (active)' if w['active'] else ''}"
                             f"{' (minimized)' if w['minimized'] else ''} at [{x},{y},{x2},{y2}]")
            return self._result(tu, "\n".join(lines) or "No windows are open.")
        if name == "point_at":
            x, y = self._xy((args["x"], args["y"]))
            self.env.point(x, y, args.get("label", ""))
            return self._result(tu, "Shown.")
        if name == "confirm_with_user":
            ok = self.env.confirm(args["question"])
            self.confirmed = ok
            return self._result(tu, "approved" if ok else "declined")
        return self._result(tu, f"Unknown tool {name}", error=True)

    def _computer(self, tu, name, args, vin) -> dict:
        text = args.get("text")
        if name == "screenshot":
            self.env.status("Гледам екрана…")
            self.shot = desktop.screenshot(self.env.desktop_w, self.env.desktop_h)
            self.session.shots += 1
            return self._result(tu, self._image(self.shot.jpeg))
        if name == "zoom":
            if self.shot is None:
                self.shot = desktop.screenshot(self.env.desktop_w, self.env.desktop_h)
            return self._result(tu, self._image(desktop.zoom(args["region"], self.shot)))
        if name == "cursor_position":
            x, y = kwin.cursor()
            if self.shot is None:
                self.shot = desktop.screenshot(self.env.desktop_w, self.env.desktop_h)
            ix, iy = self.shot.to_image(x, y)
            return self._result(tu, f"X={ix}, Y={iy}")
        if name == "wait":
            end = time.time() + min(float(args.get("duration", 1)), 15)
            while time.time() < end:
                self._check()
                time.sleep(0.1)
            return self._result(tu, "OK")

        # Everything below sends input, so the person's app must have focus, not this bar.
        if name in ("type", "key", "hold_key"):
            self.env.focus_target()
        if name in ("left_click", "right_click", "middle_click", "double_click", "triple_click"):
            coord = args.get("coordinate")
            x, y = self._xy(coord) if coord else (None, None)
            btn = {"right_click": BTN_RIGHT, "middle_click": BTN_MIDDLE}.get(name, BTN_LEFT)
            count = {"double_click": 2, "triple_click": 3}.get(name, 1)
            self.env.status("Кликвам…")
            vin.click(x, y, btn=btn, count=count, mods=text)
        elif name == "left_click_drag":
            x0, y0 = self._xy(args["start_coordinate"])
            x1, y1 = self._xy(args["coordinate"])
            vin.drag(x0, y0, x1, y1, mods=text)
        elif name == "mouse_move":
            vin.glide(*self._xy(args["coordinate"]))
        elif name == "left_mouse_down":
            vin.button(BTN_LEFT, True)
        elif name == "left_mouse_up":
            vin.button(BTN_LEFT, False)
        elif name == "scroll":
            coord = args.get("coordinate")
            x, y = self._xy(coord) if coord else (None, None)
            vin.scroll(args["scroll_direction"], int(args.get("scroll_amount", 3)), x, y, mods=text)
        elif name == "type":
            self.env.status("Пиша…")
            desktop.paste_text(vin, text or "", self.env.target_info())
        elif name == "key":
            combo = (text or "").strip()
            if combo.lower().replace(" ", "") in RISKY_KEYS:
                self._risky(f"Да натисна {combo}? Това може да затвори или изтрие нещо.")
            self.env.status(f"Натискам {combo}…")
            vin.press(combo, int(args.get("repeat", 1)))
        elif name == "hold_key":
            vin.hold(text or "", float(args.get("duration", 1)))
        else:
            raise RuntimeError(f"{name} is not supported here")
        time.sleep(0.15)
        return self._result(tu, "OK")
