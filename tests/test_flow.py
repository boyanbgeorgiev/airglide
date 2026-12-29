"""The app from the outside: what the bar shows while they talk, type, wait, stop. The desktop,
the microphone and Claude are stand-ins."""
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from airglide import app as A  # noqa: E402
from airglide import config, history, runs  # noqa: E402

WIN = {"id": "w1", "app": "zen", "desktopFile": "zen", "title": "GitHub", "x": 0, "y": 0, "w": 900, "h": 700}


class Mic:
    """A listener that hears what the test says."""
    cloud, cloud_error, model_size, language, _model, voice_check = None, "", "small", "bg", None, None
    mid_phrase, last_voice, closing, recognising = False, 0.0, None, False

    def __init__(self):
        self.on_phrase = None
        self.off = threading.Event()
        self.dropped = False

    def listen(self, on_phrase=None, on_rejected=None, **_):
        self.off.clear()
        self.dropped, self.on_phrase, self.on_rejected = False, on_phrase, on_rejected
        self.off.wait(20)
        return ""

    def stop(self, discard=False):
        self.dropped = discard
        self.off.set()

    def engine_now(self):
        return "groq/whisper-large-v3"

    def load(self):
        pass


class Claude:
    """A conversation whose answers the test gives."""
    def __init__(self, settings, target, level="quick"):
        self.level, self.settings = level, settings
        self.actions, self.asked, self.more = [], [], []
        self.answer: list = []
        self.go = threading.Event()
        self.in_turn, self.sent, self.taken, self.proc, self.last_used = False, 0, 0, None, time.time()
        self.on_trace = None
        self.stopped, self.conv = False, level

    def run(self, text, status, on_answer=None):
        self.stopped, self.in_turn = False, True
        self.asked.append(text)
        status("Мисля…")
        while not self.go.wait(.01):
            if self.stopped:
                self.in_turn = False
                return "Спрях."
        self.go.clear()
        self.in_turn = False
        return "Спрях." if self.stopped else self.answer.pop(0)

    def reply(self, text):
        self.answer.append(text)
        self.go.set()

    def send_more(self, text):
        if self.in_turn:
            self.more.append(text)
        return self.in_turn

    def stop(self):
        self.stopped = True

    def warm(self):
        pass

    def reset(self):
        pass

    def close(self):
        self.stopped = True

    def effort(self):
        return "high"


class Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = __import__("pathlib").Path(self.tmp.name)
        self.placed = []

        def place(caption, mode, **want):
            self.placed.append(want)
            return {"x": 0, "y": want.get("y", 0) - 28, "top": 0, "bottom": 1080}
        self.mic = Mic()
        kwin = {n: mock.DEFAULT for n in ("on_command", "export_app", "watch_activation", "active_window", "activate")}
        for p in (mock.patch.multiple(A.kwin, place_own=place, own_offset=lambda *a: None,
                                      register_shortcuts=lambda *a: {"toggle": True, "talk": True},
                                      shortcut_names=lambda *a: {"toggle": A.plat.TOGGLE_KEY, "talk": A.plat.TALK_KEY},
                                      **kwin),
                  mock.patch.object(A, "VirtualInput", mock.Mock()),
                  mock.patch.object(A.desktop, "desktop_size", lambda: (1920, 1080)),
                  mock.patch.object(A.desktop, "apps", lambda: []),
                  mock.patch.object(A.desktop, "find_window", lambda *a, **k: None),
                  mock.patch.object(A.desktop, "clipboard_set", lambda b: None),
                  mock.patch.object(A.Airglide, "_make_listener", lambda s, keys=True: self.mic),
                  mock.patch.object(A.Airglide, "_load_listener", lambda s: None),
                  mock.patch.object(A.Airglide, "_warm_model", lambda s: None),
                  mock.patch("airglide.claude_code.CodeAgent", Claude),
                  mock.patch("airglide.a11y.enable", lambda: None),
                  mock.patch("airglide.t3app.prepare", lambda wanted=True: False),
                  mock.patch.object(config, "SETTINGS_FILE", root / "settings.json"),
                  mock.patch.object(config, "CONFIG_DIR", root),
                  mock.patch.object(history, "FILE", root / "history.jsonl"),
                  mock.patch.object(history, "DATA_DIR", root),
                  mock.patch.object(runs, "RUNS", root / "runs")):
            p.start()
            self.addCleanup(p.stop)
        if A.plat.MAC:
            p = mock.patch("airglide.macperm.ask_first_time", lambda: None)
            p.start()
            self.addCleanup(p.stop)
        config.Settings(backend="subscription", extra={"v": 3, "welcomed": True, "less_motion": True}).save()
        self.ag = A.Airglide(self.app)
        self.ag.runs_timer.stop()
        self.ag.front = self.ag.target = dict(WIN)
        self.bar = self.ag.bar

    def tearDown(self):
        ag = self.ag
        ag.stop()
        for ca in ag._agents.values():
            ca.stopped = True
        self.wait(lambda: not ag.working)
        ag.bar.hide()
        ag.tray.icon.hide()
        ag.runs_timer.stop()
        ag.placer.close()
        self.spin(.05)
        for w in (*ag.windows.values(), ag.bar, ag.pointer, ag.tray, ag):      # or the next tests restyle them all
            w.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.tmp.cleanup()

    # ---- the keys
    def look(self, is_open):
        with mock.patch.object(config.wallet, "is_open", lambda: is_open):
            self.ag._look_for_keys()
            self.wait(lambda: not self.ag.looking_for_keys)
        self.spin(.05)

    def test_a_locked_wallet_is_read_once_it_opens(self):
        ag = self.ag
        for new in (Mic(), Mic()):
            with self.subTest(cloud=new.cloud), mock.patch.object(config, "unread", {config.CLOUDFLARE_USER}), \
                    mock.patch.object(ag, "_apply_speech") as read:
                ag.wallet_was_open = False
                self.look(False)
                read.assert_not_called()
                self.look(True)
                read.assert_called_once()
                self.assertFalse(config.unread)

    def test_open_to_others_but_not_to_airglide(self):
        """It asks once more, not every three seconds."""
        ag = self.ag
        with mock.patch.object(config, "unread", {config.GROQ_USER}), \
                mock.patch.object(ag, "_apply_speech", side_effect=lambda: config.unread.add(config.GROQ_USER)) as read:
            for _ in range(4):
                self.look(True)
            read.assert_called_once()
            self.look(False)
            self.look(True)
            self.assertEqual(read.call_count, 2)

    def test_nothing_is_asked_while_the_keys_are_known(self):
        with mock.patch.object(config.wallet, "is_open", side_effect=AssertionError):
            self.ag._look_for_keys()
        self.assertFalse(self.ag.looking_for_keys)

    def test_a_new_listener_waits_for_the_end_of_the_dictation(self):
        ag, old, first, second = self.ag, self.ag.listener, Mic(), Mic()
        with mock.patch.object(ag, "_apply_speech") as read, mock.patch.object(ag, "_load_listener"):
            ag.bar.listening = True
            ag._on_listener(first)
            ag._on_listener(second)
            self.spin(1.2)
            self.assertIs(ag.listener, old)
            ag.bar.listening = False
            self.wait(lambda: ag.listener is not old)
            self.assertIs(ag.listener, second)
            self.assertIsNone(ag.late)
            read.assert_not_called()                  # the keys are not read again each second
        ag.listener = old

    # ---- helpers
    def spin(self, s=.05):
        end = time.time() + s
        while time.time() < end:
            self.app.processEvents()
            time.sleep(.003)

    def wait(self, cond, s=5.0):
        end = time.time() + s
        while time.time() < end:
            self.app.processEvents()
            if cond():
                return
            time.sleep(.003)
        self.fail(f"waited in vain; the bar shows {self.name()}: {self.bar.view and self.bar.view.title}")

    def name(self):
        return self.bar.view.name if self.bar.view else ""

    def shows(self, name):
        self.wait(lambda: self.bar.isVisible() and self.name() == name)

    def say(self, text):
        self.wait(lambda: self.mic.on_phrase is not None and not self.mic.off.is_set())
        self.mic.on_phrase(text)
        self.spin()

    def claude(self, level="deep"):
        self.wait(lambda: level in self.ag._agents and self.ag._agents[level].in_turn)
        return self.ag._agents[level]

    def parts(self, kind):
        return [p for p in self.bar.view.body if p[0] == kind]

    # ---- typing
    def test_typed_request_answer_and_history(self):
        self.ag.toggle()
        self.shows("type")
        self.wait(lambda: self.placed)                                # in a thread of its own
        self.assertTrue(self.placed[-1]["activate"])
        self.bar.field.setText("Провери дали минаха тестовете")
        self.bar.send()
        self.shows("work")
        self.wait(lambda: self.placed[-1]["activate"] is False)      # the keyboard is theirs again
        self.assertIn("Провери дали минаха тестовете", self.bar.view.meta)
        ca = self.claude()
        ca.on_trace("tool", "click_element: Натискам «#42»")
        self.shows("steps")
        ca.actions = ["click(#42)"]
        ca.reply("Всички минаха. [DONE]")
        self.shows("answer")
        self.assertEqual(self.parts("answer")[0][1], "Всички минаха.")
        self.assertEqual(self.bar.view.title, "Провери дали минаха тестовете")
        e = history.entries()[-1]
        self.assertEqual((e["ask"], e["reply"], len(e["steps"])), ("Провери дали минаха тестовете", "Всички минаха.", 1))
        self.assertFalse(self.bar.listening)                          # typed: the microphone stays off
        self.ag._on_act("steps")
        self.spin()
        self.assertTrue(self.parts("steps"))

    def test_toggle_goes_between_field_task_and_hidden(self):
        self.ag.submit("Намери влак до Пловдив утре")
        self.ag._show_passive()
        self.shows("work")
        self.ag.toggle()
        self.shows("type")
        self.assertTrue(self.parts("work"))                           # the task is still in sight
        with mock.patch.object(self.bar, "isActiveWindow", lambda: True):
            self.ag.toggle()
        self.shows("work")
        self.claude().reply("Има в 7:10. [DONE]")
        self.shows("answer")
        self.ag.toggle()
        self.shows("type")
        self.assertTrue(self.parts("answer"))                         # and so is the answer
        with mock.patch.object(self.bar, "isActiveWindow", lambda: True):
            self.ag.toggle()
        self.assertFalse(self.bar.isVisible())

    def test_queue_can_be_seen_and_emptied(self):
        self.ag.submit("Първо провери тестовете")
        self.claude()
        self.ag.submit("После напиши на Мария")
        self.ag.submit("Накрая провери пощата")
        self.ag._show_passive()
        self.wait(lambda: self.parts("queue") and len(self.parts("queue")[0][1]) == 2)
        self.ag.unqueue(self.parts("queue")[0][1][0][0])
        self.wait(lambda: len(self.parts("queue")[0][1]) == 1)
        self.assertEqual(self.parts("queue")[0][1][0][1], "Накрая провери пощата")
        self.ag.stop()
        self.shows("answer")
        self.assertEqual(self.parts("answer")[0][1], "Спрях.")
        self.assertEqual(history.entries()[-1].get("status"), "stopped")
        self.assertFalse(self.ag.pending)

    def test_local_command_is_a_small_pill_that_goes_away(self):
        self.ag.submit("колко е 84 по 36")
        self.ag._show_passive()
        self.shows("done")
        self.assertTrue(self.bar.view.pill)
        self.assertTrue(self.ag.autohide.isActive())

    # ---- talking
    def test_dictation_work_answer_follow_up(self):
        self.ag.talk()
        self.shows("listen")
        self.assertTrue(self.bar.listening)
        self.wait(lambda: self.placed)                                # in a thread of its own
        self.assertFalse(self.placed[-1]["activate"])
        self.say("Провери дали минаха тестовете.")
        ca = self.claude()                                            # it reads along…
        self.assertIn("[speaking]", ca.asked[0])
        self.assertEqual(self.bar.view.title, "Слушам и вече мисля")
        self.assertTrue(self.ag._dictation_state()["hold"])           # …and holds its clicks
        self.assertTrue(self.ag._dictation_state()["active"])
        self.ag.talk()
        self.shows("work")
        self.assertFalse((self.ag._dictation_state() or {}).get("active"))
        ca.reply("Минаха. [DONE]")
        self.shows("answer")
        self.shows("follow")                                          # by itself, the answer still there
        self.assertTrue(self.parts("answer"))
        self.mic.stop()                                               # nobody spoke
        self.shows("answer")

    def test_cancel_drops_only_the_dictation(self):
        self.ag.submit("Провери дали минаха тестовете")
        work = self.claude()
        self.ag.talk()
        self.shows("listen")
        self.say("и после изпрати на")
        self.assertTrue(self.ag.pending)
        self.ag.cancel_dictation()
        self.shows("work")
        self.assertFalse(self.ag.pending)
        self.assertFalse(work.stopped)
        work.reply("Минаха. [DONE]")
        self.shows("answer")
        self.assertEqual([e["ask"] for e in history.entries()], ["Провери дали минаха тестовете"])

    def test_cancel_while_it_reads_along_never_clicks(self):
        self.ag.talk()
        self.say("Изпрати писмото на Мария.")
        ca = self.claude("quick" if "quick" in self.ag._agents else "deep")
        d = self.ag.cur_id
        self.ag.cancel_dictation()
        self.assertTrue(ca.stopped)
        st = self.ag._dictation_state()
        if self.ag.cur_id == d:
            self.assertTrue(st["active"] and st["hold"])              # a click held back stays held
        self.wait(lambda: not self.ag.working)
        self.shows("note")
        self.assertEqual(self.bar.view.title, "Отказах")
        self.assertEqual((ca.asked_as, ca.withdrawn), (d, d))          # its next message says it was taken back
        self.assertFalse(hasattr(self.ag, "last_level"))               # „продължи“ is not about it

    def test_the_end_of_a_cancelled_dictation_does_not_end_the_next(self):
        self.ag.talk()
        first = self.ag.rec_id
        self.ag.cancel_dictation()
        self.ag.talk()
        self.assertNotEqual(self.ag.rec_id, first)
        self.ag._on_phrase("старо", first)               # still being recognised when it was cancelled
        self.ag._on_heard("", first)
        self.assertTrue(self.ag.bar.listening)
        self.assertEqual(self.ag.heard, [])
        self.ag._on_heard("", self.ag.rec_id)
        self.assertFalse(self.ag.bar.listening)

    def test_stop_while_a_button_is_looked_for(self):
        for found in ([mock.Mock()], []):
            looking, go_on = threading.Event(), threading.Event()

            def find(*_):
                looking.set()
                go_on.wait(5)
                return found
            with mock.patch("airglide.a11y.find", find), mock.patch("airglide.a11y.available", lambda: True), \
                    mock.patch("airglide.a11y.press") as press:
                self.ag.submit("натисни бутона Изпрати")
                self.assertTrue(looking.wait(5))
                self.ag.stop()
                go_on.set()
                self.wait(lambda: not self.ag.working)
            press.assert_not_called()
            self.assertEqual([ca.asked for ca in self.ag._agents.values()], [])

    def test_a_stop_before_the_model_is_asked_is_kept(self):
        ca = self.ag._code("quick")
        self.ag.cur_id = 5
        go = threading.Thread(target=lambda: self.ag._ask_model("x", "quick"), daemon=True)
        go.start()
        self.wait(lambda: ca.in_turn)
        self.assertFalse(ca.called_off())
        self.ag.cancel.set()
        self.assertTrue(ca.called_off())
        ca.stop()
        go.join(5)
        self.assertEqual(history.entries(), [])

    def test_cancel_in_a_follow_up_brings_the_answer_back(self):
        self.ag.talk()
        self.say("Провери дали минаха тестовете.")
        self.ag.talk()
        self.claude().reply("Минаха. [DONE]")
        self.shows("follow")
        self.say("а виж и")
        self.shows("listen")
        self.ag._on_escape()
        self.shows("answer")
        self.assertEqual(self.parts("answer")[0][1], "Минаха.")

    def test_nothing_heard(self):
        self.ag.talk()
        self.shows("listen")
        self.ag.talk()
        self.shows("note")
        self.assertEqual(self.bar.view.title, "Не чух нищо")
        self.assertTrue(self.ag.autohide.isActive())

    def test_stop_word_and_foreign_voice(self):
        self.ag.talk()
        self.shows("listen")
        self.mic.on_rejected(.31)
        self.wait(lambda: self.parts("strip"))
        self.assertIn("чужд глас", self.parts("strip")[0][1])
        self.say("стоп")
        self.shows("note")
        self.assertFalse(self.bar.listening)

    def test_typing_instead_of_talking_keeps_the_words(self):
        self.ag.settings.voice_stream = False
        self.ag.talk()
        self.say("Провери дали")
        self.ag.toggle()
        self.shows("type")
        self.assertEqual(self.bar.field.text(), "Провери дали")
        self.assertFalse(self.bar.listening)

    # ---- questions, problems
    def test_question(self):
        self.ag.settings.confirm_risky = True
        out = []
        threading.Thread(target=lambda: out.append(self.ag._confirm("Да затворя таба?")), daemon=True).start()
        self.shows("ask")
        self.assertEqual(self.parts("fork")[0][1], "Да, затвори го")
        self.ag._on_act("yes")
        self.wait(lambda: out)
        self.assertEqual(out, [True])

    def test_its_their_turn(self):
        self.ag.submit("Качи новата версия в конзолата")
        ca = self.claude()
        ca.reply("Въведи кода от телефона си. [NEED_INPUT]")
        self.shows("turn")
        self.assertFalse(self.ag.autohide.isActive())
        self.ag._on_act("continue")
        self.assertIn("продължи", self.claude().asked[-1])

    def test_limit_waits_and_goes_on(self):
        self.ag.submit("Качи новата версия в конзолата")
        self.claude().reply("Лимитът на абонамента е изчерпан засега: You've hit your limit · resets 6pm")
        self.shows("problem")
        self.assertEqual(history.entries()[-1]["status"], "failed")
        self.ag._on_act("later")
        self.spin()
        self.assertIn("Ще продължа", self.bar.view.body[0][1])
        self.ag.settings.extra["later"]["at"] = time.time() - 1
        self.ag._every_3s()
        self.shows("work")
        self.assertNotIn("later", self.ag.settings.extra)
        self.assertIn("Качи новата версия", self.claude().asked[-1])

    def test_going_on_from_the_history(self):
        self.ag.resume({"ask": "Намери влак до Пловдив", "reply": "Има в 7:10 и 8:40.", "did": [], "t": 1.0, "level": "deep"})
        self.shows("type")
        self.assertIn("Намери влак", self.parts("strip")[0][1])
        self.ag.submit("Вземи билет за втория")
        self.assertIn("8:40", self.claude().asked[0])
        self.assertIn("Вземи билет", self.ag._agents["deep"].asked[0])
        self.claude().reply("Готово. [DONE]")
        self.shows("answer")
        self.assertEqual(history.entries()[-1]["ask"], "Вземи билет за втория")   # the context is not shown

    def test_hidden_bar_comes_back_with_the_answer(self):
        self.ag.submit("Намери влак до Пловдив утре")
        self.ag._show_passive()
        self.shows("work")
        self.ag._on_act("close")
        self.assertFalse(self.bar.isVisible())
        self.claude().reply("Има в 7:10. [DONE]")
        self.shows("answer")

    def test_a_window_is_not_covered_by_an_idle_bar(self):
        """The bar floats above everything: with nothing to say it goes when a window opens."""
        self.ag.show_bar()
        self.wait(lambda: self.ag.bar.isVisible())
        self.ag.open_help()
        self.assertFalse(self.ag.bar.isVisible())
        self.assertTrue(self.ag.windows["help"].isVisible())
        self.ag.show_bar()
        self.ag.submit("провери конзолата")
        self.wait(lambda: self.ag.working)
        self.ag.open_history()
        self.assertTrue(self.ag.bar.isVisible())            # it is working: stay in sight
        self.ag.stop()
        for w in self.ag.windows.values():
            w.close()

    def test_larger_text_makes_the_bar_wider(self):
        from airglide.ui.theme import T
        self.addCleanup(T.set, "dark", 1.0, True)
        self.ag.show_bar()
        self.wait(lambda: self.placed)
        was = self.ag.bar.width()
        self.ag.settings.set_ui("text_scale", 1.3)
        self.ag.changed("look")
        self.assertGreater(self.ag.bar.width(), was)
        self.wait(lambda: self.placed[-1]["width"] == self.ag.bar.width())       # and centred again

    def test_a_dictated_request_keeps_its_steps_when_the_microphone_goes_off(self):
        self.ag.talk()
        self.say("Провери писмото от счетоводителя и го запиши в таблицата.")
        ca = self.claude()
        self.ag.talk()                                                # the microphone is off, the work goes on
        self.shows("work")
        ca.on_trace("tool", "open_app: Отварям «Gmail»")
        self.shows("steps")
        self.assertIn("Провери писмото", self.bar.view.meta)
        self.assertTrue(self.bar.view.clock)
        ca.reply("Записах го. [DONE]")
        self.shows("answer")
        self.assertIn("Провери писмото", self.bar.view.title)
        self.assertEqual([len(e["steps"]) for e in history.entries()], [1])

    def test_a_problem_does_not_hide_the_other_answer(self):
        self.ag.submit("Качи новата версия в конзолата")
        ca = self.claude()
        self.ag.submit("15% от 200")
        ca.reply("Лимитът на абонамента е изчерпан засега: You've hit your limit · resets 6pm")
        self.shows("problem")
        self.assertIn("Качи новата версия", self.bar.view.meta)       # its buttons are about this one
        self.assertIn("15% от 200 = 30", str(self.bar.view.body))
        self.ag._on_act("later")
        self.assertEqual(self.ag.settings.extra["later"]["ask"], "Качи новата версия в конзолата")

    def test_a_question_nobody_answers_goes_away(self):
        self.ag.settings.confirm_risky = True
        out = []
        now = time.time
        threading.Thread(target=lambda: out.append(self.ag._confirm("Да затворя таба?")), daemon=True).start()
        self.shows("ask")
        with mock.patch.object(A.time, "time", lambda: now() + 600):
            self.wait(lambda: out)
        self.assertEqual(out, [False])
        self.wait(lambda: not self.ag.question)

    def test_their_part_is_done_while_it_listens(self):
        self.ag.talk()
        self.say("Качи новата версия в конзолата.")
        self.ag.talk()
        self.claude().reply("Въведи кода от телефона си. [NEED_INPUT]")
        self.wait(lambda: self.bar.listening and self.ag.follow)      # the follow-up microphone, not the first one
        self.ag._on_act("continue")
        self.assertFalse(self.bar.listening)
        self.shows("work")
        self.assertFalse(self.ag.pending)

    def test_a_changed_setting_reaches_the_requests_that_wait(self):
        self.ag.submit("Първо провери тестовете")
        first = self.claude()
        self.ag.submit("После изпрати на Мария")
        self.ag.settings.confirm_risky = True
        self.ag._when_idle("agents", self.ag._restart_agents)
        first.reply("Минаха. [DONE]")
        self.wait(lambda: self.ag._agents.get("deep") not in (None, first) and self.claude().asked)
        self.assertIn("Мария", self.claude().asked[0])                # a new process, with the new setting
        self.claude().reply("Изпратих го. [DONE]")
        self.shows("answer")

    def test_a_click_on_the_bar_gives_the_keyboard_back(self):
        self.ag.submit("Провери дали минаха тестовете")
        self.ag._show_passive()
        self.claude().reply("Всички минаха. [DONE]")
        self.shows("answer")
        self.spin()
        self.placed.clear()
        self.ag._on_act("copy")
        self.wait(lambda: self.placed)
        self.assertIs(self.placed[-1]["activate"], False)

    def test_a_long_answer_scrolls_from_the_field(self):
        self.ag.submit("Обясни подробно какво стана")
        self.claude().reply("\n\n".join(f"Точка {i} от дългия отговор." for i in range(80)) + " [DONE]")
        self.shows("answer")
        self.ag.toggle()
        self.shows("type")
        bar = self.bar.scroll.verticalScrollBar()
        self.wait(lambda: bar.maximum() > 0)
        for key in (Qt.Key_Down, Qt.Key_PageDown):
            was = bar.value()
            QTest.keyClick(self.bar.field, key)
            self.assertGreater(bar.value(), was)

    def test_reading_sentences_has_the_microphone_for_itself(self):
        self.ag.talk()
        self.say("Провери дали минаха тестовете.")
        self.ag.talk()
        ca = self.claude()
        self.ag.windows["voice"] = win = mock.Mock(isVisible=lambda: True)
        self.addCleanup(self.ag.windows.pop, "voice", None)
        ca.reply("Минаха. [DONE]")
        self.shows("answer")
        self.spin(.6)
        self.assertFalse(self.bar.listening)
        with mock.patch.object(self.ag.app, "quit") as over, mock.patch.object(win, "close", lambda: False):
            self.ag.quit()                                            # it asks about what they read first
            over.assert_not_called()
        self.assertTrue(win.open.called)
        self.ag.windows.pop("voice")

    def test_their_own_shortcuts_are_shown(self):
        self.addCleanup(setattr, A.plat, "TALK_KEY", A.plat.TALK_KEY)
        self.addCleanup(setattr, A.plat, "TOGGLE_KEY", A.plat.TOGGLE_KEY)
        with mock.patch.object(A.kwin, "shortcut_names", lambda *_: {"talk": "Meta+J", "toggle": ""}):
            self.ag.read_keys()
        self.assertEqual(self.ag.shortcuts_ok, {"talk": True, "toggle": False})
        self.wait(lambda: any("Meta+J" in a.text() for a, _ in self.ag.tray.actions))
        self.ag.show_bar()
        self.shows("type")
        self.assertIn("Meta+J", str(self.bar.view.left))

    def test_tray_words(self):
        tray = self.ag.tray
        self.assertEqual(tray.state, "free")
        self.ag.submit("Намери влак до Пловдив утре")
        self.claude().on_trace("tool", "open_app: Отварям «bdz.bg»")
        self.wait(lambda: tray.state == "working" and "стъпка 1" in tray.tip)
        self.assertTrue(tray.stop.isVisible())
        self.claude().reply("Лимитът на абонамента е изчерпан засега: resets 6pm")
        self.wait(lambda: tray.state == "problem")


if __name__ == "__main__":
    unittest.main()
