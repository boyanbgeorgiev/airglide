"""What Claude can do on the desktop, shared by both backends (API and Claude Code).

Executor.do(name, args) runs one action and returns a list of parts:
("text", str) or ("image", jpeg bytes). It raises ToolError for a result the
model should see as an error, and Cancelled when the person pressed stop.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable

from . import desktop, kwin
from .commands import RISKY_KEYS
from .inputdev import BTN_LEFT, BTN_MIDDLE, BTN_RIGHT, VirtualInput


class ToolError(Exception):
    pass


class Cancelled(Exception):
    pass


@dataclass
class Env:
    """What the actions need from the app around them. Callbacks are thread-safe."""
    vin: VirtualInput
    desktop_w: int
    desktop_h: int
    status: Callable[[str], None]
    confirm: Callable[[str], bool]
    point: Callable[[float, float, str], None]
    focus_target: Callable[[], dict | None]   # puts keyboard focus back on the person's app
    target_info: Callable[[], dict | None]
    # The dictation of the request being worked on: {"active", "phrases", "quiet", "recognising",
    # "unread", "pause"}, or None when there is none to wait for.
    dictation: Callable[[], dict | None] | None = None
    request_id: Callable[[], object] | None = None   # changes with each new request


# Computer toolset member names -> the same action under the Claude Code (MCP) names.
CLICKS = {"left_click": (BTN_LEFT, 1), "right_click": (BTN_RIGHT, 1), "middle_click": (BTN_MIDDLE, 1),
          "double_click": (BTN_LEFT, 2), "triple_click": (BTN_LEFT, 3)}


MAX_WAIT = 600.0


class Executor:
    def __init__(self, env: Env, confirm_risky: bool = True, max_edge: int = desktop.MAX_EDGE,
                 max_tokens: int = desktop.MAX_TOKENS):
        self.env = env
        self.confirm_risky = confirm_risky
        self.max_edge = max_edge
        self.max_tokens = max_tokens
        self.shot: desktop.Shot | None = None
        self.shots = 0
        self.cancel = threading.Event()
        self.confirmed = False   # one approval covers the rest of the request
        self.t3_for = _NONE  # the request in which T3 Code was named, so it may be worked in

    # ------------------------------------------------------------ helpers
    def check(self) -> None:
        if self.cancel.is_set():
            raise Cancelled()

    def take_shot(self) -> desktop.Shot:
        self.shot = desktop.screenshot(self.env.desktop_w, self.env.desktop_h,
                                       max_tokens=self.max_tokens, max_edge=self.max_edge)
        self.shots += 1
        return self.shot

    def xy(self, x, y) -> tuple[float, float]:
        if self.shot is None:
            self.take_shot()
        return self.shot.to_desktop(float(x), float(y))

    def risky(self, what: str) -> None:
        if not self.confirm_risky or self.confirmed:
            return
        if not self.env.confirm(what):
            raise ToolError("The person declined this action. Do not retry it; ask what they want instead.")
        self.confirmed = True

    # ------------------------------------------------------------ actions
    def do(self, name: str, args: dict) -> list:
        return self._do(name, args)

    def wait_for_dictation(self, what: str) -> str:
        """Hold a send until the person has finished dictating it.

        Done means the microphone is off, or they have been quiet for a clear pause with nothing
        left to recognise. If more was said meanwhile (or pieces are still unread), the message
        the model wrote is incomplete: nothing is sent and the model is told to rewrite it.
        """
        get = self.env.dictation
        st = _safe_call(get)
        if not st:
            return "No dictation is going on."
        start, began, waited = st["phrases"], time.time(), False
        while st and st["active"] and (st["recognising"] or st["quiet"] < st["pause"]):
            if not waited:
                self.env.status("Ще го пратя, щом довършиш съобщението…")
                waited = True
            self.check()
            if time.time() - began > MAX_WAIT:
                raise ToolError(f"Nothing was {what}: they have been talking for {int(MAX_WAIT / 60)} minutes. "
                                "Wait for [done speaking].")
            time.sleep(0.2)
            st = _safe_call(get) or st
        if waited:
            time.sleep(0.4)   # a phrase recognised just now reaches the request
            st = _safe_call(get) or st
        if st["phrases"] > start or st["unread"]:
            raise ToolError(
                f"Nothing was {what}: the person was still dictating and said more after you wrote this "
                "message. Their newer words arrive as [more] / [done speaking] messages: read them, then "
                "send the complete message once, with everything they said. If nothing is to be done "
                "until then, reply WAITING.")
        if not st["active"]:
            return "They have finished dictating."
        return f"They paused for {st['quiet']:.0f} s with nothing new."

    def _do(self, name: str, args: dict) -> list:
        self.check()
        vin = self.env.vin
        text = args.get("text")
        if name == "screenshot":
            self.env.status("Гледам екрана…")
            s = self.take_shot()
            return [("image", s.jpeg), ("text", f"Screenshot of the whole desktop, {s.width}×{s.height} px.")]
        if name == "zoom":
            if self.shot is None:
                self.take_shot()
            region = args.get("region") or [args["x0"], args["y0"], args["x1"], args["y1"]]
            return [("image", desktop.zoom(region, self.shot))]
        if name == "cursor_position":
            x, y = kwin.cursor()
            if self.shot is None:
                self.take_shot()
            ix, iy = self.shot.to_image(x, y)
            return [("text", f"X={ix}, Y={iy}")]
        if name == "wait":
            end = time.time() + min(float(args.get("duration", args.get("seconds", 1))), 15)
            while time.time() < end:
                self.check()
                time.sleep(0.1)
            return [("text", "OK")]
        if name == "open_url":
            self.t3_for = _NONE
            self.env.status("Отварям в Zen…")
            w = desktop.open_url(args["url"])
            if not w:
                raise ToolError("The browser did not open a window.")
            time.sleep(0.6)
            act = kwin.active_window() or w
            return [("text", f"Opened {desktop.normalize_url(args['url'])} in a new tab of {act.get('app')}: "
                             f"\"{act.get('title', '')[:80]}\". Take a screenshot to see the page.")]
        if name in ("open_app", "switch_to_app") and desktop.names_protected(args["name"]):
            return self._to_t3(args["name"])
        if name == "open_app":
            self.t3_for = _NONE
            return self._open_app(args["name"])
        if name == "switch_to_app":
            self.t3_for = _NONE
            w = desktop.find_window(args["name"])
            if not w:
                raise ToolError(f"No open window matches '{args['name']}'.")
            kwin.activate(w["id"])
            return [("text", f"Switched to {w.get('app')}: \"{w['title']}\".")]
        if name == "list_windows":
            shot = self.shot or self.take_shot()
            lines = []
            for w in kwin.windows():
                if desktop.is_own(w):
                    continue
                x, y = shot.to_image(w["x"], w["y"])
                x2, y2 = shot.to_image(w["x"] + w["w"], w["y"] + w["h"])
                lines.append(f"- {w['app']}: \"{w['title']}\"{' (active)' if w['active'] else ''}"
                             f"{' (minimized)' if w['minimized'] else ''} at [{x},{y},{x2},{y2}]")
            return [("text", "\n".join(lines) or "No windows are open.")]
        if name == "point_at":
            x, y = self.xy(args["x"], args["y"])
            self.env.point(x, y, args.get("label", ""))
            return [("text", "Shown.")]
        if name == "wait_until_done_speaking":
            return [("text", self.wait_for_dictation("sent") + " Go ahead and send.")]
        if name == "confirm_with_user":
            if not self.confirm_risky:   # they turned confirmations off: approved without asking
                return [("text", "approved")]
            ok = self.env.confirm(args["question"])
            self.confirmed = ok
            return [("text", "approved" if ok else "declined")]
        if name == "laptop_context":
            from . import context
            wins = [w for w in kwin.windows() if not desktop.is_own(w)]
            return [("text", context.snapshot(wins))]
        if name == "t3_wait":
            from . import context
            minutes = max(1.0, min(float(args.get("minutes") or 20), 60.0))
            started = time.time()

            def said_more():
                st = _safe_call(self.env.dictation)
                return self.cancel.is_set() or bool(st and st.get("unread"))

            def waiting(title, secs):
                self.env.status(f"Чакам T3 Code: «{title[:40]}» ({int(secs // 60)}:{int(secs % 60):02d})…")
            # Show that thread in T3 Code so they can watch it work (once per thread).
            shown = getattr(self, "t3_shown", set())
            if args["thread"] not in shown:
                try:
                    context.t3_open(args["thread"])
                    shown.add(args["thread"])
                    self.t3_shown = shown
                except Exception:
                    pass   # watching is a nicety; waiting still works
            try:
                out = context.t3_wait(args["thread"], timeout=minutes * 60, should_stop=said_more, on_wait=waiting)
            except Exception as e:
                raise ToolError(str(e))
            self.check()
            return [("text", out)]
        if name in ("t3_start_task", "t3_send"):
            from . import context
            where = args.get("project") or args.get("thread") or ""
            what = "започна задача в T3 Code" if name == "t3_start_task" else "пратя съобщение в T3 Code"
            self.wait_for_dictation("sent to T3 Code")
            if self.confirm_risky and not self.env.confirm(f"Да {what} ({where}): „{args['message'][:140]}“?"):
                return [("text", "declined")]
            try:
                if name == "t3_start_task":
                    return [("text", context.t3_start(args["project"], args["message"]))]
                return [("text", context.t3_send(args["thread"], args["message"]))]
            except Exception as e:
                raise ToolError(str(e))

        # Everything below sends input, so the person's app must have focus, not the bar.
        into = None
        if name in ("type", "type_text", "key", "hold_key"):
            into = self._focus_for_input(args.get("window"))
        if name in CLICKS or name == "click" or name in ("left_click_drag", "drag"):
            self._not_on_protected(name, args)
        if name in CLICKS or name == "click":
            if name == "click":
                btn = {"right": BTN_RIGHT, "middle": BTN_MIDDLE}.get(args.get("button", "left"), BTN_LEFT)
                count = int(args.get("clicks", 1))
                x, y = self.xy(args["x"], args["y"])
                mods = args.get("modifiers") or None
            else:
                btn, count = CLICKS[name]
                coord = args.get("coordinate")
                x, y = self.xy(*coord) if coord else (None, None)
                mods = text
            self.env.status("Кликвам…")
            vin.click(x, y, btn=btn, count=count, mods=mods)
        elif name in ("left_click_drag", "drag"):
            if name == "drag":
                x0, y0 = self.xy(args["from_x"], args["from_y"])
                x1, y1 = self.xy(args["to_x"], args["to_y"])
            else:
                x0, y0 = self.xy(*args["start_coordinate"])
                x1, y1 = self.xy(*args["coordinate"])
            vin.drag(x0, y0, x1, y1, mods=text)
        elif name == "mouse_move":
            coord = args.get("coordinate") or (args["x"], args["y"])
            vin.glide(*self.xy(*coord))
        elif name == "left_mouse_down":
            vin.button(BTN_LEFT, True)
        elif name == "left_mouse_up":
            vin.button(BTN_LEFT, False)
        elif name == "scroll":
            coord = args.get("coordinate")
            if coord is None and args.get("x") is not None:
                coord = (args["x"], args["y"])
            x, y = self.xy(*coord) if coord else (None, None)
            direction = args.get("scroll_direction") or args.get("direction", "down")
            amount = int(args.get("scroll_amount", args.get("amount", 3)))
            vin.scroll(direction, amount, x, y, mods=text or args.get("modifiers") or None)
        elif name in ("type", "type_text"):
            self.env.status("Пиша…")
            desktop.paste_text(vin, text or "", into)
        elif name == "key":
            combo = (text or args.get("combo") or "").strip()
            if combo.lower().replace(" ", "") in RISKY_KEYS:
                self.risky(f"Да натисна {combo}? Това може да затвори или изтрие нещо.")
            self.env.status(f"Натискам {combo}…")
            vin.press(combo, int(args.get("repeat", 1)))
        elif name == "hold_key":
            vin.hold(text or "", float(args.get("duration", 1)))
        else:
            raise ToolError(f"{name} is not supported here")
        time.sleep(0.15)
        if into:
            what = "Typed" if name in ("type", "type_text") else "Pressed"
            return [("text", f"{what} into {into.get('app')} — \"{into.get('title', '')[:80]}\".")]
        return [("text", "OK")]

    def _not_on_protected(self, name: str, args: dict) -> None:
        """Clicks and drags must not land in T3 Code."""
        if name in ("left_click_drag",):
            coord = args.get("start_coordinate")
        elif name == "drag":
            coord = (args.get("from_x"), args.get("from_y"))
        elif name == "click":
            coord = (args.get("x"), args.get("y"))
        else:
            coord = args.get("coordinate")
        if coord and coord[0] is not None:
            x, y = self.xy(*coord)
        else:
            x, y = kwin.cursor()
        if desktop.is_protected(desktop.window_at(x, y)) and not self._t3_ok():
            raise ToolError("Not clicked: that point is on T3 Code. " + desktop.PROTECTED_MSG)

    def _focus_for_input(self, window: str | None) -> dict:
        """Bring the window that should get keys to the front and check that it is there.

        Keys and pasted text go to whatever KWin has active, so nothing is sent until the active
        window is the intended one: the named window, or else the one the person/assistant last
        worked in (never Airglide's own bar, never T3 Code: if that is all there is, the browser).
        """
        if window:
            named_t3 = desktop.names_protected(window)
            want = desktop.find_window(window, allow_protected=named_t3)
            if not want:
                raise ToolError(f"No open window matches '{window}'. Nothing was typed.")
            self.t3_for = self._request() if named_t3 else _NONE
            kwin.activate(want["id"])
            time.sleep(0.1)
        elif self._t3_ok() and desktop.is_protected(kwin.active_window()):
            want = kwin.active_window()   # they asked for T3 Code and it is in front
        else:
            want = self.env.focus_target()
            if desktop.is_protected(want) or desktop.is_own(want):
                want = None
            if not want and desktop.is_protected(kwin.active_window()):
                want = desktop.browser_window()   # browser tasks belong in Zen, never in T3 Code
                if not want:
                    raise ToolError("Nothing was typed: T3 Code is in front. " + desktop.PROTECTED_MSG)
            if want:
                kwin.activate(want["id"])
        act = None
        for _ in range(5):
            act = kwin.active_window()
            if (act and not desktop.is_own(act)
                    and (not desktop.is_protected(act) or (desktop.is_protected(want) and self._t3_ok()))
                    and (not want or act["id"] == want["id"])):
                return act
            if want:
                kwin.activate(want["id"])
            time.sleep(0.12)
        front = f"{act.get('app')} (\"{act.get('title', '')[:60]}\")" if act else "nothing"
        aim = f"{want.get('app')} (\"{want.get('title', '')[:60]}\")" if want else "the right window"
        raise ToolError(f"Nothing was typed: {front} is in front instead of {aim}. "
                        "Bring the right window to the front (switch_to_app) or pass window.")

    def _request(self):
        return _safe_call(self.env.request_id) if self.env.request_id else None

    def _t3_ok(self) -> bool:
        """T3 Code was named in this request, so working in it is what they asked for."""
        return self.t3_for is not _NONE and self.t3_for == self._request()

    def _to_t3(self, name: str) -> list:
        w = desktop.find_window(name, allow_protected=True)
        if not w:
            return self._open_app(name)
        kwin.activate(w["id"])
        self.t3_for = self._request()
        return [("text", f"Switched to {w.get('app')}: \"{w['title']}\". Keys and clicks may go to T3 Code "
                         "for the rest of this request.")]

    def _open_app(self, name: str) -> list:
        self.env.status(f"Отварям {name}…")
        w = desktop.find_window(name)
        if w:
            kwin.activate(w["id"])
            return [("text", f"Already open; brought {w.get('app')}: \"{w['title']}\" to the front.")]
        app = desktop.find_app(name)
        if not app:
            raise ToolError(f"No installed app matches '{name}'.")
        desktop.launch(app)
        w = desktop.wait_for_window(app.name, timeout=10) or desktop.wait_for_window(name, 2)
        if w:
            kwin.activate(w["id"])
            if desktop.is_protected(w):
                self.t3_for = self._request()
        return [("text", f"Started {app.name}." + ("" if w else " Its window has not appeared yet."))]


_NONE = object()


def _safe_call(fn):
    if fn is None:
        return None
    try:
        return fn()
    except Exception:
        return None
