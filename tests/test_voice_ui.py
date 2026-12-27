"""The voice window, its editors and the first-run window: what they decide and what they save."""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from airglide import claude_code, config, keytest, voice
from airglide.ui import voice_parts, voice_win, welcome_win
from airglide.ui.voice_win import Ear, Take, compare, enough_at, result_text

app = QApplication.instance() or QApplication([])


def gone(w):
    """Really deleted, or every later change of the theme restyles it too."""
    w.hide()
    w.deleteLater()
    app.sendPostedEvents(None, QEvent.DeferredDelete)


class Listener:
    cloud = None
    closing = None
    mid_phrase = False


class Host:
    """The controller, as far as these windows use it."""

    def __init__(self, **settings):
        self.settings = config.Settings(**settings)
        self.listener = Listener()
        self.shortcuts_ok = {"talk": True}
        self.listening = False
        self.said = []

    def changed(self, what):
        self.said.append(what)

    def __getattr__(self, name):
        if name.startswith(("open_", "try_", "talk")):
            return lambda *a, **k: self.said.append((name, *a))
        raise AttributeError(name)


def wait(fn, seconds=5.0):
    end = time.time() + seconds
    while not fn() and time.time() < end:
        app.processEvents()
        time.sleep(.002)
    return fn()


class Case(unittest.TestCase):
    """Everything goes to a folder that is thrown away."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for where, name, value in ((voice, "VOICE_DIR", self.dir), (voice, "CORRECTIONS_FILE", self.dir / "corrections.json"),
                                   (voice, "PROFILE_FILE", self.dir / "profile.json"), (voice, "SAMPLES_DIR", self.dir / "samples"),
                                   (voice, "MODEL_FILE", self.dir / "model.onnx"), (config, "CONFIG_DIR", self.dir),
                                   (config, "SETTINGS_FILE", self.dir / "settings.json")):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        voice.save_corrections({"Недобе": "надолу", "Еър глайд": "Airglide"})


class LogicTest(unittest.TestCase):
    def test_numbers_in_digits_are_not_mistakes(self):
        for said, heard in (("Колко е четиристотин и двадесет делено на седем?", "Колко е 420 делено на 7?"),
                            ("Кодът е едно, осем, пет, пет, три, нула. Телефонът е нула осемстотин осемдесет и девет.",
                             "Кодът е 185530. Телефонът е 0 889."),
                            ("Сложи среща в календара за петък, двадесет и седми декември, в четиринадесет и тридесет.",
                             "Сложи среща в календара за петък, 27 декември, в 14:30.")):
            self.assertEqual(compare(said, heard), (1.0, []), heard)

    def test_wrong_words_are_marked_where_they_stand(self):
        said = "Airglide, скролни надолу, още малко."
        share, wrong = compare(said, "Skydive, скролни Недобе, още малко.")
        self.assertEqual([said[a:b] for a, b in wrong], ["Airglide", "надолу"])
        self.assertAlmostEqual(share, .6)
        self.assertEqual(compare("Отвори Zen.", "")[0], 0.0)

    def test_an_and_between_words_is_not_a_number(self):
        said = "Пусни две и отвори Zen."
        self.assertEqual([said[a:b] for a, b in compare(said, "Пусни 2 и затвори Zen.")[1]], ["отвори"])

    def test_where_four_are_enough(self):
        self.assertEqual(enough_at({}, 0, 26), 3)
        self.assertEqual(enough_at({0, 1}, 5, 26), 6)        # two skipped: it moves on
        self.assertEqual(enough_at({0, 2, 4, 9, 11}, 12, 26), 9)
        self.assertEqual(enough_at({24}, 25, 26), 1)         # at the end: back to the first ones
        self.assertEqual(enough_at({}, 0, 3), -1)

    def test_what_is_said_after_a_recording(self):
        def text(t, **k):
            tone, spans = result_text(t, **k)
            return tone, "".join(s if isinstance(s, str) else s[0] for s in spans)
        self.assertEqual(text(Take(b"", "x", "Отвори Скайдайв.", .94, learned={"Скайдайв": "Airglide"}), before=True),
                         ("ok", "Предното съвпада на 94%. Чух „Скайдайв“ и научих, че е Airglide."))
        self.assertEqual(text(Take(b"", "x", "Отвори Zen.", 1.0)), ("ok", "Чух го дума по дума."))
        self.assertEqual(text(Take(b"", "x", "Нещо друго.", .5)),
                         ("warn", "Чух: „Нещо друго“. Искаш ли да го прочетеш пак?"))
        self.assertEqual(text(Take(b"", "x"), cloud=False), ("info", "Записах го. Без Groq не мога да проверя текста."))
        self.assertEqual(text(Take(b"", "x", error="лимит"))[0], "warn")
        self.assertEqual(text(Take(b"", "x", "", 0.0))[0], "warn")

    def test_quiet_counts_down_as_the_recorder_does(self):
        ear = Ear()
        for i in range(5):
            ear.feed(.02, i * .1)
        self.assertFalse(ear.heard)
        self.assertEqual(ear.left(9), voice_win.QUIET)       # nobody has spoken: it waits
        ear.feed(.6, 1.0)
        ear.feed(.02, 1.5)
        self.assertAlmostEqual(ear.left(1.8), voice_win.QUIET - .8)
        self.assertEqual(ear.left(5), 0.0)

    def test_words_and_fixes(self):
        self.assertEqual(voice_parts.add_words(["T3 Code"], "Ритъм,  t3 code , Моят  проект"), ["T3 Code", "Ритъм", "Моят проект"])
        have = {"а": "б", "в": "г"}
        self.assertEqual(list(voice_parts.put_fix(have, "д", " е ").items()), [("а", "б"), ("в", "г"), ("д", "е")])
        self.assertEqual(list(voice_parts.put_fix(have, "ж", "б", instead="а").items()), [("ж", "б"), ("в", "г")])
        self.assertEqual(voice_parts.put_fix(have, "А", "я"), {"в": "г", "А": "я"})     # the same word in capitals
        self.assertEqual(voice_parts.put_fix(have, " ", "я"), have)

    def test_which_claude(self):
        for backend, plan, key, want in (("", True, True, "subscription"), ("", False, True, "api"), ("", False, False, ""),
                                         ("api", True, False, ""), ("api", True, True, "api"), ("subscription", False, True, "")):
            self.assertEqual(welcome_win.which_claude(backend, plan, key), want)

    def test_answers_about_a_key(self):
        R = keytest.Result
        self.assertEqual(welcome_win.key_answer(R(False, "key", "Ключът не става", .1))[::2], ("bad", False))
        self.assertEqual(welcome_win.key_answer(R(False, "network", "Няма връзка", .1))[::2], ("warn", True))
        self.assertEqual(welcome_win.key_answer(R(False, "limit", "Лимитът свърши за момента", .1))[0], "ok")
        self.assertTrue(welcome_win.looks_whole(" gsk_" + "a1" * 26 + "\n"))
        self.assertFalse(welcome_win.looks_whole("gsk_abc"))


class EditorsTest(Case):
    def test_words_save_at_once_and_the_other_editor_follows(self):
        host = Host(my_words="T3 Code")
        a, b = voice_parts.WordsEditor(host), voice_parts.WordsEditor(host)
        a.show()
        a.start_adding()
        a.field.setText("Airglide, Zen")                     # QTest cannot type Cyrillic
        QTest.keyClick(a.field, Qt.Key_Return)
        self.assertEqual(json.loads(config.SETTINGS_FILE.read_text())["my_words"], "T3 Code, Airglide, Zen")
        self.assertEqual(list(b.chips), ["T3 Code", "Airglide", "Zen"])
        self.assertEqual(a.field.text(), "")                 # ready for the next one
        QTest.keyClick(a.field, Qt.Key_Escape)
        self.assertIsNone(a.field)
        a.chips["T3 Code"].x.click()
        self.assertEqual(host.settings.my_words, "Airglide, Zen")
        self.assertEqual(host.said, ["speech", "speech"])

    def test_a_word_being_typed_is_not_lost_when_the_window_closes(self):
        host = Host(my_words="")
        e = voice_parts.WordsEditor(host)
        e.show()
        e.start_adding()
        e.field.setText("Ритъм")
        e.hide()
        self.assertEqual(host.settings.my_words, "Ритъм")

    def test_fixes_add_change_remove_and_undo(self):
        host = Host()
        e = voice_parts.FixesEditor(host, short=1)
        e.show()
        self.assertEqual(list(e.rows), ["Еър глайд"])        # the newest one
        e.edit()
        e.form.a.setText("Скайп глайд")
        QTest.keyClick(e.form.a, Qt.Key_Return)              # on to the second field
        self.assertTrue(e.form.b.hasFocus() or e.focusWidget() is e.form.b)
        e.form.b.setText("Airglide")
        QTest.keyClick(e.form.b, Qt.Key_Return)
        self.assertEqual(voice.load_corrections()["Скайп глайд"], "Airglide")
        e._cancel()
        e.toggle()
        self.assertEqual(len(e.rows), 3)
        e.edit("Недобе")
        e.form.b.setText("нагоре")
        e.form.ok.click()
        self.assertEqual(list(voice.load_corrections().items())[0], ("Недобе", "нагоре"))       # in its old place
        e.rows["Еър глайд"].x.click()
        self.assertNotIn("Еър глайд", voice.load_corrections())
        e.put_back()
        self.assertEqual(list(voice.load_corrections()), ["Недобе", "Еър глайд", "Скайп глайд"])
        self.assertEqual(set(host.said), {"speech"})

    def test_tab_goes_as_the_eye_does(self):
        host = Host(my_words="Zen")
        w, f = voice_parts.WordsEditor(host), voice_parts.FixesEditor(host)
        w.show()
        w.add("Ритъм")                                       # made later than the button after it
        self.assertEqual(self.chain(w), ["Махни „Zen“", "Махни „Ритъм“", "Добави дума"])
        f.show()
        f.learn({"Скайдайв": "Airglide"})
        self.assertEqual(self.chain(f)[:3], ["Скайдайв, пиша Airglide", "Махни „Скайдайв“", "Еър глайд, пиша Airglide"])
        self.assertEqual(self.chain(f)[-1], "Добави поправка")

    @staticmethod
    def chain(w):
        out, at = [], w.nextInFocusChain()
        while at is not w:
            if at.focusPolicy() & Qt.TabFocus and at.isVisible():
                out.append(at.accessibleName())
            at = at.nextInFocusChain()
        return out

    def test_search_and_learning(self):
        host = Host()
        e = voice_parts.FixesEditor(host)
        e.show()
        e.learn({"Скайдайв": "Airglide", "Недобе": "надолу"})
        self.assertEqual(list(e.rows)[0], "Скайдайв")
        self.assertEqual(len(host.said), 1)
        e.learn({"Недобе": "надолу"})                        # known already: nothing is written
        self.assertEqual(len(host.said), 1)
        e.search.setText("airg")
        self.assertEqual([w for w, r in e.rows.items() if r.isVisible()], ["Скайдайв", "Еър глайд"])


class VoiceWindowTest(Case):
    def setUp(self):
        super().setUp()
        self.host = Host(my_words="T3 Code")
        self.host.listener.cloud = self.cloud = lambda pcm, prompt="": self.heard or self.w.items[self.w.idx]
        self.heard, self.hold, self.pcm = "", False, b"\1\0" * 8000
        p = mock.patch.object(voice_win, "record_phrase", self.record)
        p.start()
        self.addCleanup(p.stop)
        self.w = voice_win.VoiceWindow(self.host)
        self.w.show()
        app.processEvents()
        self.addCleanup(gone, self.w)

    def record(self, on_level=None, quiet=1.3, max_seconds=20.0, stop=None):
        on_level(.5)
        while self.hold and not stop.is_set():
            time.sleep(.002)
        return self.pcm

    def read(self):
        self.w.rec.click()
        self.assertTrue(wait(lambda: self.w.state == "idle"))

    def test_reading_goes_on_by_itself_and_learns(self):
        self.read()
        self.assertEqual((self.w.idx, len(self.w.takes)), (1, 1))
        self.heard = "Пусни нова задача в T3 Code за проекта Скайдайв."
        self.read()
        self.assertEqual(voice.load_corrections()["Скайдайв"], "Airglide")
        self.assertIn("научих, че е Airglide", self.w.note.para.text())
        self.heard = "Нещо съвсем различно от това."
        self.read()
        self.assertEqual(self.w.idx, 2)                      # heard badly: it stays, to be read again
        self.assertEqual(self.w.rec.text(), "Запиши пак")

    def test_keys(self):
        QTest.keyClick(self.w.rec, Qt.Key_Right)
        self.assertEqual(self.w.idx, 1)
        QTest.keyClick(self.w.rec, Qt.Key_Left)
        self.assertEqual(self.w.idx, 0)
        self.hold = True
        QTest.keyClick(self.w, Qt.Key_Space)
        self.assertTrue(self.w.recording)
        QTest.keyClick(self.w.rec, Qt.Key_Right)             # not in the middle of a sentence
        self.assertEqual(self.w.idx, 0)
        QTest.keyClick(self.w, Qt.Key_Escape)                # drops the recording, not the window
        self.assertFalse(self.w.recording)
        self.assertTrue(self.w.stop_rec.is_set() and self.w.isVisible())
        time.sleep(.03)
        app.processEvents()
        self.assertEqual(self.w.takes, {})
        QTest.keyClick(self.w.rec, Qt.Key_Space)
        QTest.keyClick(self.w.rec, Qt.Key_Space)             # the second one ends it, and it counts
        self.assertTrue(wait(lambda: self.w.takes))

    def test_not_during_a_dictation(self):
        self.host.listening = True
        self.w.rec.click()
        self.assertEqual(self.w.state, "idle")
        self.assertIn("през лентата", self.w.note.para.text())
        self.host.listening, self.hold = False, True
        self.w.rec.click()
        self.host.listening = True                           # the talk key wins over a recording here
        self.assertTrue(wait(lambda: self.w.state == "idle"))
        self.assertEqual(self.w.takes, {})

    def test_nothing_heard(self):
        self.pcm, self.hold = b"", True
        self.w.rec.click()
        self.w.rec.click()
        self.assertTrue(wait(lambda: self.w.state == "idle"))
        self.assertIn("Не чух нищо", self.w.note.para.text())

    def test_without_a_service_it_still_records(self):
        self.host.listener.cloud = None
        self.read()
        self.assertEqual((self.w.takes[0].share, self.w.idx), (-1.0, 1))
        self.assertIn("Без Groq", self.w.note.para.text())

    def test_a_failing_service_does_not_use_the_local_model(self):
        def broken(pcm, prompt=""):
            raise RuntimeError("Groq лимитът е изчерпан")
        self.assertEqual(voice_win.raw_text(b"\1\0" * 100, broken, "bg", []), ("", "Groq лимитът е изчерпан"))

    def fill(self, n=4):
        for _ in range(n):
            self.read()

    def test_saving_writes_what_recognition_reads(self):
        self.assertFalse(self.w.save.isEnabled())
        self.fill()
        self.assertTrue(self.w.save.isEnabled())
        with mock.patch.object(voice, "available", lambda: True), \
                mock.patch.object(voice, "download_model", lambda: voice.MODEL_FILE.write_bytes(b"x")), \
                mock.patch.object(voice, "Embedder", lambda: lambda pcm: voice.np.ones(4) / 2):
            self.w.save.click()
            self.assertTrue(wait(lambda: self.w.state == "idle"))
        self.assertEqual(self.w.error, "")
        self.assertEqual(sorted(json.loads(voice.PROFILE_FILE.read_text())), ["embedding", "own_scores", "threshold"])
        self.assertEqual(sorted(p.name for p in voice.SAMPLES_DIR.iterdir()),
                         [f"{i:02d}.{e}" for i in range(4) for e in ("json", "wav")])
        self.assertEqual(json.loads((voice.SAMPLES_DIR / "00.json").read_text()),
                         {"expected": voice.SENTENCES[0], "heard": voice.SENTENCES[0]})
        self.assertEqual(self.host.said[-1], "speech")
        self.assertTrue(self.w.done)
        self.w.close()                                       # nothing left to lose: no question
        self.assertFalse(self.w.isVisible())

    def test_a_failed_save_keeps_the_recordings(self):
        self.fill()
        with mock.patch.object(voice, "available", lambda: False), mock.patch.object(voice_win.traceback, "print_exc"):
            self.w.save.click()
            self.assertTrue(wait(lambda: self.w.state == "idle"))
        self.assertEqual(self.w.save.text(), "Опитай пак")
        self.assertIn("install.sh", self.w.status.text())
        self.assertEqual(len(self.w.takes), 4)

    def test_closing_with_recordings_asks_once(self):
        self.fill()
        self.w.close()
        self.assertTrue(self.w.isVisible() and self.w.ask.isVisible())
        QTest.keyClick(self.w.ask.yes, Qt.Key_Escape)        # stay
        self.assertFalse(self.w.ask.isVisible())
        self.assertEqual(len(self.w.takes), 4)
        self.w.close()
        with mock.patch.object(voice_win, "save_voice", lambda takes, stage: voice.save_profile({"own_scores": [1] * len(takes)})):
            self.w.ask.yes.click()
            self.assertTrue(wait(lambda: not self.w.isVisible()))
        self.assertTrue(voice.has_profile())

    def test_closing_twice_goes_without_them(self):
        self.fill()
        self.w.close()
        self.w.close()                                       # a double click is not an answer
        self.assertTrue(self.w.isVisible())
        self.assertEqual(len(self.w.takes), 4)
        self.w.ask.at -= 1
        self.w.close()
        self.assertFalse(self.w.isVisible())
        self.assertEqual(self.w.takes, {})

    def test_the_question_knows_what_is_already_saved(self):
        self.w.ask.ask(1, 25)
        self.assertIn("остава отпечатъкът", self.w.ask.text.text())
        self.w.ask.ask(4, 0)
        self.assertIn("няма да те различавам", self.w.ask.text.text())
        self.w.ask.hide()

    def test_a_cough_does_not_replace_a_good_recording(self):
        self.read()
        good = self.w.takes[0]
        self.w.go(0)
        self.w.host.listener.cloud = lambda pcm, prompt="": ""
        self.read()
        self.assertIs(self.w.takes[0], good)
        self.assertEqual(self.w.idx, 0)
        self.assertIn("Не разбрах думите", self.w.note.para.text())

    def test_words_changed_in_the_settings_reach_the_last_sentence(self):
        other = voice_parts.WordsEditor(self.host)
        other.add("Ритъм")
        self.assertIn("Ритъм", self.w.items[-1])

    def test_typing_a_word_while_it_saves_keeps_the_focus(self):
        self.fill()
        go = threading.Event()
        self.addCleanup(go.set)
        with mock.patch.object(voice_win, "save_voice", lambda takes, stage: go.wait(5)):
            self.w.save.click()
            self.w.words.start_adding()
            self.assertIsNotNone(self.w.words.field)
            self.w._show()
            self.assertIsNotNone(self.w.words.field)
            go.set()
            self.assertTrue(wait(lambda: self.w.state == "idle"))
            self.assertIsNotNone(self.w.words.field)

    def test_a_save_that_fails_after_closing_comes_back(self):
        self.fill()
        go = threading.Event()

        def save(takes, stage):
            go.wait(5)
            raise OSError("няма мрежа")
        with mock.patch.object(voice_win, "save_voice", save), mock.patch.object(voice_win.traceback, "print_exc"):
            self.w.save.click()
            self.w.close()
            self.assertFalse(self.w.isVisible())
            go.set()
            self.assertTrue(wait(self.w.isVisible))
        self.assertEqual(self.w.save.text(), "Опитай пак")

    def test_few_recordings_wait_for_next_time(self):
        self.fill(2)
        self.w.close()
        self.assertFalse(self.w.isVisible())
        self.w.show()
        self.assertEqual(len(self.w.takes), 2)

    def test_closing_stops_the_microphone(self):
        self.hold = True
        self.w.rec.click()
        self.w.close()
        self.assertTrue(self.w.stop_rec.is_set())

    def test_only_my_voice_applies_at_once(self):
        self.w.only.click()
        self.assertFalse(json.loads(config.SETTINGS_FILE.read_text())["only_my_voice"])
        self.assertEqual(self.host.said, ["speech"])

    def test_the_last_sentence_is_made_of_their_words(self):
        self.assertEqual(self.w.items[-1], "Моите думи са: T3 Code.")
        self.w.words.add("Ритъм")
        self.assertEqual(self.w.items[-1], "Моите думи са: T3 Code, Ритъм.")


class WelcomeTest(Case):
    def setUp(self):
        super().setUp()
        self.have = {"in": False, "claude": "/usr/bin/claude", "groq": None, "api": None}
        self.stored = []
        for where, name, value in (
                (claude_code, "logged_in", lambda: self.have["in"]), (claude_code, "claude_path", lambda: self.have["claude"]),
                (config, "get_groq_key", lambda: self.have["groq"]), (config, "get_api_key", lambda: self.have["api"]),
                (config, "set_groq_key", lambda k: self.stored.append(("groq", k))),
                (config, "set_api_key", lambda k: self.stored.append(("api", k))),
                (keytest, "groq", lambda k: self.answer), (keytest, "anthropic", lambda k: self.answer),
                (welcome_win, "MAC", False), (welcome_win, "LOOK_MS", 20)):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.answer = keytest.Result(True, "ok", "Работи, 0,4 s", .4)
        self.host = Host()
        self.w = welcome_win.WelcomeWindow(self.host)
        self.w.show()
        self.assertTrue(wait(lambda: self.w.found))
        self.addCleanup(gone, self.w)

    def test_step_after_step(self):
        self.assertEqual(self.w.now, "claude")
        with mock.patch.object(welcome_win, "open_terminal", return_value=True) as term:
            self.w.login.click()
            term.assert_called_once_with("/usr/bin/claude")
        self.have["in"] = True                               # they signed in: it notices by itself
        self.assertTrue(wait(lambda: self.w.now == "groq"))
        self.assertEqual(self.host.said, ["agents"])
        self.w.groq_field.setText("gsk_" + "a1" * 26)        # pasted whole: tested and kept at once
        self.assertTrue(wait(lambda: self.w.now == "say"))
        self.assertEqual(self.stored, [("groq", "gsk_" + "a1" * 26)])
        self.assertEqual((self.host.said[-1], self.w.groq_field.text()), ("speech", ""))
        self.w.first_command_done()
        self.assertEqual(self.w.now, "")
        self.assertEqual(self.w.start.kind, "primary")
        self.assertFalse(self.host.settings.ui("welcomed"))
        self.w.start.click()
        self.assertTrue(json.loads(config.SETTINGS_FILE.read_text())["extra"]["welcomed"])

    def test_groq_can_wait(self):
        self.have["in"] = True
        self.assertTrue(wait(lambda: self.w.now == "groq"))
        self.w.groq_no.click()
        self.assertEqual((self.w.now, self.w.steps["groq"].state), ("say", "skip"))
        self.w.steps["groq"].head.click()                    # and be added after all
        self.assertEqual(self.w.now, "groq")

    def test_a_bad_key_is_not_kept(self):
        self.answer = keytest.Result(False, "key", "Ключът не става", .1)
        self.w._open_step(self.w.steps["groq"])
        self.w.groq_field.setText("gsk_no")
        self.w.groq_ok.click()
        self.assertTrue(wait(lambda: not self.w.testing))
        self.assertEqual((self.stored, self.w.groq_ok.text()), ([], "Провери и запази"))
        self.answer = keytest.Result(False, "network", "Няма връзка", .1)
        self.w.groq_ok.click()
        self.assertTrue(wait(lambda: not self.w.testing))
        self.assertEqual(self.w.groq_ok.text(), "Запази без проверка")
        self.w.groq_ok.click()
        self.assertTrue(wait(lambda: self.stored))

    def test_an_api_key_instead(self):
        self.w.api.click()
        self.w.api_field.setText("sk-ant-1")
        QTest.keyClick(self.w.api_field, Qt.Key_Return)
        self.assertTrue(wait(lambda: self.w.now == "groq"))
        self.assertEqual((self.host.settings.backend, self.stored, self.host.said), ("api", [("api", "sk-ant-1")], ["agents"]))

    def test_no_claude_code_yet(self):
        self.have["claude"] = None
        self.assertTrue(wait(lambda: self.w.command.isVisible() and not self.w.login.isVisible()))
        self.have["claude"] = "/usr/bin/claude"
        self.assertTrue(wait(lambda: self.w.login.isVisible()))

    def test_it_looks_only_while_open(self):
        self.w.close()
        self.assertFalse(self.w.look_timer.isActive() or self.w.ear_timer.isActive())

    def test_the_keys_go_down_while_they_talk(self):
        self.w._open_step(self.w.steps["say"])
        self.host.listening = True
        self.assertTrue(wait(lambda: self.w.caps.down))
        self.host.listening = False
        self.assertTrue(wait(lambda: not self.w.caps.down))

    def test_a_terminal_that_is_there(self):
        with mock.patch.object(welcome_win.shutil, "which", lambda n: "/usr/bin/kitty" if n == "kitty" else None), \
                mock.patch.object(welcome_win.subprocess, "Popen") as run:
            self.assertTrue(welcome_win.open_terminal("/x/claude"))
            self.assertEqual(run.call_args.args[0], ["/usr/bin/kitty", "/x/claude"])
        with mock.patch.object(welcome_win.shutil, "which", lambda n: None):
            self.assertFalse(welcome_win.open_terminal("/x/claude"))


if __name__ == "__main__":
    unittest.main()
