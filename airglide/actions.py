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
# What changes something on the screen: held while they are still talking (see hold_while_speaking).
ACTING = {"click", "click_element", "drag", "mouse_move", "scroll", "type", "type_text", "key", "hold_key",
          "open_url", "open_app", "switch_to_app", "steps", "left_click_drag", "left_mouse_down",
          "left_mouse_up", *CLICKS}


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
        args = dict(args or {})
        look = bool(args.pop("screenshot_after", False))
        if name in ACTING:
            self.hold_while_speaking()
        parts = self._do(name, args)
        if look:
            time.sleep(0.35)   # let the app redraw
            s = self.take_shot()
            parts = parts + [("image", s.jpeg), ("text", f"Screenshot after it, {s.width}×{s.height} px.")]
        return parts

    def hold_while_speaking(self) -> None:
        """They chose "act when I stop talking": the model may think ahead while they talk, but
        nothing happens on the screen until the microphone is off. If they said more meanwhile,
        the model hears it first and this action is not done."""
        get = self.env.dictation
        st = _safe_call(get)
        if not st or not st.get("hold"):
            return
        waited, began = False, time.time()
        while st and st.get("active") and st.get("hold"):
            if not waited:
                self.env.status("Готов съм — действам, щом спреш да говориш…")
                waited = True
            self.check()
            if time.time() - began > MAX_WAIT:
                break
            time.sleep(0.08)
            st = _safe_call(get)
        if waited:
            time.sleep(0.3)   # a phrase recognised just now reaches the request
            st = _safe_call(get)
        if st and st.get("unread"):
            raise ToolError("Not done: the person said more before this ran. Their newer words arrive as "
                            "[more] / [done speaking]: read them and act on the whole request.")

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
            w = desktop.open_url(args["url"], stop=self.cancel)
            self.check()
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
        if name == "find_elements":
            return [("text", self._find_elements(args))]
        if name == "read_text":
            return [("text", self._read_text(args))]
        if name == "clipboard":
            if args.get("text") is not None:
                desktop.clipboard_set(str(args["text"]).encode())
                return [("text", "Copied to the clipboard.")]
            data = desktop.clipboard_get() or b""
            got = data.decode("utf-8", "replace")
            return [("text", f"The clipboard holds:\n{got[:20000]}" if got.strip() else "The clipboard is empty.")]
        if name == "t3_read":
            from . import context
            self.env.status("Чета чата в T3 Code…")
            try:
                return [("text", context.t3_read(args.get("thread") or "current", args.get("messages") or 12))]
            except Exception as e:
                raise ToolError(str(e))
        if name == "click_element":
            return self._click_element(args)
        if name == "steps":
            return self._steps(args)
        if name == "laptop_context":
            from . import context
            wins = [w for w in kwin.windows() if not desktop.is_own(w)]
            return [("text", context.snapshot(wins))]
        if name == "t3_wait":
            from . import context
            minutes = max(1.0, min(float(args.get("minutes") or 60), 60.0))
            started = time.time()

            def said_more():
                st = _safe_call(self.env.dictation)
                return self.cancel.is_set() or bool(st and st.get("unread"))

            def waiting(title, secs, latest=""):
                line = f"Чакам T3 Code: «{title[:40]}» ({int(secs // 60)}:{int(secs % 60):02d})"
                latest = " ".join((latest or "").split())
                self.env.status(line + (f" — агентът: {latest[-160:]}…" if latest else "…"))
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
            self.check()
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
            self.check()
        if name in CLICKS or name == "click" or name in ("left_click_drag", "drag"):
            self._not_on_protected(name, args)
            self.check()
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
            vin.scroll(direction, amount, x, y, mods=text or args.get("modifiers") or None, stop=self.cancel)
            self.check()
        elif name in ("type", "type_text"):
            self.env.status("Пиша…")
            desktop.paste_text(vin, text or "", into)
        elif name == "key":
            combo = (text or args.get("combo") or "").strip()
            if combo.lower().replace(" ", "") in RISKY_KEYS:
                self.risky(f"Да натисна {combo}? Това може да затвори или изтрие нещо.")
            self.env.status(f"Натискам {combo}…")
            self.check()
            vin.press(combo, int(args.get("repeat", 1)), stop=self.cancel)
            self.check()
        elif name == "hold_key":
            vin.hold(text or "", float(args.get("duration", 1)), stop=self.cancel)
            self.check()
        else:
            raise ToolError(f"{name} is not supported here")
        time.sleep(0.15)
        if into:
            what = "Typed" if name in ("type", "type_text") else "Pressed"
            return [("text", f"{what} into {into.get('app')} — \"{into.get('title', '')[:80]}\".")]
        return [("text", "OK")]

    # ------------------------------------------------------------ by name (accessibility tree)
    def _window_for(self, window: str | None, acting: bool) -> dict:
        if window:
            w = desktop.find_window(window, allow_protected=True)
            if not w:
                raise ToolError(f"No open window matches '{window}'.")
        else:
            act = kwin.active_window()
            w = act if act and not desktop.is_own(act) and not desktop.is_protected(act) else None
            if w is None and self._t3_ok() and desktop.is_protected(act):
                w = act
            w = w or self.env.focus_target()
            if not w:
                raise ToolError("No window to look in; pass window.")
        if acting and desktop.is_protected(w) and not self._t3_ok():
            if window and desktop.names_protected(window):
                self.t3_for = self._request()   # they named T3 Code
            else:
                raise ToolError("Not clicked: that is T3 Code. " + desktop.PROTECTED_MSG)
        return w

    def _read_text(self, args: dict) -> str:
        from . import a11y
        if not a11y.available():
            raise ToolError("The accessibility tree is not available here; take a screenshot instead.")
        w = self._window_for(args.get("window"), acting=False)
        self.env.status("Чета текста на екрана…")
        text = a11y.text_of(w, limit=int(args.get("max_chars") or 12000), whole_page=bool(args.get("whole_page")))
        where = f"{w.get('app')}: \"{w.get('title', '')[:80]}\""
        if not text.strip():
            raise ToolError(f"{where} shows no readable text through accessibility; take a screenshot instead.")
        return f"Text of {where}:\n{text}"

    def _find_elements(self, args: dict) -> str:
        from . import a11y
        if not a11y.available():
            raise ToolError("The accessibility tree is not available here; take a screenshot instead.")
        w = self._window_for(args.get("window"), acting=False)
        self.env.status("Чета бутоните…")
        query = (args.get("query") or "").strip()
        elems = a11y.find(w, query) if query else a11y.elements(w)
        to_image = None
        if self.shot is not None:
            to_image = self.shot.to_image
        head = f"In {w.get('app')} \"{w.get('title', '')[:60]}\""
        if not elems:
            return (f"{head}: nothing" + (f" named like '{query}'" if query else "") + " in its accessibility "
                    "tree (some apps only expose it after a restart). Take a screenshot instead.")
        where = "screenshot pixels" if to_image else "desktop pixels (no screenshot taken yet)"
        return f"{head}, positions in {where}:\n" + a11y.describe(elems, to_image, limit=60 if query else 150)

    def _click_element(self, args: dict) -> list:
        from . import a11y
        if not a11y.available():
            raise ToolError("The accessibility tree is not available here; use a screenshot and click.")
        w = self._window_for(args.get("window"), acting=True)
        name = args["name"]
        self.env.status(f"Търся „{name[:40]}“…")
        found = a11y.find(w, name, args.get("role"))
        if not found:
            raise ToolError(f"Nothing named like '{name}' in {w.get('app')} \"{w.get('title', '')[:60]}\" "
                            "(its accessibility tree may be empty until the app restarts). "
                            "Take a screenshot and click by position instead.")
        i = int(args.get("index") or 1) - 1
        if i >= len(found):
            raise ToolError(f"Only {len(found)} match(es) for '{name}'.")
        e = found[i]
        self.check()                # „Спри“ while it was being looked for: nothing gets pressed
        if kwin.active_window() is None or kwin.active_window().get("id") != w["id"]:
            kwin.activate(w["id"])
            time.sleep(0.1)
        self.env.status(f"Натискам „{e.name[:40]}“…")
        self.check()
        how = "pressed"
        if e.role in a11y.FIELDS:
            if not a11y.focus(e):
                self.env.vin.click(e.x, e.y)
            how = "focused (type_text next)"
        elif not a11y.press(e):
            if not a11y.in_window(e, w):
                raise ToolError(f"{e.label()} is there, but scrolled out of view. Scroll to it (or type to filter), "
                                "then try again.")
            self.env.vin.click(e.x, e.y)
            how = "clicked"
        time.sleep(0.15)
        others = [o.label() for o in found[1:4] if o is not e]
        more = f" Other matches: {', '.join(others)} (pass index to pick one)." if others and i == 0 else ""
        return [("text", f"{e.label()} {how} in {w.get('app')}.{more}")]

    def _steps(self, args: dict) -> list:
        """Several actions in a row in one call; stops at the first that fails."""
        done, parts = [], []
        for n, step in enumerate(args.get("steps") or [], 1):
            self.check()
            tool = step.get("tool", "")
            if tool in ("steps", "t3_wait", "t3_start_task", "t3_send", "confirm_with_user"):
                raise ToolError(f"Step {n}: {tool} can't be used inside steps; call it on its own.")
            try:
                out = self._do(tool, dict(step.get("args") or {}))
            except ToolError as e:
                raise ToolError("; ".join(done + [f"step {n} ({tool}) failed: {e}"]) + ". Later steps not done.")
            texts = [v for k, v in out if k == "text"]
            parts += [p for p in out if p[0] == "image"]
            done.append(f"{n}. {tool}: {(texts[0] if texts else 'OK')[:160]}")
        return [("text", "\n".join(done) or "No steps.")] + parts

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
        w = (desktop.wait_for_window(app.name, timeout=10, stop=self.cancel)
             or desktop.wait_for_window(name, 2, stop=self.cancel))
        self.check()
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
