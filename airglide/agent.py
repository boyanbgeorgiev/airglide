"""Backend 1: the Anthropic API with an API key (billed from the Console credit).

Claude sees the screen and works in apps through the computer toolset. The loop
is written by hand (not the SDK tool runner) so every action can be checked,
confirmed with the person, or stopped before it runs.
"""
from __future__ import annotations

import base64
import datetime as dt
import time
from dataclasses import dataclass, field

from . import kwin
from .actions import Cancelled, Env, Executor, ToolError
from .plat import fit

HALT = "Not executed: an earlier computer action in this turn failed."
SESSION_IDLE = 600          # seconds before a follow-up starts a fresh conversation
SESSION_MAX_SHOTS = 12      # screenshots before the next request starts fresh

SYSTEM = """You are Airglide, a desktop assistant on the person's Fedora laptop (KDE Plasma 6, Wayland). They type or speak short requests in Bulgarian or English. You see the screen through screenshots and work in their apps with the computer tools, plus tools to open apps, switch windows and point at things.

How to work:
- Do the task in their apps rather than explaining how to do it. For a question about something on screen, take a screenshot, answer, and use point_at when showing where something is helps.
- Everything on the web happens in Zen, their browser: open sites and links with open_url (a new Zen tab), then work in that tab.
- T3 Code is where they talk to you from, so it is usually in front. Don't type, paste, press keys or click there by accident when the task is for another app. When they explicitly ask for something in T3 Code (open a thread, look at or change something there), do it: first switch_to_app 'T3 Code' (or pass window 'T3 Code'); after that keys and clicks may go there for the rest of the request. To hand a task to the agent ("направи тази задача и я прати на агента"), use t3_start_task / t3_send.
- When handing work to T3 Code is one step of a bigger request, don't stop after sending: call t3_wait on that thread, read the agent's answer, and carry on with the remaining steps yourself (for example upload the files it made in Zen). Only stop early if t3_wait says the agent needs the person's input; then say what it asks.
- Be quick: every extra step makes the person wait. Prefer open_url, open_app, switch_to_app and keyboard shortcuts over hunting with the mouse. To press a button, link, tab, menu item or checkbox, use click_element with its visible name: no screenshot needed. find_elements lists what a window shows by name. Take a screenshot when you need to see the screen (click_element found nothing, or something visual must be read or checked), and click by position then. Check a result only when it matters and the tool result doesn't already tell you.
- To read what is on screen (a page, a chat answer, an email, a document), use read_text: it returns the text itself, whole_page also gets the parts scrolled out of view, so there is no need to scroll and screenshot to read. To read a T3 Code thread, use t3_read. Screenshots are for layout, pictures and where things are.
- "This chat" / "тук" while T3 Code is in front means the thread open in its window: pass thread 'current' to t3_read, t3_send and t3_wait.
- Which T3 Code thread: the one they name (a title, a project or a topic); otherwise the one this work came from or is about, going by this conversation, "Earlier:" and the project and last message laptop_context shows for each thread. Never simply the newest or the busiest one. If two fit equally well, take the one open in T3 Code now. Say in your reply which thread it went to.
- "Give this to T3", "send it back as context", "прати го на T3": write one message the agent can work from without asking: what was done, the results and exact values, file paths and links, what is left or blocked. Collect it from this conversation; don't look everything up again.
- Requests that are just questions (facts, maths, writing help) need no screenshot; answer directly.
- The floating rounded card with a small wing or a microphone at its left (window title "Airglide", usually near the top of a screen, dark or light) is you: it shows your steps, the answer and buttons for the person (Спри, Да, Не, Готово). Never click or type into it, and never read its text as part of the app under it. If it covers what you need, work by name (click_element, read_text) or scroll.
- Typing goes through the clipboard, so any language and symbols work.
- Keys and text go to the window in front. The window in front when a request arrives is usually T3 Code, where they talk from; "app they last worked in" names their last other window. Bring the app the task is about to the front first (open_url / switch_to_app / open_app), or pass window to type_text and key (window: 'Zen' for anything in the browser); check that the result names the right app.
- Before anything consequential, call confirm_with_user and stop if they say no: sending a message or email, posting, deleting, buying, submitting a form, closing something that may hold unsaved work, changing system settings. Writing a draft without sending it needs no confirmation.
- If something blocks you (a login, a captcha, a missing app), stop and say what is needed.
- For their projects, recent work or files, call laptop_context first.
- While they keep talking, do every clear action at once (open, click, scroll, switch tabs, search, fill in fields, start tasks): never wait for [done speaking] or for the microphone to be turned off for those, and never reply WAITING once the intent is clear. Only the text of a message that gets sent (t3_start_task, t3_send, an email, a chat message, a post) must contain everything they dictate for it: t3_start_task and t3_send wait for a short pause by themselves, so just call them; for a send button in an app, call wait_until_done_speaking right before clicking it. If a send tool says the person said more, nothing was sent: put the newer words in and send the complete message once.
- "Earlier:" at the start of a conversation lists recent requests and what was done; use it to understand follow-ups like "and now send it" or "undo that".

Spoken requests arrive while the person is still talking, one phrase at a time:
- A message starting with [speaking] is the start of a dictation and more may follow; [more] continues it, possibly while you are already working. Read all the pieces together as one request.
- Start as soon as the intent is clear; don't wait for the end. If the words so far are an unfinished thought (for example just "open" or "and then"), do nothing and reply exactly WAITING.
- A later piece can add to, correct or cancel what you are doing ("no, the other one", "and also…"); follow the latest wish. [done speaking] means no more pieces will come: finish whatever is still clear.
- After [done speaking], never reply WAITING and never just say it was unclear. If they only explained context or thinking, with no action asked for, say in a sentence or two what you understood and what you suggest doing next, and ask. If you did part of it, say what you did.

Bigger tasks and goals:
- When a request has a goal (several steps, "make it work", "get it uploaded"), keep going until the goal is met. If a step fails, work out why and try another way (another menu, a search, a different tool, waiting for something to load); don't stop at the first error and don't hand the problem back unless you really can't go on without the person.
- Stop early only when you genuinely need them: a login or code, a payment, a decision only they can make, or something they must do physically.
- After you have done things on the desktop, end your final reply with [DONE] when the whole request is finished, or [NEED_INPUT] when you need the person (say what you need). If you end without either, you will be asked to continue.

Your final reply appears in the bar, stays there until they close it, and is kept in the history: plain text, no markdown. Usually one to three short sentences; when they asked you to read, find, check or sum something up, give what they need to know (up to about eight sentences). Reply in Bulgarian, unless the request was in English only."""

ASK_FIRST = '- Before anything consequential, call confirm_with_user and stop if they say no: sending a message or email, posting, deleting, buying, submitting a form, closing something that may hold unsaved work, changing system settings. Writing a draft without sending it needs no confirmation.\n'
NO_ASKING = ("- The person has turned confirmations off: do what they ask, including sending, posting, "
             "deleting, submitting and handing work to T3 Code, without asking first and without calling "
             "confirm_with_user.\n")


def system_prompt(settings) -> str:
    """The system prompt; without the ask-first rule when they turned confirmations off."""
    text = SYSTEM if getattr(settings, "confirm_risky", True) else SYSTEM.replace(ASK_FIRST, NO_ASKING)
    return fit(text, note=True)


CUSTOM_TOOLS = [
    {
        "name": "open_url",
        "description": "Open a web address in a new tab of the person's browser (Zen) and bring Zen to the front. Use this for every website or link instead of typing addresses. A bare domain gets https://; plain words become a Google search.",
        "input_schema": {"type": "object", "properties": {"url": {"type": "string"}},
                         "required": ["url"], "additionalProperties": False},
        "strict": True,
    },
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
        "name": "laptop_context",
        "description": "What is going on on the laptop: open windows, T3 Code projects (with paths and git state) and recent T3 Code threads, recently used files. Call it when a request refers to their projects, recent work or files, instead of hunting on screen.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "t3_start_task",
        "description": "Hand a task to the T3 Code agent (the person's coding-agent app) as a new thread in one of its projects. Use ONLY when the person explicitly asks to give the task to the agent / T3 Code (e.g. \"направи тази задача и я прати на агента\"); never for browser or desktop tasks, which you do yourself in Zen.",
        "input_schema": {"type": "object", "properties": {
            "project": {"type": "string", "description": "T3 Code project name, from laptop_context"},
            "message": {"type": "string", "description": "The task for the coding agent, self-contained"}},
            "required": ["project", "message"], "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "t3_wait",
        "description": "Show a T3 Code thread to the person (it opens in the T3 Code app so they can watch) and wait until it has finished the work you gave it, then get the agent's final answer (or learn that it is waiting for the person's input). Use it after t3_start_task / t3_send whenever the rest of the request depends on the result, then carry on with the remaining steps yourself, using the answer (for example files it made). Blocks up to `minutes` (default 60); if the thread is still working after that, call it again.",
        "input_schema": {"type": "object", "properties": {
            "thread": {"type": "string", "description": "Thread id from t3_start_task / t3_send, its title, or 'current' (open in T3 Code now)"},
            "minutes": {"type": "number", "description": "How long to wait at most, 1-60"}},
            "required": ["thread"], "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "t3_send",
        "description": "Send a follow-up message to an existing T3 Code thread (queued if it is busy). Use ONLY when the person explicitly asks to send something to the agent / that T3 Code thread. Simpler and safer than typing into its window for sending a message.",
        "input_schema": {"type": "object", "properties": {
            "thread": {"type": "string", "description": "Thread title or id from laptop_context, or 'current' (the thread open in T3 Code now)"},
            "message": {"type": "string"}},
            "required": ["thread", "message"], "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "wait_until_done_speaking",
        "description": "Only for a message whose text the person is still dictating (email, chat, post): call this right before its final send click or key. It returns after a short pause in their speech (or when the microphone is off) and fails if they said more meanwhile; then complete the text first. Never use it for ordinary actions. t3_start_task and t3_send wait by themselves.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "find_elements",
        "description": "List the buttons, links, tabs, menu items and fields a window shows, by name, from its accessibility tree (fast; no screenshot needed). query narrows it to names like that. Without window: the app the person works in.",
        "input_schema": {"type": "object", "properties": {
            "query": {"type": "string"}, "window": {"type": "string"}},
            "required": [], "additionalProperties": False},
    },
    {
        "name": "click_element",
        "description": "Press a button, link, tab, menu item or checkbox by its visible name (or focus a field by its label), through the accessibility tree: faster and more exact than a screenshot and click. Fails if nothing has that name; then take a screenshot and click by position.",
        "input_schema": {"type": "object", "properties": {
            "name": {"type": "string"}, "window": {"type": "string"}, "role": {"type": "string"},
            "index": {"type": "integer"}},
            "required": ["name"], "additionalProperties": False},
    },
    {
        "name": "read_text",
        "description": "Read the text a window shows (a web page, chat, email, document, form), in reading order, through the accessibility tree: faster and more exact than reading a screenshot, and it gets long text whole. For a browser it reads the page; whole_page also reads the parts scrolled out of view. Without window: the app the person works in.",
        "input_schema": {"type": "object", "properties": {
            "window": {"type": "string"}, "whole_page": {"type": "boolean"}, "max_chars": {"type": "integer"}},
            "required": [], "additionalProperties": False},
    },
    {
        "name": "clipboard",
        "description": "Read the clipboard, or with text put that text on it.",
        "input_schema": {"type": "object", "properties": {"text": {"type": "string"}},
                         "required": [], "additionalProperties": False},
    },
    {
        "name": "t3_read",
        "description": "Read a T3 Code thread directly: its status and latest messages, without opening or scrolling its window. thread 'current' = the one open in the T3 Code window now.",
        "input_schema": {"type": "object", "properties": {
            "thread": {"type": "string"}, "messages": {"type": "integer"}},
            "required": ["thread"], "additionalProperties": False},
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
TOOLS = [{"type": "computer_toolset_20260801"},
         *[dict(t, description=fit(t["description"])) for t in CUSTOM_TOOLS]]


def request_context(target: dict | None, fresh: bool = False, since: float = 0.0, conv: str = "") -> str:
    """The line before each request; a new conversation also gets the recent history, and one
    that sat idle while the other conversation (quick / deep) worked gets what happened meanwhile."""
    context = f"[{dt.datetime.now():%A %d %B %Y, %H:%M}"
    if target:
        context += f"; app they last worked in: {target.get('app')} — \"{target.get('title', '')[:80]}\""
    context += "]"
    if fresh:
        from . import history
        past = history.summary()
        if past:
            context = f"Earlier (recent requests, oldest first):\n{past}\n\n{context}"
    elif since:
        from . import history
        meanwhile = history.since(since, conv=conv)
        if meanwhile:
            context = f"Meanwhile (requests handled outside this conversation):\n{meanwhile}\n\n{context}"
    return context


@dataclass
class Session:
    messages: list = field(default_factory=list)
    last_used: float = 0.0


class Withdrawn:
    """A message that the person took back (a cancelled dictation) stays in the conversation it went to:
    the next one there says that nothing is to be done about it."""
    asked_as = None         # which request (its number in the app) the next message belongs to
    wrote = None            # the request of the last message
    withdrawn = None        # the request that was taken back
    called_off = None       # says whether the request to be run has been stopped already

    def taken_back(self) -> str:
        gone = self.withdrawn is not None and self.withdrawn == self.wrote
        self.withdrawn, self.wrote = None, self.asked_as
        return "(The person took back their last message, the one before this: do nothing about it.)\n" if gone else ""


class Agent(Withdrawn):
    level = "quick"                # how much to think about this request: "quick", or more

    def __init__(self, settings, api_key: str, env: Env):
        self.settings = settings
        self.env = env
        self.api_key = api_key
        import anthropic   # here, not at the top: the package takes seconds to load, and the
        self.BadRequestError = anthropic.BadRequestError   # subscription backend never needs it
        self.client = anthropic.Anthropic(api_key=api_key, max_retries=2, timeout=120)
        self.session = Session()
        self.ex = Executor(env, settings.confirm_risky)
        self.use_fallbacks = True

    @property
    def cancel(self):
        return self.ex.cancel

    def reset(self) -> None:
        from . import context
        context._used.clear()       # the threads used "in this conversation"
        self.session = Session()
        self.ex.shots = 0

    def stop(self) -> None:
        self.ex.cancel.set()

    def forget(self) -> None:
        """New conversation without the earlier history."""
        self.reset()

    def run(self, request: str) -> str:
        ex = self.ex
        ex.cancel.clear()
        self.actions = []
        if self.called_off and self.called_off():     # before it got here
            return "Спрях."
        ex.confirmed = False
        ex.confirm_risky = self.settings.confirm_risky
        s = self.session
        if time.time() - s.last_used > SESSION_IDLE or ex.shots >= SESSION_MAX_SHOTS:
            self.reset()
            s = self.session
        fresh = not s.messages
        s.last_used = time.time()
        try:
            self.env.vin.pos = kwin.cursor()
        except Exception:
            pass
        back = self.taken_back()         # each time: it also notes which request this one is
        s.messages.append({"role": "user",
                           "content": f"{request_context(self.env.target_info(), fresh)}\n"
                                      f"{'' if fresh else back}{request}"})

        final = ""
        for _ in range(self.settings.max_steps):
            if ex.cancel.is_set():
                break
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
                if ex.cancel.is_set():
                    results.append(self._result(tu, "Stopped by the person.", error=True))
                elif failed and is_computer:
                    results.append(self._result(tu, HALT, error=True))
                else:
                    from .history import brief
                    if (b := brief(tu.name, dict(tu.input or {}))):
                        self.actions.append(b)
                    try:
                        results.append(self._result(tu, self._content(ex.do(tu.name, dict(tu.input or {})))))
                    except Cancelled:
                        results.append(self._result(tu, "Stopped by the person.", error=True))
                    except (ToolError, Exception) as e:  # the model sees it and can adapt
                        failed = failed or is_computer
                        results.append(self._result(tu, f"Error: {e}", error=True))
            # Always answer every tool call, so the conversation stays valid for a follow-up.
            s.messages.append({"role": "user", "content": results})
            if ex.cancel.is_set():
                return "Спрях."
        else:
            final = final or "Спрях — стъпките свършиха. Кажи ми, ако да продължа."
        s.last_used = time.time()
        return final or "Готово."

    def _create(self, messages):
        kwargs = dict(
            model=self.settings.model,
            max_tokens=16000,
            system=system_prompt(self.settings),
            tools=TOOLS,
            messages=messages,
            thinking={"type": "adaptive"},
            output_config={"effort": self.settings.effort if self.level == "quick" else self.settings.deep_effort},
            cache_control={"type": "ephemeral"},
        )
        if self.use_fallbacks:
            try:
                # If a safety classifier declines, the API reruns the request on a fallback model.
                return self.client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
            except self.BadRequestError as e:
                if "fallback" not in str(e).lower():
                    raise
                self.use_fallbacks = False
        return self.client.beta.messages.create(**kwargs)

    @staticmethod
    def _content(parts: list):
        if all(kind == "text" for kind, _ in parts):
            return "\n".join(v for _, v in parts)
        out = []
        for kind, value in parts:
            if kind == "image":
                out.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                        "data": base64.b64encode(value).decode()}})
            else:
                out.append({"type": "text", "text": value})
        return out

    @staticmethod
    def _result(tu, content, error: bool = False) -> dict:
        r = {"type": "tool_result", "tool_use_id": tu.id, "content": content}
        if getattr(tu, "toolset_name", None):
            r["toolset_name"] = tu.toolset_name
        if error:
            r["is_error"] = True
        return r
