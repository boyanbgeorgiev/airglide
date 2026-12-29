"""The app itself: takes what they say or type, gets it done, and decides what the bar shows.

The widgets are in airglide/ui (see DESIGN.md). Here a `State` says what is going on;
ui.view.compose() turns it into what the bar shows, after every change.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import threading
import time
import traceback

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QApplication

from . import commands, config, context, desktop, history, kwin, plat, runs
from .inputdev import VirtualInput
from .speech import (LONG_PAUSE, CloudChain, CloudflareTranscriber, GroqTranscriber, Listener, Speaker,
                     engine_label, sounds_unfinished)
from .ui import icons, messages, richtext, view
from .ui.bar import CAPTION as BAR_CAPTION
from .ui.bar import Bar
from .ui.place import Placer
from .ui.pointer import Pointer
from .ui.theme import SHADOW, T
from .ui.tray import Tray
from .ui.view import RowSpec, Shown, State, Work

BAR_TOP = 60          # default distance of the bar from the top of the screen: below the title bars
LOCAL_IDLE = 20 * 60  # the speech model on this computer leaves memory after this long unused (s)
FOLLOW_UP_WAIT = 8.0  # after an answer the mic listens again this long for a next request
QT_META, QT_ALT, QT_SPACE = 0x10000000, 0x08000000, 0x20
# action -> (name, keys, earlier default keys that get moved to the new ones)
SHORTCUTS = {"toggle": ("Show or hide Airglide", [QT_META | QT_ALT | ord("G")], []),
             "talk": ("Talk to Airglide", [QT_META | QT_SPACE, QT_META | QT_ALT | ord("V")],
                      [QT_META | QT_ALT | ord("V")])}

WAITING = "WAITING"
DONE_TAG, NEED_TAG = "[DONE]", "[NEED_INPUT]"
QUICK_FIRST = 0.35   # a short first phrase is cut after this much quiet (not 0.7 s): plain commands run sooner
MAX_NUDGES = {"quick": 3, "deep": 8}   # times a task that stopped short of its goal is sent on its way again
DEEP_STICKY = 600    # s: after a deep task, follow-ups stay with it (same conversation, same care)
SHRINK_AFTER = 30    # s without the mouse: a task shown as one line becomes a small pill
STAYS = {"finish", "drop", "stop", "details", "grow", "talk", "yes", "no", "copy", "steps", "speak", "continue", "retry",
         "later", "later-off", "resume-off"}      # buttons after which the keyboard goes back to their app
KEEP_ANSWER = 600    # s: opening the bar again shows the last answer, if it is not older
# A request with a goal, not a quick command: these go to the deep (more thinking) conversation.
DEEP_WORDS = re.compile(
    r"(?i)(?<!\w)(продълж\w*|довърш\w*|докрай|не спирай|направи|попълни|качи|публикувай|настрой|оправи|"
    r"провери|намери|сравни|организирай|подготви|напиши|създай|задача\w*|всичко|целия|цялото|прочети|"
    r"обясни|анализирай|t3|т3|агент\w*|keep going|continue|finish|set up|fill|upload|publish|create|"
    r"write|check|fix|find|organi[sz]e|task|everything|read|explain|analy[sz]e)(?!\w)")
# Only "go on", with nothing new to do in it.
GO_ON = re.compile(r"(?i)\W*((хайде|давай|добре|ок|окей|да|и|ok|okay|yes|please)\W+)*(продължи|продължавай|давай|continue|go on|keep going)"
                   r"(\W+(давай|нататък|напред|оттам|оттук|от там|от тук|откъдето (спря|беше)|докрай|до края|пак|сега|моля|"
                   r"с (това|него|нея|тях|задачата)|please|now|from (there|here)|where you (left off|stopped)|"
                   r"with (it|this|that)))*\W*")
CONTINUE = ("[continue] You stopped without [DONE] or [NEED_INPUT], so the goal may not be met yet. Check "
            "where things stand (take a screenshot if needed) and keep working towards the goal: if something "
            "failed, try another way. End with [DONE] when it is finished, or [NEED_INPUT] if you really need "
            "the person.")


class NeedModel(Exception):
    """A command that looked local turned out to need the model (e.g. a button with no name)."""


def _safe(fn, *a, **k):
    try:
        return fn(*a, **k)
    except Exception:
        traceback.print_exc()
        return None


def is_waiting(text: str) -> bool:
    """The model's "the thought is not finished yet": WAITING alone, or as its last line."""
    lines = [ln.strip().strip(".…").upper() for ln in (text or "").strip().splitlines() if ln.strip()]
    return bool(lines) and lines[-1] == WAITING


def strip_waiting(text: str) -> str:
    lines = (text or "").strip().splitlines()
    while lines and (not lines[-1].strip() or lines[-1].strip().strip(".…").upper() == WAITING):
        lines.pop()
    return "\n".join(lines).strip()


def strip_tags(text: str) -> str:
    return re.sub(r"\s*\[(DONE|NEED_INPUT)\]\s*", " ", text or "").strip()


STOP_WORDS = ("stop", "стоп", "спри", "cancel", "отказ", "откажи")
YES_WORDS = ("да", "добре", "давай", "може", "потвърждавам", "yes", "ok", "okay", "окей", "go ahead")
NO_WORDS = ("не", "недей", "no", "не го прави")


class Bridge(QObject):
    """Signals that carry work from other threads to the interface thread."""
    reply = Signal(str)
    status = Signal(str)
    level = Signal(float)
    heard = Signal(str, object)      # the text, and which dictation it is from
    phrase = Signal(str, object)
    skipped = Signal(float)      # a phrase in another voice was left out (how alike it was)
    done = Signal(str)
    ask = Signal(str)
    point = Signal(float, float, str)
    shortcut = Signal(str)
    command = Signal(str)
    trace = Signal(str, str)     # kind (think / say / tool / result / error), text
    listener = Signal(object)    # a new one, with the settings as they are now
    recent = Signal(object)      # their earlier requests, newest first: (text, when)
    keys = Signal()              # the shortcuts are others now
    unlocked = Signal()          # the wallet with the keys is open


class Airglide(QObject):
    # Defaults for what only some of the work needs.
    dropped: "set[int] | frozenset" = frozenset()    # dictations taken back while the model was reading along
    history_win = None
    _soon = agents_timer = None
    _idle: "dict[str, object]" = {}

    def __init__(self, app: QApplication):
        super().__init__()
        self.app = app
        first_time = not config.SETTINGS_FILE.exists()
        _safe(config.keep_private)
        s = self.settings = config.Settings.load()
        if "welcomed" not in s.extra:                   # settings from before the first-run window: they know it already
            s.extra["welcomed"] = not first_time
            _safe(s.save)
        T.start(s.ui("theme"), s.ui("text_scale"), s.ui("less_motion"))
        T.apply(app)
        self.bridge = Bridge()
        self.bar = Bar()
        self.pointer = Pointer()
        self.placer = Placer(BAR_CAPTION)
        self.speaker = Speaker()
        # KWallet may still have to start, or to be unlocked: the keys come from a thread (_apply_speech).
        self.listener = self._make_listener(keys=not config.on_kde())
        self._cloud_warned = ""
        self.target: dict | None = None
        self.front: dict | None = None     # the window they were last in, whatever it is
        self.agent = None
        self._agents: dict = {}            # Claude Code conversations: "quick" and "deep"
        self.req_level: dict[int, str] = {}  # which of them each request went to
        self.deep_until = 0.0              # follow-ups until then stay in the deep conversation
        self.need_input = False            # the last answer asked them for something
        self._last_ask = ("", 0.0)         # the last request's words and when: repeats are dropped
        self.model_used = False            # the latest burst of work went to the model
        self.cancel = threading.Event()
        # Requests. Each dictation or typed line is one request (an id). A worker thread runs
        # them in order from `pending`; pieces of the request being worked on go straight into
        # the model's running turn, and a new request waits in the queue behind it.
        self.work_lock = threading.Lock()
        self.pending: list[dict] = []      # {"id", "kind": voice|typed|raw|run, "texts": [...]}
        self.working = False
        self.seq = 0
        self.rec_id: int | None = None     # the request being dictated now
        self.cur_id: int | None = None     # the request the worker is on
        self.started: set[int] = set()     # requests the model has seen
        self.ended: set[int] = set()       # requests whose recording is over (typed: at once)
        self.done_sent: set[int] = set()   # "[done speaking]" went to the model
        self.waiting_id: int | None = None # the model answered WAITING to this request
        self.local_done: dict[int, list[str]] = {}   # what ran without the model, per request
        self.ahead: set[int] = set()       # dictations the model started reading while they talked
        self.dropped = set()
        self.hints: dict[int, str] = {}    # what the model should know with a request (never shown)
        self.req_log: dict[int, dict] = {} # each request until it is answered: ask, did, steps, t0, w0, need, run…
        self.finished: dict[int, dict] = {}   # …and after, until its answer is shown
        self.heard: list[str] = []         # phrases of the current dictation
        self._phrase_count = 0             # phrases heard so far (all dictations), for send checks
        self._last_phrase_at = 0.0
        self.live_status = ""
        self.voice = False                 # the latest request came by voice
        self.replies: dict[int, str] = {}  # answers not shown yet, per request
        self.wrapped = True                # the latest answers are on show
        self._answer: list = []
        self._answered = threading.Event()
        # Runs: tasks other agents hand over (`airglide run`), each to an instance of its own.
        self.run_of: dict[int, str] = {}   # request id -> run id
        self.runs_seen: set[str] = set()

        # What the bar shows (see _state).
        self.typing = False                # they opened it to type
        self.typing_since = 0.0
        self.follow = False                # the microphone opened by itself after an answer
        self.shown: Shown | None = None    # the answer on show
        self.shown_at = 0.0
        self.before: Shown | None = None   # …the one before this request, back if they drop it
        self.note: tuple | None = None
        self.question = ""
        self.skipped: tuple | None = None
        self.shrunk = False
        self.copied = False
        self.hushed = False                # they stopped it: the end of the work says nothing more
        self.resuming: dict | None = None  # the entry of the history the next request goes on from
        self.rows_key, self.rows = None, []
        self.recent: list[tuple[str, float]] = []
        self.spot: dict | None = None      # where the desktop put the bar
        self.last_mouse = 0.0
        self._menu = False
        self._hide_pending = False
        self._dragging = False
        self._strip_seen = False
        self._tray_key = None
        self._idle: dict[str, object] = {} # done once nothing is running: restarts of Claude, a new conversation
        self.windows: dict[str, object] = {}

        self.desktop_w, self.desktop_h = desktop.desktop_size()
        self.vin = VirtualInput(self.desktop_w, self.desktop_h)

        b = self.bridge
        b.reply.connect(lambda text: self._on_reply(text))
        b.status.connect(self._on_status)
        b.level.connect(self.bar.line.set_level)
        b.heard.connect(self._on_heard)
        b.phrase.connect(self._on_phrase)
        b.skipped.connect(self._on_skipped)
        b.done.connect(self._on_done)
        b.ask.connect(self._on_ask)
        b.point.connect(self.pointer.show_at)
        b.shortcut.connect(self._on_shortcut)
        b.command.connect(self._on_shortcut)
        b.trace.connect(lambda *_: self._render())
        b.recent.connect(self._on_recent)
        b.listener.connect(self._on_listener)
        b.keys.connect(self._on_keys)
        b.unlocked.connect(self._on_unlocked)
        bar = self.bar
        bar.submitted.connect(self.submit)
        bar.act.connect(self._on_act)
        bar.picked.connect(self._on_picked)
        bar.typed.connect(lambda _: self._render())
        bar.unqueue.connect(self.unqueue)
        bar.menu_at.connect(self.open_menu)
        bar.dragged.connect(self._on_dragged)
        bar.hovered.connect(self._on_hover)
        bar.escaped.connect(self._on_escape)
        bar.resized.connect(self._refit)
        self.placer.placed.connect(self._on_placed)

        self._soon = self._timer(self._render_now)         # changes are drawn together, once
        self.ticker = self._timer(self._tick, once=False)  # clocks and countdowns, only while one is on show
        self.autohide = self._timer(self._maybe_hide)
        self.skip_timer = self._timer(self._unskip)
        self.speech_timer = self._timer(self._apply_speech)
        self.late: Listener | None = None  # a new one, while they are talking to the old
        self.late_timer = self._timer(lambda: self.late and self._on_listener(self.late))
        self.wallet_was_open = self.looking_for_keys = False
        self.agents_timer = self._timer(lambda: self._when_idle("agents", self._restart_agents))

        self.memory_timer = self._timer(self._free_memory, once=False)
        self.memory_timer.start(5 * 60 * 1000)

        self.tray = Tray(self)
        self.tray.clicked.connect(self.toggle)

        kwin.on_command("toggle", lambda: b.command.emit("toggle"))
        kwin.on_command("talk", lambda: b.command.emit("talk"))
        kwin.on_command("show", lambda: b.command.emit("show"))
        kwin.on_command("quit", lambda: b.command.emit("quit"))
        kwin.on_command("runs", lambda: b.command.emit("runs"))
        self.runs_timer = self._timer(self._every_3s, once=False)
        self.runs_timer.start(3000)
        QTimer.singleShot(2000, self, self.check_runs)
        kwin.app_handlers.update(status=b.status.emit, confirm=self._confirm, point=b.point.emit,
                                 focus_target=self._focus_target, target_info=lambda: self.target,
                                 dictation=self._dictation_state, request_id=lambda: self.cur_id)
        kwin.export_app()
        self.shortcuts_ok = _safe(kwin.register_shortcuts, SHORTCUTS, b.shortcut.emit) or {}
        self.read_keys()
        # Always know the window they (or the assistant) last worked in: keys go there, never
        # to a window remembered from when the dictation started.
        self._watching = True
        try:
            kwin.watch_activation(self._on_activated)
        except Exception as e:
            self._watching = False
            print("window watch:", e)

        # Load the speech model in the background so the first "talk" is quick.
        if config.on_kde():
            first = self.listener
            self._apply_speech()
            QTimer.singleShot(5000, self, lambda: self.listener is first and self._load_listener())   # it is locked
        else:
            self._load_listener()
        self._warm_model()
        self._read_recent()
        if plat.MAC:   # ask for what macOS must allow: Accessibility, Screen Recording
            from . import macperm
            QTimer.singleShot(1500, self, lambda: _safe(macperm.ask_first_time))
        # Apps fill in their accessibility trees (buttons by name) only while this is on.
        from . import a11y
        threading.Thread(target=lambda: _safe(a11y.enable), daemon=True).start()
        if not plat.MAC:
            from . import t3app
            threading.Thread(target=lambda: _safe(lambda: t3app.prepare(s.ui("t3_readable"))), daemon=True).start()
        threading.Thread(target=lambda: _safe(icons.load_apps), daemon=True).start()
        QTimer.singleShot(50, self, lambda: T.shadow(24, self.bar.devicePixelRatioF()))   # drawn once, before it is needed
        if not s.ui("welcomed"):
            QTimer.singleShot(700, self, self.open_welcome)
        self._render()

    def read_keys(self) -> None:
        """Which shortcuts work now, and which keys they are: theirs, if they chose others. In any thread."""
        if plat.MAC and not any(self.shortcuts_ok.values()):
            from . import macperm
            if macperm.accessibility():          # allowed since the start: this time macOS may let us
                _safe(kwin.register_shortcuts, SHORTCUTS, self.bridge.shortcut.emit)
        names = _safe(kwin.shortcut_names, SHORTCUTS)
        if not names:
            return
        ok, was = {a: bool(k) for a, k in names.items()}, (self.shortcuts_ok, plat.TALK_KEY, plat.TOGGLE_KEY)
        plat.TALK_KEY, plat.TOGGLE_KEY = names.get("talk") or plat.TALK_KEY, names.get("toggle") or plat.TOGGLE_KEY
        self.shortcuts_ok = ok
        if (ok, plat.TALK_KEY, plat.TOGGLE_KEY) != was:
            self.bridge.keys.emit()

    def _on_keys(self):
        self.tray.rename()
        self._render()

    def _timer(self, fn, once: bool = True) -> QTimer:
        t = QTimer(self)
        t.setSingleShot(once)
        t.timeout.connect(fn)
        return t

    def _make_listener(self, keys: bool = True) -> Listener:
        s = self.settings
        cloud = None
        if keys and s.speech_service == "groq":
            services = []
            key = config.get_groq_key()
            if key:
                services.append(GroqTranscriber(key, s.groq_model, s.voice_language))
            token = config.get_cloudflare_token()
            if token and s.cloudflare_account:
                services.append(CloudflareTranscriber(s.cloudflare_account, token, s.voice_language))
            if services:
                cloud = services[0] if len(services) == 1 else CloudChain(services)
        listener = Listener(s.whisper_model, s.voice_language, cloud=cloud)
        from . import voice
        listener.vocabulary = ", ".join(voice.parse_words(s.my_words) + [_safe(context.vocabulary) or ""])
        listener.corrections = voice.load_corrections()
        listener.save_to = str(config.DATA_DIR / "last-dictation.wav")
        return listener

    def _load_listener(self):
        listener = self.listener
        def load():
            # A slow or failing service must not stop the rest.
            answers = bool(listener.cloud and hasattr(listener.cloud, "warm") and _safe(listener.cloud.warm))
            from . import voice
            if self.settings.only_my_voice and voice.has_profile() and voice.available() \
                    and voice.MODEL_FILE.exists():
                listener.voice_check = _safe(voice.VoiceCheck)
            from . import checks
            # The model on this computer takes half a gigabyte of memory. While the cloud answers it only
            # has to be on the disk: it loads by itself in a few seconds, if it is ever needed.
            if not answers:
                _safe(listener.load)
            elif not checks.have_model(str(listener.model_size)):
                _safe(listener.fetch)
        threading.Thread(target=load, daemon=True).start()

    def _free_memory(self):
        """The model on this computer goes out of memory when the cloud has done without it for a while."""
        listener, cloud = self.listener, self.listener.cloud
        if cloud is not None and not self.bar.listening and (_safe(cloud.wait_time) or 0) < 120:
            threading.Thread(target=lambda: _safe(listener.unload, LOCAL_IDLE), daemon=True).start()

    # ----------------------------------------------------------- what the bar shows
    def _render(self):
        """Something changed: draw it, together with whatever else changes now."""
        if self._soon is not None and not self._soon.isActive():
            self._soon.start(0)

    def _render_now(self, showing: bool = False):
        s = self._state()
        if self.bar.isVisible() and not (showing or self.wrapped or s.question or s.listening or s.typing or s.work
                                         or s.shown or s.note):
            return             # the work is over and its answer is a moment away
        v = view.compose(s)
        self.bar.busy, self.bar.asking = self.working, bool(self.question)
        if showing or self.bar.isVisible():
            self.bar.show_view(v)
            if s.local and not s.local_wanted and s.heard:
                self._strip_seen = True
        self._show_tray(s)
        ms = 100 if s.listening else 1000 if s.work and self.bar.isVisible() else 0
        if not ms:
            self.ticker.stop()
        elif self.ticker.interval() != ms or not self.ticker.isActive():
            self.ticker.start(ms)

    def _tick(self):
        if (self.working and not self.shrunk and not self.settings.ui("details_open") and self.settings.ui("auto_shrink")
                and not (self.typing or self.question or self.bar.listening or self._menu or self.bar.pointer_inside())
                and time.time() - self.last_mouse > SHRINK_AFTER):
            self.shrunk = True
        self._render_now()

    def _state(self) -> State:
        now, bar, st = time.time(), self.bar, self.settings
        listener, listening = self.listener, bar.listening
        engine = _safe(listener.engine_now) or ""
        s = State(now=now, typing=self.typing, listening=listening, question=self.question, details=st.ui("details_open"),
                  shrunk=self.shrunk, shown=self.shown, note=self.note, skipped=self.skipped, copied=self.copied,
                  target=icons.app_name(self.target), win=self.target, engine=engine_label(engine) if engine else "")
        s.work = self._work_state()
        s.queue = self._queue()
        s.resume = self.resuming["ask"] if self.resuming else ""
        s.speaking = bool(self.shown and self.speaker.speaking)
        s.arrived = self.typing and self.shown_at > self.typing_since
        s.later = float((st.extra.get("later") or {}).get("at", 0.0))
        if self.typing:
            s.typed = bar.field.text()
            s.instant = bool(s.typed.strip()) and _safe(self._is_instant, s.typed.strip()) is True
            s.rows = self._rows(s.typed.strip())
        if listening:
            s.heard = " ".join(self.heard)
            s.follow = self.follow and not self.heard
            s.recognising = bool(getattr(listener, "recognising", False))
            if (c := getattr(listener, "closing", None)):
                s.closing = (max(0.0, c[0] - now), c[1], c[2])
            s.by_hand = not st.silence_stop
            s.local = engine.startswith("local")
            s.local_wanted = st.speech_service != "groq"
            s.local_why = listener.cloud_error or "" if listener.cloud else \
                f"{plat.KEYRING} не се отваря" if self._shut() else "няма ключ за разпознаване в облака"
            if self.live_status and not self.live_status.endswith("…"):
                s.said = self.live_status
        return s

    def _work_state(self) -> Work | None:
        d = self.cur_id
        if not self.working or d in self.dropped:
            return None
        with self.work_lock:
            if d is None and self.pending:
                d = self.pending[0]["id"]
            log = self.req_log.get(d) or self.finished.get(d) or {}
            steps, ask = list(log.get("steps") or []), " ".join(log.get("ask") or [])
        app = icons.app_name(self.target)
        return Work(ask=ask, status=self.live_status, started=log.get("w0") or 0.0, steps=steps, app=app, win=self.target,
                    deep=self.req_level.get(d) not in (None, "quick"), run=log.get("run"))

    def _queue(self) -> list[tuple[int, str]]:
        out = {}
        with self.work_lock:
            for e in self.pending:
                if e["id"] not in (self.cur_id, self.rec_id):
                    log = self.req_log.get(e["id"]) or {}
                    out[e["id"]] = " ".join(log.get("ask") or []) or " ".join(e["texts"])
        if self.working and self.cur_id is None and out:       # the first of them is just starting
            out.pop(min(out))
        return list(out.items())

    def _is_instant(self, text: str) -> bool:
        return commands.parse(text, lambda name: desktop.find_app(name) is not None) is not None

    def _rows(self, typed: str) -> list:
        """Under the field: ideas for the app they are in and what they asked last; while they
        type, what they asked before that looks like it."""
        if not self.settings.ui("suggestions") or self.resuming or self.working and not typed:
            return []
        win = self.front or self.target
        key = (typed, (win or {}).get("id"), (win or {}).get("title"), len(self.recent), self.recent[:1])
        if key == self.rows_key:
            return self.rows
        rows = []
        if typed:
            words = typed.lower().split()
            like = [(t, w) for t, w in self.recent if t.lower() != typed.lower() and all(x in t.lower() for x in words)]
            if len(typed) > 1 and like:
                rows.append(("Искал си го преди", [RowSpec(t, "history", messages.ago(w), bold=typed) for t, w in like[:3]]))
        else:
            ideas = view.ideas(win)
            if ideas:
                rows.append((f"В {icons.app_name(win)}", [RowSpec(t, "page", fill="…" in t) for t in ideas]))
            if self.recent:
                rows.append(("Последно", [RowSpec(t, "history", messages.ago(w)) for t, w in self.recent[:2]]))
        self.rows_key, self.rows = key, rows
        return rows

    def _read_recent(self):
        def read():
            out, seen = [], set()
            for e in reversed(_safe(history.entries, 120) or []):
                t = " ".join(str(e.get("ask") or "").split())
                if t and not t.startswith("🤖") and len(t) < 160 and t.lower() not in seen:
                    seen.add(t.lower())
                    out.append((t, e.get("t", 0.0)))
            self.bridge.recent.emit(out)
        threading.Thread(target=read, daemon=True).start()

    def _on_recent(self, out: list):
        self.recent = out
        if self.typing:
            self._render()

    def _show_tray(self, s: State):
        """The icon changes with the state; the words with each step, not with each second."""
        a = self.shown if self.bar.isVisible() else None
        bad = messages.problem(a.text) if a else None
        more = f"Глас: {s.engine}" if s.engine else ""
        if s.question:
            key = ("ask", "Чакам отговора ти")
        elif s.listening:
            key = ("listening", "Слушам")
        elif s.work:
            key = ("working", view.now_doing(s.work)[0], view.tools(s.work.steps))
        elif bad:
            key = ("problem", bad.title)
        elif a and a.need:
            key = ("ask", "Твой ред е")
        else:
            key = ("free", "Свободен")
        if (key, more) == self._tray_key:
            return
        self._tray_key = (key, more)
        now = key[1]
        if key[0] == "working":
            now = view.dots(key[1], f"стъпка {key[2]}" if key[2] else "", view.clock(s.now - s.work.started) if s.work.started else "")
        self.tray.set(key[0], now, more)

    # ----------------------------------------------------------- showing and placing
    def _place(self, activate: bool | None, stay: bool = False):
        """Top centre of the screen with their window (or where they dragged it to).

        activate: True takes the keyboard, False gives it back to the window they were in (T3 Code
        too), None leaves it. stay: on the screen it is on."""
        here = self.front or self.target
        ref = here["id"] if here else None
        dx, dy = self._offset()
        self.placer.ask(width=self.bar.width(), height=self.bar.card_height() + SHADOW[1] + SHADOW[3], x=dx, y=dy, pad=SHADOW,
                        activate=activate, screen_of="own" if stay else ref, restore=ref)

    def _offset(self) -> tuple[int, int]:
        pos = self.settings.extra.get("bar_pos") or {}
        return int(pos.get("x", 0)), int(pos.get("y", BAR_TOP))

    def _on_placed(self, pos: dict | None):
        self.spot = pos or self.spot
        self.bar.reveal()

    def _refit(self):
        """The card has a new height: move it only if it would leave the screen, or had to be moved
        up before. The keyboard stays where it is."""
        if not self.bar.isVisible() or self._dragging or not self.spot or self.bar._veiled:
            return
        p = self.spot
        want = min(p["top"] + self._offset()[1], p["bottom"] - self.bar.card_height()) - SHADOW[1]
        if max(p["top"] - SHADOW[1], want) != p["y"]:
            self._place(None, stay=True)

    def _on_dragged(self):
        """They are moving the bar: once it settles, remember where (relative to the screen)."""
        self._drag_seq = getattr(self, "_drag_seq", 0) + 1
        self._dragging = True
        seq = self._drag_seq

        def watch():
            last, still, started = None, 0, time.time()
            while seq == self._drag_seq and time.time() - started < 60:
                time.sleep(0.3)
                pos = _safe(kwin.own_offset, BAR_CAPTION, SHADOW)
                if pos is None:
                    break
                still = still + 1 if pos == last else 0
                last = pos
                if still >= 4 and time.time() - started > 1.0:
                    self.settings.extra["bar_pos"] = {"x": pos["x"], "y": pos["y"]}
                    self.spot = {"y": pos["top"] + pos["y"] - SHADOW[1], "top": pos["top"], "bottom": pos["bottom"]}
                    _safe(self.settings.save)
                    break
            if seq == self._drag_seq:
                self._dragging = False
        threading.Thread(target=watch, daemon=True).start()

    def reset_bar_position(self):
        self.settings.extra.pop("bar_pos", None)
        self.settings.save()
        if self.bar.isVisible():
            self._place(None)
        else:
            self._note("Лентата е пак горе в центъра", "check")
            self._show_passive()

    @staticmethod
    def _workable(w: dict | None) -> bool:
        """A window the assistant may type into: not this bar, not T3 Code (they talk from there)."""
        return bool(w) and not desktop.is_own(w) and not desktop.is_protected(w)

    def _on_activated(self, w: dict):
        if w and not desktop.is_own(w):
            self.front = w        # where they really are (T3 Code included): the bar gives focus back here
        if self._workable(w):
            self.target = w       # where keys may go

    def _remember_target(self):
        """Where they are. The desktop tells it on every change; ask only if that does not work."""
        if self._watching and self.front:
            return
        w = _safe(kwin.active_window)
        if w and not desktop.is_own(w):
            self.front = w
        if self._workable(w):
            self.target = w

    def _present(self, typing: bool):
        """Put the bar on the screen, with the keyboard (typing) or without it."""
        if plat.MAC and self.bar.testAttribute(Qt.WA_ShowWithoutActivating) == typing:
            # On a Mac a window that must not take the keyboard is another kind of window, and it
            # can only change while hidden. On KWin the placing takes care of the keyboard.
            self.bar.hide()
            self.bar.setWindowFlag(Qt.WindowDoesNotAcceptFocus, not typing)
            self.bar.setAttribute(Qt.WA_ShowWithoutActivating, not typing)
        new = not self.bar.isVisible()
        if new:
            self.bar.veil()
        self._render_now(showing=True)
        if new:
            self.last_mouse = time.time()
            self.bar.show()
        if typing:
            self.bar.raise_()
            self.bar.activateWindow()
            self.bar.focus_field()
        if new or typing:
            self._place(activate=typing)

    def _show_passive(self):
        """Show it and leave the keyboard in their app: dictation, answers, questions."""
        if self.bar.isVisible():
            self._render()
        else:
            self._present(False)

    def show_bar(self):
        """Open it to type."""
        self.autohide.stop()
        self._remember_target()
        if self.bar.listening:         # they would rather type: what was heard goes on in the field
            text = " ".join(self.heard)
            self._drop_dictation()
            if text:
                self.bar.field.setText(text)
        a = self.shown
        if a and not self.bar.isVisible() and (time.time() - self.shown_at > KEEP_ANSWER or view.only_done(a)):
            self.shown = None
        self.note = None
        self.typing, self.typing_since, self.shrunk = True, time.time(), False
        self._present(True)

    def toggle(self):
        if not self.bar.isVisible() or not self.typing or not self.bar.isActiveWindow():
            self.show_bar()
        elif self.working:
            self._stop_typing()        # back to the task going on
        else:
            self._close_bar()

    def _stop_typing(self):
        """The field goes; the keyboard returns to their app."""
        if self.typing:
            self.typing = False
            if self.bar.isVisible():
                self._place(False, stay=True)
            self._render()

    def _close_bar(self):
        """Hidden; work goes on, and its answer brings the bar back."""
        self.autohide.stop()
        if self.bar.listening and not self.question:     # a question covers it: only that is hidden
            if self.follow and not self.heard:
                self.finish_talking()
            else:
                self._drop_dictation()
        self.typing, self.note, self.resuming = False, None, None
        self.bar.hide()
        self._render()

    def _on_escape(self):
        """Esc drops a dictation; otherwise it hides the bar. Work goes on (■ stops it)."""
        if self.bar.listening and not (self.follow and not self.heard):
            self.cancel_dictation()
        else:
            self._close_bar()

    def _on_hover(self, inside: bool):
        """Reading or scrolling: stay. Leaving: hide a little later."""
        self.last_mouse = time.time()
        if inside:
            self._hide_pending = self.autohide.isActive() or self._hide_pending
            self.autohide.stop()
        elif self._hide_pending and not self._menu:
            self._hide_pending = False
            self.autohide.start(3000)

    def _maybe_hide(self):
        if self.working or self.bar.listening or self.pending or self.question:
            return   # never while a task is still running or waiting to run
        if self.bar.pointer_inside() or self._menu:
            self._hide_pending = True   # hide once the pointer leaves
            return
        if self.typing and (self.bar.field.text() or not self.voice):
            return   # they are typing
        self._close_bar()

    def _note(self, text: str, icon: str = "info", small: str = "", hide: int = 0):
        """A small pill that says one thing."""
        self.note, self.shown = (text, icon, small), None
        if not self.bar.field.text():
            self._stop_typing()
        self.autohide.start(hide or 3000)
        self._render()

    def _on_shortcut(self, action: str):
        if action == "toggle":
            self.toggle()
        elif action == "talk":
            self.talk()  # starts dictation, or finishes it when already listening
        elif action == "show":
            self.show_bar()
        elif action == "quit":
            self.quit()
        elif action == "history-refresh":
            if self.history_win is not None and self.history_win.isVisible():
                self.history_win.reload()
        elif action == "runs":
            self.check_runs()
        elif action == "show-passive":
            self._show_passive()
        elif action == "question-over":
            if self.question:
                self._on_answered(False)

    # ----------------------------------------------------------- buttons
    def _on_act(self, act: str):
        a = self.shown
        kind, _, arg = act.partition(":")
        if act == "finish":
            self.finish_talking()
        elif act == "drop":
            self.cancel_dictation()
        elif act == "stop":
            self.stop()
        elif act == "details":
            self.shrunk = False
            self.settings.set_ui("details_open", not self.settings.ui("details_open"))
        elif act == "grow":
            self.shrunk, self.last_mouse = False, time.time()
        elif act == "close":
            self._close_bar()
        elif act == "menu":
            self.open_menu()
        elif act == "send":
            self.bar.send()
        elif act == "type":
            self.show_bar()
        elif act == "talk":
            self.talk()
        elif act in ("yes", "no"):
            self._on_answered(act == "yes")
        elif act == "copy" and a:
            self._copy(view.ours(a.text))
        elif act == "steps" and a:
            a.steps_open = not a.steps_open
        elif act == "speak" and a:
            if self.speaker.speaking:
                self.speaker.stop()
            else:
                self.speaker.say(richtext.plain(view.ours(a.text)))
                self._watch_speaker()
        elif act == "continue":
            self.submit("Готово, продължи")
        elif act == "retry" and a:
            if a.ask and a.run is None:
                self.submit(view.ours(a.ask))
            else:
                self.talk()
        elif act == "later" and a:
            self._continue_later(a)
        elif act == "later-off":
            self.settings.extra.pop("later", None)
            self.settings.save()
        elif act == "resume-off":
            self.resuming = None
        elif act == "help":
            self.open_help()
        elif act == "history":
            self.open_history()
        elif act == "history-entry":
            self.open_history(latest=True)
        elif act == "billing":
            QDesktopServices.openUrl(QUrl("https://platform.claude.com/settings/billing"))
        elif act == "check":
            self.open_settings("check")
        else:
            from . import checks
            if not checks.go(self, act) and act == "login":       # settings:<page>, voice, login, install
                self._copy("claude auth login")
                self._note("Не намерих терминал", "info", "Копирах „claude auth login“: пусни я и влез", hide=12000)
        self._render()
        if act in STAYS and not self.typing and self.bar.isVisible():
            self._place(False, stay=True)       # the click took the keyboard: back to their app

    def _on_picked(self, row: RowSpec):
        if row.act:
            self._on_act(row.act)
        elif row.fill:
            self.bar.put(row.text)
        else:
            self.bar.field.clear()
            self.submit(row.text)

    def _copy(self, text: str):
        # A bar without the keyboard may not set the clipboard itself; the desktop's tool may.
        QGuiApplication.clipboard().setText(text)
        threading.Thread(target=lambda: _safe(desktop.clipboard_set, text.encode()), daemon=True).start()
        self.copied = True
        QTimer.singleShot(1600, self, lambda: (setattr(self, "copied", False), self._render()))

    def _watch_speaker(self):
        """The button says „Спри да четеш“ until the reading ends."""
        if self.speaker.speaking:
            QTimer.singleShot(400, self, self._watch_speaker)
        self._render()

    def open_menu(self, at=None):
        self._menu = True

        def closed():
            self._menu = False
            if not self.bar.pointer_inside():
                self._on_hover(False)
            QTimer.singleShot(200, self, back)

        def back():                 # opening the menu took the keyboard
            if not (self.typing or self._menu) and self.bar.isVisible() and self.bar.isActiveWindow():
                self._place(False, stay=True)
        if at is None:
            b = self.bar.button("menu")
            at = b.mapToGlobal(b.rect().bottomLeft()) if b else None
        status = ""
        if (w := self._work_state()) is not None:
            n = view.tools(w.steps)
            status = view.dots(view.now_doing(w)[0], f"стъпка {n}" if n else "")
        self.tray.popup(self.bar, at, status, closed)

    # ----------------------------------------------------------- voice
    def talk(self):
        if self.bar.listening:
            self.finish_talking()
            return
        self._listen()

    def _maybe_follow_up(self, tries: int = 0):
        """The spoken request is done: listen again, with the answer still on show, so they can
        answer a question or say the next thing. Silence for FOLLOW_UP_WAIT s ends it."""
        if not self.settings.follow_up or self.cancel.is_set() or not self.bar.isVisible() or self.typing:
            return
        if self.bar.listening or self.working or self.pending or self.question:
            return
        if (win := self.windows.get("voice")) is not None and win.isVisible():
            return                  # they read sentences there: the microphone is not ours
        if self.speaker.speaking:   # don't record our own voice reading the answer
            if tries < 200:
                QTimer.singleShot(300, self, lambda: self._maybe_follow_up(tries + 1))
            return
        self._listen(follow_up=True)

    def _listen(self, follow_up: bool = False):
        """Start a dictation; follow_up: by itself after an answer (then silence ends it quickly)."""
        self.follow, self.hushed = follow_up, False
        self.before = self.shown
        if not follow_up:
            self.shown = None
        self.note = self.skipped = None
        self.shrunk = self._strip_seen = False
        self.autohide.stop()
        self._hide_pending = False
        self._remember_target()
        self.speaker.stop()
        self.voice = True
        with self.work_lock:
            self.seq += 1
            self.rec_id = self.seq     # a new request; queued if the model is busy with another
            self.req_log[self.rec_id] = {"ask": [], "did": [], "reply": "", "t0": time.time()}
        self.heard = []
        self.wrapped = False
        self.live_status = "" if not self.working else self.live_status
        self.bar.listening = True
        self._stop_typing()
        if self.bar.isVisible() and not follow_up:
            self._place(False)     # it may have been left on another screen
        self._show_passive()   # without taking the focus: their app keeps it, and the bar can hide by itself
        listener = self.listener
        silence = self.settings.silence_stop
        give_up = FOLLOW_UP_WAIT if follow_up else 0.0
        long_pause = min(8.0, max(LONG_PAUSE, silence * 2))
        rec = self.rec_id

        def unfinished(_text):
            # The model, reading along, said the thought is not finished yet (WAITING).
            return self.waiting_id is not None and self.waiting_id == rec

        def run():
            try:
                text = listener.listen(on_level=lambda v: self.bridge.level.emit(v),
                                       on_phrase=lambda t: self.bridge.phrase.emit(t, rec), silence_stop=silence,
                                       give_up=give_up, quick_first=QUICK_FIRST,
                                       unfinished=unfinished, long_pause=long_pause,
                                       on_rejected=lambda score: self.bridge.skipped.emit(float(score)))
                self.bridge.heard.emit(text, rec)
            except Exception as e:
                traceback.print_exc()
                self.bridge.heard.emit("", rec)
                self.bridge.reply.emit(f"Микрофонът не проработи: {e}")

        threading.Thread(target=run, daemon=True).start()

    def finish_talking(self):
        """The person is done: stop recording; what is still being recognised gets sent."""
        self.listener.stop()

    def _drop_dictation(self):
        """Forget what they are saying, with whatever the model began to do about it. Other work
        goes on."""
        if not self.bar.listening:
            return
        with self.work_lock:
            d = self.rec_id
            reading = d is not None and self.working and self.cur_id == d
            if reading:
                self.dropped.add(d)
            else:
                self.req_log.pop(d, None)
            self.pending = [e for e in self.pending if e["id"] != d]
            if self.waiting_id == d:
                self.waiting_id = None
        if reading:                    # before the microphone goes off: held clicks wait for that
            if (ca := self.code_agent) is not None:
                ca.stop()
            if self.agent:
                self.agent.cancel.set()
        for a in (self._agents.get(self.req_level.get(d)), self.agent):
            if a is not None and d is not None:
                a.withdrawn = d        # if it has read a part of it already
        self.listener.stop(discard=True)
        self.bar.listening = False
        self.rec_id = None
        self.ahead.discard(d)
        self.heard = []
        self.hushed = True
        if self.follow:                # it followed an answer: that stays
            self.shown = self.before
        self.follow = False
        self.skipped = None
        with self.work_lock:           # what waited behind it can go
            start = bool(self.pending) and not self.working and not self._held()
            if start:
                self.working = True
        if start:
            self._start_worker()
        elif not self.working:
            self.wrapped = True
        self._render()

    def cancel_dictation(self):
        """„Откажи“ / Esc."""
        self._drop_dictation()
        if self._work_state() is not None:
            return
        if self.shown is None:
            self._note("Отказах", "close", hide=2000)
        else:
            self._hide_later()

    def _on_skipped(self, score: float):
        if self.bar.listening:
            print(f"skipped a phrase in another voice ({score:.2f})", file=sys.stderr)
            self._skip("Пропуснах фраза с чужд глас.", "Моят глас", "voice")

    def _skip(self, text: str, button: str = "", act: str = ""):
        self.skipped = (text, button, act)
        self.skip_timer.start(5000)
        self._render()

    def _unskip(self):
        self.skipped = None
        self._render()

    def _on_status(self, text: str):
        if is_waiting(text):
            return
        text = plat.ui(strip_tags(text)) if text else text   # [DONE] / [NEED_INPUT] are for Airglide, not for them
        if not text:   # just a refresh (a new request started)
            self.live_status = ""
        elif self.bar.listening or self.working:   # a late one must not cover the answer
            self.live_status = text
        self._render()

    def _on_phrase(self, text: str, rec: int | None = None):
        """A recognised piece of the dictation, while they may still be talking."""
        if not self.bar.listening or self.rec_id is None or rec not in (None, self.rec_id):
            return   # cancelled
        said = commands._clean(text)
        if self.question and (said in YES_WORDS or said in NO_WORDS):
            self._on_answered(said in YES_WORDS)
            return
        if said in STOP_WORDS:
            self.stop()
            self._note("Спрях", "stop", hide=2000)
            return
        last, when = self._last_ask
        if (self.follow and not self.heard and said and said == last and time.time() - when < 120
                and len(said.split()) >= 4 and commands.parse(text) is None):
            # The same sentence as the request just answered, heard again by the follow-up microphone:
            # an echo or the recogniser repeating itself, not a new request. (A short command said
            # again, like "надолу", is meant.)
            self._skip("Пропуснах повторение на предната фраза.")
            return
        self.heard.append(text)
        self._phrase_count += 1
        self._last_phrase_at = time.time()
        if self.settings.voice_stream:
            self._dispatch(self.rec_id, "voice", text)
        else:
            self._think_ahead(self.rec_id, text)
        self._render()

    def _think_ahead(self, d: int, text: str):
        """Act-when-I-stop mode. A plain command ends the recording at once (it is complete, and
        runs without the model). Anything else goes to the model now, so it reads, thinks and
        looks while they finish; whatever it does on the screen waits until the microphone is
        off (actions.hold_while_speaking)."""
        if d in self.ahead:
            self._dispatch(d, "voice", text)
            return
        joined = " ".join(self.heard)
        if commands.parse(joined) is not None:
            if not self.listener.mid_phrase and not sounds_unfinished(joined):
                self.finish_talking()
            return
        self.ahead.add(d)
        self._dispatch(d, "voice", joined)

    def _on_heard(self, text: str, rec: int | None = None):
        """Recording ended (by itself, by hand or cancelled)."""
        if not self.bar.listening or rec not in (None, self.rec_id):
            return   # cancelled with Esc / ■, and maybe the next one is running already
        self.bar.listening = False
        self.last_mouse = time.time()
        d, self.rec_id = self.rec_id, None
        err = self.listener.cloud_error
        if err and err != self._cloud_warned:
            self._cloud_warned = err
            if not self._strip_seen:   # the bar did not get to say it
                self.tray.tell("Разпознавам на този компютър", f"{err[:1].upper()}{err[1:]}. Може да бъркам повече.")
        if self.heard:
            self._last_ask = (commands._clean(" ".join(self.heard)), time.time())
        if d is not None and not self.settings.voice_stream and self.heard and d not in self.ahead:
            self._dispatch(d, "typed", " ".join(self.heard))
        if self.heard:
            self.resuming = None
        self.ahead.discard(d)
        with self.work_lock:
            if d is not None:
                self.ended.add(d)
                if self.waiting_id == d and d not in self.done_sent:
                    # They stopped mid-thought: let the model act on what it has.
                    self.done_sent.add(d)
                    if not (self.working and self.cur_id == d and self.code_agent is not None
                            and self.code_agent.send_more("[done speaking]")):
                        self._enqueue(d, "raw", "[done speaking]", first=True)
            start = self.pending and not self.working and not self._held()
            if start:
                self.working = True
        if start:
            self._start_worker()
        self._flush_history(d)
        self._render()
        self._wrap_up()

    # ----------------------------------------------------------- requests
    def submit(self, text: str):
        """Typed into the bar (or picked, or repeated)."""
        if self.bar.listening and not self.heard:
            self._drop_dictation()     # the microphone waited for a next request: this is it
        self.voice = False
        self.heard = []
        self.hushed = False
        if not self.working:
            self.live_status = ""
        self.speaker.stop()
        with self.work_lock:
            self.seq += 1
            d = self.seq
            self.req_log[d] = {"ask": [], "did": [], "reply": "", "t0": time.time()}
            self.ended.add(d)
        self.note = None
        self.shrunk, self.last_mouse = False, time.time()
        self._dispatch(d, "typed", text)
        self.resuming = None
        self._stop_typing()
        self._render()

    def _enqueue(self, d: int, kind: str, text: str, first: bool = False):
        """Add a piece of request d to the queue, which stays in request order (work_lock held).

        first=True puts it before the other pieces of the same request.
        """
        for e in self.pending:
            if e["id"] == d and e["kind"] == kind:
                e["texts"].append(text)
                return
        at = next((i for i, e in enumerate(self.pending)
                   if e["id"] > d or (first and e["id"] == d)), len(self.pending))
        self.pending.insert(at, {"id": d, "kind": kind, "texts": [text]})

    def unqueue(self, d: int):
        """Take a waiting request out of the queue."""
        with self.work_lock:
            out = [e for e in self.pending if e["id"] == d]
            self.pending = [e for e in self.pending if e["id"] != d]
            if out:
                self.req_log.pop(d, None)
            rid = self.run_of.pop(d, None) if out else None
        if rid:
            _safe(runs.finish, rid, "stopped", "Спряно от човека, преди да започне.")
        self._render()

    def _held(self) -> bool:
        """The next request must wait: the one before it is still being dictated (work_lock held)."""
        return bool(self.pending) and self.rec_id is not None and self.rec_id in self.started \
            and self.pending[0]["id"] > self.rec_id

    def _dispatch(self, d: int, kind: str, text: str):
        """Hand over a piece of request d.

        The request being worked on takes it at once (into the model's running turn when it
        is mid-way); any other request waits in the queue behind the current one.
        """
        if d in self.req_log:
            self.req_log[d]["ask"].append(text)
        if self.resuming and d not in self.started:
            self.hints[d] = _resume_hint(self.resuming)
        with self.work_lock:
            if self.working and self.cur_id == d and kind == "voice" and d in self.started \
                    and self.code_agent is not None and self.code_agent.send_more("[more] " + text):
                return
            self._enqueue(d, kind, text)
            if self.working or self._held():
                return   # queued behind what is running, or behind a dictation still going on
            self.working = True
        self._start_worker()

    def _start_worker(self):
        if self.agents_timer is not None and self.agents_timer.isActive():       # a setting changed a moment ago: this request must know it
            self.agents_timer.stop()
            self._idle["agents"] = self._restart_agents
        self.wrapped = False
        self.cancel.clear()
        self.autohide.stop()
        self.model_used = False
        self.note = None
        if not self.bar.listening:
            self.shown = None
            self.shrunk, self.last_mouse = False, time.time()
        self._render()
        threading.Thread(target=self._work, daemon=True).start()

    def stop(self):
        """■ / "стоп": stop the current request, the queue and the recording."""
        self.cancel.set()
        listening = self.bar.listening
        with self.work_lock:
            waiting = [e["id"] for e in self.pending if e["kind"] == "run"]
            dropped = [self.run_of.pop(d, None) for d in waiting]
            for d in {e["id"] for e in self.pending} - {self.cur_id}:
                self.req_log.pop(d, None)
            self.pending.clear()
            self.waiting_id = None
        for rid in dropped:
            if rid:
                _safe(runs.finish, rid, "stopped", "Спряно от човека, преди да започне.")
        if self.agent:
            self.agent.cancel.set()
        for ca in list(self._agents.values()):
            ca.stop()
        self.speaker.stop()
        if listening:
            self._drop_dictation()
            self.shown = self.before = None
            self._note("Отказах", "close", hide=2000)
        if self.question:
            self._on_answered(False)
        self._render()

    def _work(self):
        while True:
            with self.work_lock:
                if not self.pending or self.cancel.is_set() or self._held():
                    if self.cancel.is_set():
                        self.pending.clear()
                    self.working = False
                    prev, self.cur_id = self.cur_id, None
                    break
                entry = self.pending.pop(0)
                prev, self.cur_id = self.cur_id, entry["id"]
                if entry["id"] in self.req_log:
                    self.req_log[entry["id"]].setdefault("w0", time.time())   # work on it starts now
            if prev is not None and prev != entry["id"]:
                self._flush_history(prev)
            if self._idle and entry["id"] not in self.started:
                self._catch_up()          # a changed setting, a new conversation: from this request on
            self.bridge.status.emit("")   # refresh the queue count
            d = entry["id"]
            try:
                reply = self._handle(d, entry["kind"], entry["texts"])
            except Exception as e:
                traceback.print_exc()
                reply = self._explain_error(e)
            if d in self.dropped:   # they took the dictation back while the model was reading along
                with self.work_lock:
                    self.dropped.discard(d)
                    self.req_log.pop(d, None)
                    self.pending = [e for e in self.pending if e["id"] != d]
                    if self.waiting_id == d:
                        self.waiting_id = None
                continue
            waiting = is_waiting(reply)
            if waiting:
                self.bridge.status.emit("")   # it stopped working: no "Мисля…" left behind
            with self.work_lock:
                if waiting:
                    if d in self.done_sent and d in self.ended:
                        did = (self.req_log.get(d) or {}).get("did") or []
                        reply = strip_waiting(reply) or (
                            "Направих: " + ", ".join(did[-6:]) + "." if did else "Не разбрах докрай — кажи го пак.")
                        waiting = False
                    else:
                        self.waiting_id = d
                        if d in self.ended:
                            self.done_sent.add(d)
                            self._enqueue(d, "raw", "[done speaking]", first=True)
                elif self.waiting_id == d:
                    self.waiting_id = None
            if not waiting:
                if d in self.req_log:
                    self.req_log[d]["reply"] = reply
                with self.work_lock:
                    self.replies[d] = reply   # the latest answer of each request, until shown
                if self.pending or self.bar.listening:
                    self.bridge.status.emit(reply)   # still dictating: show it as it comes
            self._flush_history(d)
        self._flush_history(prev)
        self.bridge.done.emit("")

    def _flush_history(self, d: int | None):
        """Write what request d asked and got so far to the history, once it has an answer.

        A long dictation goes in as several entries, one per answer, rather than one at the end.
        """
        if d is None:
            return
        with self.work_lock:
            busy = any(e["id"] == d for e in self.pending)
            log = self.req_log.get(d)
            if busy or log is None or not (log["ask"] and log["reply"]) and d not in self.ended:
                return
            if self.cur_id == d and not log["reply"]:
                return             # the microphone is off, but the work on it goes on
            if d in self.ended:
                self.req_log.pop(d)
            else:
                self.req_log[d] = {"ask": [], "did": [], "reply": "", "t0": time.time()}
        if log["ask"] and log["reply"]:
            t0 = log.get("w0") or log.get("t0") or time.time()
            log["secs"] = time.time() - t0
            log["win"] = self.target
            log["name"] = icons.app_name(self.target)
            with self.work_lock:
                was = self.finished.get(d)
                self.finished[d] = log if was is None else {
                    **log, "ask": was["ask"] + log["ask"], "steps": (was.get("steps") or []) + (log.get("steps") or []),
                    "w0": was.get("w0") or t0, "secs": was["secs"] + log["secs"]}
            app = log.get("app") or (self.target or {}).get("app", "")
            _safe(history.add, " ".join(log["ask"]), log["reply"], log["did"], app,
                  steps=log.get("steps"), level=self.req_level.get(d, "").split(":")[0], seconds=log["secs"],
                  status=messages.status_of(log["reply"], bool(log.get("need")), self.cancel.is_set()),
                  run=(log.get("run") or {}).get("id", ""), conv=log.get("conv", ""))
            self.bridge.command.emit("history-refresh")
            self._read_recent()

    def _on_done(self, _=""):
        if self.live_status.endswith("…"):   # "Мисля…", "Гледам екрана…": nothing is running any more
            self.live_status = ""
        self._render()
        self._wrap_up()

    def _wrap_up(self):
        """Called when recording or the work ends: finish up once both have."""
        self._do_idle()
        if self.bar.listening or self.working or self.wrapped:
            return
        self.wrapped = True   # once per burst of work: a late signal must not show "Готово." over it
        with self.work_lock:
            ids = sorted(self.replies)[-3:]
            texts = [self.replies[k] for k in ids]
            logs = [self.finished.get(k) or {} for k in ids]
            self.replies.clear()
            self.finished.clear()
        bad = next((i for i, t in enumerate(texts) if messages.problem(t)), None)
        others = ""
        if bad is not None and len(texts) > 1:     # its buttons must act on the request that failed
            others = "\n\n".join(t for i, t in enumerate(texts) if t and i != bad)
            texts, logs = [texts[bad]], [logs[bad]]
        self.live_status = ""
        self.skipped = None
        follow, self.follow = self.follow, False
        reply = "\n\n".join(t for t in texts if t)
        if not reply and self.hushed:      # they stopped it, and that is on show already
            self._render()
            return
        if follow and not self.heard and not reply:   # the follow-up mic went unused: the answer stays
            self._hide_later()
            self._render()
            return
        if self.voice and not reply:
            if self.heard:
                self._note("Готово", "check", hide=2500)
            else:
                self._note("Не чух нищо", "mic", hide=2500)
            return
        self._on_reply(reply or "Готово.", logs, others)
        if self.voice and self.heard:
            win = self.windows.get("welcome")
            if win is not None and win.isVisible() and bad is None:
                win.first_command_done()
            if not self.cancel.is_set():
                QTimer.singleShot(400, self, self._maybe_follow_up)

    def _on_reply(self, text: str, logs: list | None = None, others: str = ""):
        """The answer is here: show it, whatever the bar was doing."""
        last = logs[-1] if logs else {}
        steps = [st for x in logs or [] for st in x.get("steps") or []]
        self.shown = Shown(text=text, ask=" ".join(last.get("ask") or []), seconds=sum(x.get("secs") or 0.0 for x in logs or []),
                           steps=steps, t0=(logs[0].get("w0") if logs else 0.0) or 0.0, app=last.get("name", ""),
                           win=last.get("win") if view.tools(steps) else None, model=self.model_used or bool(steps),
                           need=any(x.get("need") for x in logs or []), run=last.get("run"),
                           more=max(0, len(logs or []) - 1), others=others)
        self.shown_at = time.time()
        self.note, self.shrunk = None, False
        if not self.bar.isVisible():
            self.typing = False
        self._show_passive()
        if self.settings.speak_replies and not self.bar.listening:
            self.speaker.say(richtext.plain(view.ours(text)))
            self._watch_speaker()
        self._hide_later()

    def _hide_later(self):
        """An answer stays until they close it (✕, Esc, the toggle key) or start something new,
        unless they chose to hide answers after a while. A plain command's "done" goes by itself."""
        self.autohide.stop()
        a = self.shown
        if a is None or a.need or messages.problem(a.text):
            return             # it waits for them
        hide = float(self.settings.reply_hide or 0)
        if hide > 0:
            self.autohide.start(int(max(hide * 1000, len(a.text) * 60)))
        elif not a.model and len(a.text) <= 60:
            self.autohide.start(5000)

    def _handle(self, d: int, kind: str, texts: list[str]) -> str:
        if kind == "run":
            try:
                return self._do_run(d, texts[0])
            except Exception as e:
                traceback.print_exc()
                _safe(runs.finish, texts[0], "failed", f"Грешка в Airglide: {e}")
                with self.work_lock:
                    self.run_of.pop(d, None)
                return f"🤖 Задачата не стана: {e}"
        first = d not in self.started
        if kind in ("voice", "typed") and first and len(texts) == 1:
            plan = commands.parse(texts[0], self._can_open)
            if plan is not None:
                try:
                    reply = self._run_plan(plan, commands.is_bg(texts[0]))
                except NeedModel as e:
                    # "кликни на X" and X has no name in the app's accessibility tree: the model looks.
                    hint = (f"(Not found by name in the accessibility tree: «{e}»; any earlier part of "
                            "this request is done already.) ")
                    texts = [hint + texts[0]]
                else:
                    self.local_done.setdefault(d, []).append(texts[0])
                    if d in self.req_log:
                        self.req_log[d]["did"].append("без модел: " + texts[0][:60])
                    return reply
        text = " ".join(texts)
        if first and (hint := getattr(self, "hints", {}).pop(d, "")):
            text = hint + text
        if kind == "voice":
            if first:
                note = ""
                if self.local_done.get(d):
                    note = "(Already done without you from this dictation: " + "; ".join(
                        f"«{t}»" for t in self.local_done[d]) + ".) "
                # A dictation that has already ended is a whole request.
                text = note + text if d in self.ended else "[speaking] " + note + text
            else:
                text = "[more] " + text
        self.started.add(d)
        level = self.req_level.get(d)
        if level is None:
            level = self.req_level[d] = self._level_for(d, " ".join(texts))
            if level == "deep":
                self.bridge.status.emit("Мисля по-задълбочено…")
        reply = self._ask_model(text, level)
        if d not in self.dropped:
            self.last_level = (level, time.time())
        agent = self._agents.get(level) if self.settings.effective_backend() == "subscription" else self.agent
        did = list(getattr(agent, "actions", [])) if agent is not None else []
        # A task that did things but stopped without saying it is finished or needs them: send it
        # on its way again (it may have given up at an error), a few times at most.
        nudges = 0
        while (did and nudges < MAX_NUDGES.get(level, 3) and not self.cancel.is_set() and d not in self.dropped
               and not is_waiting(reply)
               and DONE_TAG not in reply and NEED_TAG not in reply
               and not any(e["id"] == d for e in self.pending)):   # newer words from them come first
            nudges += 1
            if d in self.req_log:
                self.req_log[d]["did"] += did
            self.bridge.status.emit("Продължавам към целта…")
            reply = self._ask_model(CONTINUE, level)
            did = list(getattr(agent, "actions", [])) if agent is not None else []
        if d in self.req_log:
            self.req_log[d]["did"] += did
        if level == "deep":
            self.deep_until = time.time() + DEEP_STICKY
        self.need_input = NEED_TAG in reply
        if d in self.req_log:
            self.req_log[d]["need"] = self.need_input
        return strip_tags(reply)

    # ----------------------------------------------------------- later, and going on from before
    def _continue_later(self, a: Shown):
        """The limit ends at a known time: ask it again then."""
        p = messages.problem(a.text)
        if p is None or not p.until or not a.ask:
            return
        self.settings.extra["later"] = {"at": p.until + 90, "ask": view.ours(a.ask), "began": bool(a.steps)}
        self.settings.save()

    def _every_3s(self):
        self.check_runs()
        self._do_idle()
        self._look_for_keys()
        later = self.settings.extra.get("later")
        if not later or time.time() < later.get("at", 0) or self.working or self.pending or self.bar.listening:
            return
        self.settings.extra.pop("later", None)
        _safe(self.settings.save)
        if time.time() - later["at"] > 12 * 3600:
            return             # the computer was off too long: they have moved on
        if later.get("began"):
            self.resuming = {"ask": later["ask"], "reply": "(it stopped half way: the usage limit was reached)"}
        self.submit(later["ask"])
        self._show_passive()

    def resume(self, entry: dict):
        """Go on from a request in the history: it goes with the next one as context."""
        self.shown = None
        self.resuming = entry
        if entry.get("level") in ("deep", "run"):
            self.deep_until = time.time() + DEEP_STICKY     # it needed care then, it does now
        self.show_bar()

    def repeat(self, text: str):
        self.submit(view.ours(text))
        self._show_passive()

    def try_it(self, text: str, send: bool = False):
        if send:
            self.repeat(text)
        else:
            self.shown = None
            self.show_bar()
            self.bar.put(text)

    # ----------------------------------------------------------- runs: tasks from other agents
    def check_runs(self):
        """Take new runs (`airglide run`) into the queue; act on stop requests; close instances
        nobody has used for a while."""
        for r in _safe(lambda: list(runs.unseen(self.runs_seen))) or []:
            if r.get("status") == "queued":
                self._take_run(r)
            elif r["id"] not in self.run_of.values():   # left "running" by an Airglide that is gone
                _safe(runs.finish, r["id"], "failed", "Airglide беше спрян или рестартиран по време на задачата.")
        with self.work_lock:
            taken = list(self.run_of.items())
        for d, rid in taken:
            if runs.stop_requested(rid):
                self._stop_run(d, rid)
        self._close_idle_runs()

    def _take_run(self, r: dict):
        rid = r["id"]
        from_t3 = bool((r.get("requester") or {}).get("t3_thread"))
        with self.work_lock:
            self.seq += 1
            d = self.seq
            self.req_log[d] = {"ask": ["🤖 " + r.get("task", "")], "did": [], "reply": "", "t0": time.time(),
                               "app": "T3 Code → Airglide" if from_t3 else "airglide run",
                               "run": {"t3": from_t3, "title": "", "id": rid}}
            self.ended.add(d)
            self.run_of[d] = rid
            self.req_level[d] = "run:" + (r.get("root") or rid)   # follow-ups share the instance
            self._enqueue(d, "run", rid)
            ahead = sum(1 for e in self.pending if e["id"] < d) + (1 if self.working else 0)
            start = not (self.working or self._held())
            if start:
                self.working = True
        _safe(runs.update, rid, status="queued", position=ahead, accepted=time.time())
        if not self.bar.listening:
            self.voice = False   # a run's answer is not followed by the mic
        if start:
            self._start_worker()
        else:
            self._render()

    def _stop_run(self, d: int, rid: str):
        with self.work_lock:
            queued = any(e["id"] == d for e in self.pending)
            self.pending = [e for e in self.pending if e["id"] != d]
            current = self.cur_id == d
            if queued:
                self.run_of.pop(d, None)
                self.req_log.pop(d, None)
        if queued:
            _safe(runs.finish, rid, "stopped", "Спряно, преди да започне (airglide runs stop).")
        elif current and (ca := self._agents.get(self.req_level.get(d, ""))) is not None:
            ca.stop()
        self._render()

    def _close_idle_runs(self):
        """Instances live on for follow-ups: the two used last stay up to INSTANCE_IDLE, older go."""
        with self.work_lock:
            busy = {self.req_level.get(e["id"]) for e in self.pending} | {self.req_level.get(self.cur_id)}
        idle = sorted((k for k in list(self._agents) if k.startswith("run:") and k not in busy),
                      key=lambda k: self._agents[k].last_used)
        for i, k in enumerate(idle):
            ca = self._agents[k]
            if i < len(idle) - 2 or time.time() - ca.last_used > runs.INSTANCE_IDLE:
                ca.close()
                self._agents.pop(k, None)

    def _do_run(self, d: int, rid: str) -> str:
        """Work on a run (worker thread) and write its report."""
        r = runs.load(rid) or {"id": rid, "task": ""}
        key = self.req_level.get(d) or "run:" + rid
        t0 = time.time()
        old = self._agents.get(key)
        same = bool(r.get("parent")) and old is not None and old.proc is not None and old.proc.poll() is None
        runs.update(rid, status="running", started=t0, position=0, same_instance=same)
        tid = (r.get("requester") or {}).get("t3_thread")
        title = ""
        if tid:
            title = _safe(lambda: (context.t3_show(tid, 0).get("thread") or {}).get("title", "")) or ""
            if title:
                runs.update(rid, thread_title=title)
                r["thread_title"] = title
                if d in self.req_log:
                    self.req_log[d].setdefault("run", {"t3": True, "id": rid})["title"] = title
        self.bridge.command.emit("show-passive")
        self.bridge.status.emit("Започвам…")

        def stopped():
            return self.cancel.is_set() or runs.stop_requested(rid)

        reply = self._ask_model(runs.prompt(r, same), key)
        agent = self._agents.get(key)
        did = list(getattr(agent, "actions", []) or [])
        turns = 0
        # It ends with [DONE] or [NEED_INPUT]; anything else is sent on its way again a few times.
        while not stopped() and turns < MAX_NUDGES["deep"] and DONE_TAG not in reply and NEED_TAG not in reply \
                and runs.outcome(reply, False) != "failed":
            turns += 1
            if is_waiting(reply):
                reply = self._ask_model("[done speaking]", key)
            else:
                self.bridge.status.emit("Продължавам към целта…")
                reply = self._ask_model(CONTINUE, key)
            did += list(getattr(agent, "actions", []) or [])
        status = runs.outcome(reply, stopped())
        clean = strip_tags(strip_waiting(reply) if is_waiting(reply) else reply)
        if status == "stopped":
            clean = "Спряно, преди да свърши." + (f" Последно: {clean}" if clean and clean != "Спрях." else "")
        with self.work_lock:
            log = self.req_log.get(d) or {}
            steps = list(log.get("steps") or [])
            if d in self.req_log:
                self.req_log[d]["did"] += did
                self.req_log[d]["need"] = status == "need_input"
        shot = ""
        try:
            img = desktop.capture()
            img.thumbnail((1600, 1600))
            img.save(runs.folder(rid) / "screen.png")
            shot = str(runs.folder(rid) / "screen.png")
        except Exception as e:
            print(f"run {rid}: no screenshot ({e!r})", file=sys.stderr)
        _safe(runs.finish, rid, status, clean, steps, did, shot, time.time() - t0,
              extra={"effort": agent.effort() if agent is not None and hasattr(agent, "effort") else ""})
        with self.work_lock:
            self.run_of.pop(d, None)
        return "🤖 " + clean

    def _explain_error(self, e: Exception) -> str:
        try:
            import anthropic
            if "credit balance" in str(e).lower():
                return ("Ключът работи, но в Anthropic акаунта няма кредит. Зареди от "
                        "platform.claude.com → Billing и опитай пак.")
            if isinstance(e, anthropic.AuthenticationError):
                return "API ключът не е валиден. Смени го от ⋯ → Настройки."
            if isinstance(e, anthropic.PermissionDeniedError):
                return "Ключът няма достъп до този модел."
            if isinstance(e, anthropic.RateLimitError):
                return "Твърде много заявки — опитай пак след малко."
            if isinstance(e, anthropic.APIConnectionError):
                return "Няма връзка с Anthropic. Провери интернета."
            if isinstance(e, anthropic.APIStatusError):
                return f"Грешка от модела ({e.status_code}): {str(e)[:160]}"
        except ImportError:
            pass
        return f"Нещо се обърка: {e}"

    def _can_open(self, name: str) -> bool:
        return desktop.find_app(name) is not None or desktop.find_window(name) is not None

    def _ask_model(self, text: str, level: str = "quick") -> str:
        self.model_used = True
        d = self.cur_id

        def stopped():
            return self.cancel.is_set() or d in self.dropped
        if self.settings.effective_backend() == "subscription":
            ca = self._code(level)
            ca.asked_as, ca.called_off = d, stopped
            def answered(t):
                if t and not is_waiting(t):
                    self.bridge.status.emit(strip_tags(t))
            reply = ca.run(text, self.bridge.status.emit, on_answer=answered)
            if d in self.req_log:
                self.req_log[d]["conv"] = ca.conv
            return reply
        key = config.get_api_key()
        if not key:
            loose = commands.parse(text)
            if loose and loose.steps and loose.steps[0].do in ("open", "switch"):
                return f"Не намерих „{loose.steps[0].arg}“."
            if config.KEYRING_USER in config.unread:
                return f"{plat.KEYRING} не се отваря, а API ключът ти е там. Отключи го и опитай пак."
            return ("За това ми трябва модел. Избери абонамент или добави API ключ от ⋯ → Настройки. "
                    "Без модел мога: „отвори …“, „нов таб“, „превърти надолу“, сметки и др.")
        if self.agent is None or self.agent.api_key != key:
            from .agent import Agent
            from .actions import Env
            env = Env(vin=self.vin, desktop_w=self.desktop_w, desktop_h=self.desktop_h,
                      status=self.bridge.status.emit, confirm=self._confirm,
                      point=self.bridge.point.emit, focus_target=self._focus_target,
                      target_info=lambda: self.target, dictation=self._dictation_state, request_id=lambda: self.cur_id)
            self.agent = Agent(self.settings, key, env)
        self.agent.settings, self.agent.level = self.settings, level.split(":")[0]
        self.agent.asked_as, self.agent.called_off = d, stopped
        return self.agent.run(text)

    def _warm_model(self):
        """Start Claude Code ahead of time (both conversations) so the first request answers quickly."""
        if self.settings.effective_backend() == "subscription":
            levels = {"quick": ["quick"], "deep": ["deep"]}.get(self.settings.think_mode, ["quick", "deep"])
            for level in levels:
                threading.Thread(target=self._code(level).warm, daemon=True).start()

    # ----------------------------------------------------------- the two conversations
    def _code(self, level: str):
        """The Claude Code conversation for a level, made when first needed."""
        from .claude_code import CodeAgent
        ca = self._agents.get(level)
        if ca is None:
            ca = self._agents[level] = CodeAgent(self.settings, lambda: self.target, level.split(":")[0])
            ca.on_trace = self._trace_from_worker
        ca.settings = self.settings
        return ca

    def _close_agents(self, wait: bool = False, runs_too: bool = True):
        """Closing takes up to a few seconds: in a thread, unless the app is ending."""
        keep = {} if runs_too else {k: ca for k, ca in self._agents.items() if k.startswith("run:")}
        gone, self._agents = [ca for k, ca in self._agents.items() if k not in keep], keep
        for ca in gone:
            if wait:
                ca.close()
            else:
                threading.Thread(target=lambda ca=ca: _safe(ca.close), daemon=True).start()

    @property
    def code_agent(self):
        """The conversation the request being worked on went to (None before it started)."""
        level = self.req_level.get(self.cur_id) if self.cur_id is not None else None
        return self._agents.get(level) if level else None

    def _level_for(self, d: int, text: str) -> str:
        """Quick (little thinking) for short commands, deep for anything with a goal, and for
        follow-ups to a deep task, which keep its conversation."""
        mode = self.settings.think_mode
        if mode in ("quick", "deep"):
            return mode
        words = len(text.split())
        level, when = getattr(self, "last_level", ("", 0.0))
        if GO_ON.fullmatch(text) and time.time() - when < DEEP_STICKY and level in ("quick", "deep"):
            return level           # „продължи“: in the conversation that was stopped or has just answered
        if time.time() < self.deep_until and (self.need_input or words <= 8 or DEEP_WORDS.search(text)):
            return "deep"
        if words >= 7 or (words >= 2 and DEEP_WORDS.search(text)):
            return "deep"
        return "quick"

    def _trace_from_worker(self, kind: str, text: str):
        """A step of the work (any thread): kept for the history, shown live in the bar."""
        d = self.cur_id
        with self.work_lock:
            log = self.req_log.get(d) if d is not None else None
            if log is not None:
                log.setdefault("steps", []).append({"k": kind, "text": text, "t": round(time.time(), 1)})
        self.bridge.trace.emit(kind, text)

    def _when_idle(self, name: str, job):
        """Do it now, or once the work going on is over."""
        if self.working or self.pending or self.bar.listening:
            self._idle[name] = job
        else:
            job()

    def _do_idle(self):
        if self._idle and not (self.working or self.pending or self.bar.listening):
            self._catch_up()

    def _catch_up(self):
        """What waited for the task to end (any thread)."""
        with self.work_lock:
            jobs, self._idle = list(self._idle.values()), {}
        for job in jobs:
            _safe(job)

    def new_conversation(self):
        _safe(history.clear)

        def fresh():
            if self.agent:
                self.agent.reset()
            self._close_agents(runs_too=False)
            self.deep_until, self.need_input = 0.0, False
            self._warm_model()
        self._when_idle("fresh", fresh)
        self.resuming = self.shown = None
        self.show_bar()
        self.note = ("Започваме начисто", "fresh", "Историята остава")
        self._render_now()

    # Called from worker threads.
    def _confirm(self, question: str) -> bool:
        if not self.settings.confirm_risky:
            return True   # they turned confirmations off: approve without asking
        self._answered.clear()
        self._answer = []
        d, end = self.cur_id, time.time() + 590      # at 600 s the tool server takes silence for a no
        self.bridge.ask.emit(question)
        while not self._answered.wait(0.2):
            if self.cancel.is_set() or self.cur_id != d or time.time() > end:
                self.bridge.command.emit("question-over")
                return False
        return bool(self._answer and self._answer[0])

    def _on_ask(self, question: str):
        self.question = question
        if self.bar.isVisible() and not self.typing:
            self._place(False)
        self._show_passive()
        if self.settings.speak_replies:
            self.speaker.say(question)

    def _on_answered(self, ok: bool):
        self.question = ""
        self._answer = [ok]
        self._answered.set()
        self._render()

    def _dictation_state(self) -> dict | None:
        """For sends: is the request being worked on still being dictated? (any thread)"""
        d = self.cur_id
        if d is None:
            return None
        if d in self.dropped:   # taken back: whatever was held must not run now that the mic is off
            return {"active": True, "phrases": self._phrase_count, "quiet": 0.0, "recognising": True, "unread": True,
                    "pause": 60.0, "hold": True}
        listener = self.listener
        active = bool(self.bar.listening and self.rec_id is not None and self.rec_id == d)
        ca = self.code_agent
        unread = bool(ca is not None and ca.in_turn and ca.taken < ca.sent) or \
            any(e["id"] == d for e in list(self.pending))
        if not active and not unread:
            return None
        last = max(getattr(listener, "last_voice", 0.0), self._last_phrase_at)
        return {"active": active, "phrases": self._phrase_count, "quiet": time.time() - last,
                "recognising": bool(active and getattr(listener, "recognising", False)),
                "unread": unread, "pause": float(self.settings.send_pause or 6.0),
                "hold": not self.settings.voice_stream}

    def _focus_target(self) -> dict | None:
        """Make sure keys go to the person's app, not to this bar."""
        active = _safe(kwin.active_window)
        if self._workable(active):
            self.target = active
            return active
        if not self._workable(self.target):
            self.target = _safe(desktop.browser_window)
        if self.target:
            _safe(kwin.activate, self.target["id"])
            time.sleep(0.15)
        return self.target

    def _run_plan(self, plan: commands.Plan, bg: bool) -> str:
        replies = [plan.reply] if plan.reply else []
        named_t3 = None   # "отвори T3 Code и напиши…": they named it, so keys go there

        def aim():
            if named_t3:
                _safe(kwin.activate, named_t3["id"])
                time.sleep(0.15)
                return named_t3
            return self._focus_target()

        d = self.cur_id

        def stopped():
            return self.cancel.is_set() or d in self.dropped

        for step in plan.steps:
            if stopped():
                return "Спрях."
            if step.risky and self.settings.confirm_risky:
                what = {"ctrl+w": "затворя таба", "close": "затворя прозореца"}.get(step.arg, f"натисна {step.arg}")
                if not self._confirm(f"Да {what}?" if bg else f"OK to {what}?"):
                    return "Добре, не го правя." if bg else "OK, I won't."
            if step.do == "open":
                w = desktop.find_window(step.arg, allow_protected=True)
                if w:
                    kwin.activate(w["id"])
                    self.target = w if self._workable(w) else self.target
                    named_t3 = w if desktop.is_protected(w) else None
                    continue
                app = desktop.find_app(step.arg)
                if not app:
                    return f"Не намерих „{step.arg}“." if bg else f"I couldn't find {step.arg}."
                self.bridge.status.emit(f"Отварям {app.name}…")
                desktop.launch(app)
                w = (desktop.wait_for_window(step.arg, timeout=8, stop=self.cancel)
                     or desktop.wait_for_window(app.name, 2, stop=self.cancel))
                if w:
                    kwin.activate(w["id"])
                    self.target = w if self._workable(w) else self.target
                    named_t3 = w if desktop.is_protected(w) else None
            elif step.do == "wait_app":
                w = desktop.wait_for_window(step.arg, timeout=8, stop=self.cancel)
                if w:
                    kwin.activate(w["id"])
                    self.target = w if self._workable(w) else self.target
                    named_t3 = w if desktop.is_protected(w) else None
                    time.sleep(0.6)
            elif step.do == "switch":
                w = desktop.find_window(step.arg, allow_protected=True)
                if not w:
                    app = desktop.find_app(step.arg)
                    if not app:
                        return f"„{step.arg}“ не е отворено." if bg else f"{step.arg} isn't open."
                    desktop.launch(app)
                    w = desktop.wait_for_window(step.arg, timeout=8, stop=self.cancel)
                if w:
                    kwin.activate(w["id"])
                    self.target = w if self._workable(w) else self.target
                    named_t3 = w if desktop.is_protected(w) else None
            elif step.do == "key":
                aim()
                self.vin.press(plat.keys(step.arg))
                time.sleep(0.05)
            elif step.do == "type":
                target = aim()
                desktop.paste_text(self.vin, step.arg, target)
            elif step.do == "scroll":
                target = aim()
                x = y = None
                if target:
                    x, y = target["x"] + target["w"] / 2, target["y"] + target["h"] / 2
                self.vin.scroll(step.arg, 5, x, y)
            elif step.do == "window":
                target = aim()
                if not target:
                    return "Няма прозорец отпред." if bg else "There's no window in front."
                if step.arg == "close":
                    kwin.close_window(target["id"])
                elif step.arg == "minimize":
                    kwin.set_minimized(target["id"], True)
                elif step.arg == "maximize":
                    kwin.toggle_maximized(target["id"])
            elif step.do == "url":
                self.bridge.status.emit("Отварям в Zen…")
                w = desktop.open_url(step.arg, stop=self.cancel)
                if w and self._workable(w):
                    self.target = w
            elif step.do == "click_name":
                from . import a11y
                target = aim()
                found = a11y.find(target, step.arg) if target and a11y.available() else []
                if stopped():               # it may have been looked for for seconds
                    return "Спрях."
                if not found:
                    raise NeedModel(step.arg)
                e = found[0]
                if not a11y.press(e):
                    if not a11y.in_window(e, target):
                        raise NeedModel(step.arg)      # it has to be scrolled to first
                    self.vin.click(e.x, e.y)
                replies.append(f"Натиснах „{e.name}“." if bg else f"Pressed “{e.name}”.")
            elif step.do == "run":
                subprocess.Popen(shlex.split(step.arg), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
        if stopped():                       # during the last step
            return "Спрях."
        return " ".join(r for r in replies if r) or ("Готово." if bg else "Done.")

    # ----------------------------------------------------------- windows
    def busy(self) -> bool:
        return bool(self.working or self.pending)

    def _window(self, name: str):
        if name not in self.windows:
            if name == "settings":
                from .ui.settings_win import SettingsWindow as W
            elif name == "history":
                from .ui.history_win import HistoryWindow as W
            elif name == "help":
                from .ui.help_win import HelpWindow as W
            elif name == "voice":
                from .ui.voice_win import VoiceWindow as W
            else:
                from .ui.welcome_win import WelcomeWindow as W
            self.windows[name] = W(self)
        return self.windows[name]

    def _open(self, name: str):
        """Bring a window forward. The bar floats above everything, so with nothing to say it goes."""
        w = self._window(name)
        w.open()
        waits = self.busy() or self.bar.listening or self.question or self.shown is not None and self.shown.need
        if self.bar.isVisible() and not waits:
            self._close_bar()
        return w

    def open_settings(self, page: str = ""):
        if page:
            self._window("settings").show_page(page)
        self._open("settings")

    def open_history(self, entry: dict | None = None, latest: bool = False):
        if latest and entry is None:
            entry = next(iter(reversed(_safe(history.entries, 5) or [])), None)
        w = self.history_win = self._open("history")
        if entry:
            w.show_entry(entry)

    def open_help(self):
        self._open("help")

    def open_voice(self):
        if self.bar.listening:
            self._drop_dictation()     # the microphone is needed there
        self._open("voice")

    def open_welcome(self):
        self._open("welcome")

    def changed(self, what: str = "live"):
        """A setting was saved. What is costly waits for a pause in the changes and for the task."""
        if what == "look":
            s = self.settings
            T.set(s.ui("theme"), s.ui("text_scale"), s.ui("less_motion"))
            if self.bar.isVisible():
                self._place(None, stay=True)       # another text size is another width: keep it centred
        elif what == "speech":
            self.speech_timer.start(600)
        elif what == "agents":
            self.agents_timer.start(1500)
        if what in ("speech", "agents") and (win := self.windows.get("welcome")) is not None and win.isVisible():
            win.look(full=True)        # a key was added in the settings
        self.rows_key = None
        self._render()

    def _apply_speech(self):
        """A new listener with the new keys, words and voice. The keys may take a while to come
        (a locked wallet), so it is made in a thread."""
        self._speech_seq = seq = getattr(self, "_speech_seq", 0) + 1

        def make():
            new = _safe(self._make_listener)
            if new is not None and seq == self._speech_seq:
                self.bridge.listener.emit(new)
        threading.Thread(target=make, daemon=True).start()

    def _shut(self) -> bool:
        """Keys for the recognition are in a wallet that stays closed."""
        return self.settings.speech_service == "groq" and not config.unread.isdisjoint(
            (config.GROQ_USER, config.CLOUDFLARE_USER))

    def _look_for_keys(self):
        """KWallet stayed closed when keys were needed: once it is open, they are read. Only that
        counts, not that it is open: it may be open to others and still refuse Airglide."""
        if not config.unread or self.looking_for_keys:
            return
        self.looking_for_keys = True

        def look():
            was, self.wallet_was_open = self.wallet_was_open, bool(_safe(config.wallet.is_open))
            self.looking_for_keys = False
            if self.wallet_was_open and not was:
                self.bridge.unlocked.emit()
        threading.Thread(target=look, daemon=True).start()

    def _on_unlocked(self):
        shut = self._shut()
        config.unread.clear()
        if shut:
            self._apply_speech()

    def _on_listener(self, new: Listener):
        if self.bar.listening:
            self.late = new
            self.late_timer.start(1000)
            return
        self.late = None
        self.late_timer.stop()
        old, self.listener = self.listener, new
        if (old.model_size, old.language) == (new.model_size, new.language):
            new._model = old._model        # the loaded model stays
        self._cloud_warned = ""
        self._load_listener()
        self._render()

    def _restart_agents(self):
        self.agent = None
        self._close_agents()
        self._warm_model()

    def quit(self):
        v = self.windows.get("voice")
        if v is not None and v.isVisible() and not v.close():
            v.open()               # it asks about what they read; quitting once more goes through
            return
        self.bar.hide()
        for w in self.windows.values():
            w.close()
        self.stop()
        self._close_agents(wait=True)
        self.tray.icon.hide()
        self.placer.close()
        self.vin.close()
        self.app.quit()


def _resume_hint(e: dict) -> str:
    """The earlier request, for the model."""
    did = ", ".join(e.get("did") or [])[:600]
    return ("(Go on from this earlier request of theirs: «" + str(e.get("ask", ""))[:1500] + "»"
            + (f" → did: {did}" if did else "") + " → answered: «" + str(e.get("reply", ""))[:2500]
            + "». Check where things stand now before you act.) ")


def main(argv: list[str]) -> int:
    # The D-Bus loop runs GLib's default context on its own thread; Qt must not claim it.
    os.environ["QT_NO_GLIB"] = "1"
    cmd = argv[1] if len(argv) > 1 else "show"
    if not kwin.claim_name():
        # Already running: hand the command over.
        if cmd == "background":
            return 0
        if cmd == "open":   # the Mac app opened again (Finder, Spotlight): show the bar
            cmd = "show"
        return 0 if kwin.send_command(cmd if cmd in ("toggle", "talk", "show", "quit") else "show") else 1
    if cmd == "quit":
        return 0
    QGuiApplication.setDesktopFileName("airglide")
    app = QApplication(argv)
    if plat.MAC:
        # A menu bar app: no Dock icon, and showing the bar doesn't pull the person out of their app.
        from AppKit import NSApplication
        NSApplication.sharedApplication().setActivationPolicy_(1)   # accessory
    app.setApplicationName("Airglide")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(icons.app_icon())
    ag = Airglide(app)
    if cmd == "talk":
        QTimer.singleShot(300, ag.talk)
    elif cmd in ("toggle", "show") and ag.settings.ui("welcomed"):   # the first time the welcome window opens instead
        QTimer.singleShot(300, ag.show_bar)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
