"""The settings window: each control saves what it says, tells the controller, and keeps what an
older version (or the person, by hand) wrote in the file."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from airglide import checks, claude_code, config, keytest, voice
from airglide.ui import settings_win as sw
from airglide.ui.theme import T
from airglide.ui.widgets import Field, Segmented, Select, Switch

app = QApplication.instance() or QApplication([])


def gone(w):
    """Really deleted, or every later change of the theme restyles it too."""
    w.hide()
    w.deleteLater()
    app.sendPostedEvents(None, QEvent.DeferredDelete)


class Listener:
    cloud = cloud_error = None
    _model = closing = None
    model_size, language = "small", "bg"

    def engine_now(self):
        return "groq/whisper-large-v3"


class Host:
    """The controller, as far as this window uses it."""

    def __init__(self, **settings):
        self.settings = config.Settings(**settings)
        self.listener = Listener()
        self.shortcuts_ok = {"toggle": True, "talk": True}
        self.said = []

    def busy(self):
        return False

    def changed(self, what="live"):
        self.said.append(what)

    def __getattr__(self, name):
        if name.startswith(("open_", "try_", "talk", "reset_")):
            return lambda *a, **k: self.said.append((name, *a))
        raise AttributeError(name)


def wait(fn, seconds=8.0):
    end = time.time() + seconds
    while not fn() and time.time() < end:
        app.processEvents()
        time.sleep(.002)
    return fn()


class Case(unittest.TestCase):
    """Settings, keys and voice in a folder that is thrown away; no network, no keyring."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.keys = {"groq": "", "cf": "", "api": ""}

        def keep(name):
            return lambda k: (self.keys.__setitem__(name, k), "keyring")[1]
        for where, name, value in (
                (config, "CONFIG_DIR", self.dir), (config, "SETTINGS_FILE", self.dir / "settings.json"),
                (voice, "PROFILE_FILE", self.dir / "profile.json"), (voice, "CORRECTIONS_FILE", self.dir / "c.json"),
                (config, "get_groq_key", lambda: self.keys["groq"]), (config, "set_groq_key", keep("groq")),
                (config, "get_cloudflare_token", lambda: self.keys["cf"]), (config, "set_cloudflare_token", keep("cf")),
                (config, "get_api_key", lambda: self.keys["api"]), (config, "set_api_key", keep("api")),
                (claude_code, "logged_in", lambda: True),
                (checks, "have_model", lambda s: True)):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        for k in ("GROQ_API_KEY", "CLOUDFLARE_AI_TOKEN", "ANTHROPIC_API_KEY"):
            os.environ.pop(k, None)

    def open(self, page, **settings):
        self.host = Host(**settings)
        self.win = sw.SettingsWindow(self.host)
        self.addCleanup(gone, self.win)
        self.win.show_page(page)
        self.win.show()
        app.processEvents()
        return self.win.pages[page]

    def control(self, page, kind, name):
        found = [w for w in page.findChildren(kind) if w.accessibleName() == name]
        self.assertEqual(len(found), 1, name)
        return found[0]

    def saved(self):
        return json.loads((self.dir / "settings.json").read_text())


class Controls(Case):
    # page, kind, its name, the setting, the choice to make, what the controller hears
    CHOICES = [
        ("listen", Segmented, "Спирай, след като замълча", "silence_stop", 4.0, "live"),
        ("listen", Switch, "Слушай пак след отговор", "follow_up", False, "live"),
        ("listen", Switch, "Започвай, докато още говоря", "voice_stream", True, "live"),
        ("listen", Select, "Език", "voice_language", "en", "speech"),
        ("listen", Select, "Изчакай, преди да пратя съобщение", "send_pause", 6.0, "live"),
        ("speech", Select, "Модел в Groq", "groq_model", "whisper-large-v3-turbo", "speech"),
        ("speech", Select, "Модел на този компютър", "whisper_model", "base", "speech"),
        ("think", Segmented, "Колко да мисля", "think_mode", "deep", None),
        ("think", Segmented, "Усилие за кратки команди", "effort", "medium", "agents"),
        ("think", Segmented, "Усилие за задачи", "deep_effort", "max", "agents"),
        ("reply", Segmented, "Скривай отговора", "reply_hide", 60.0, "live"),
        ("reply", Switch, "Отговаряй и на глас", "speak_replies", True, "live"),
        ("consent", Switch, "Питай, преди да изпратя, изтрия, купя или затворя", "confirm_risky", True, None),
    ]

    def test_each_saves_and_tells(self):
        for page, kind, name, setting, value, heard in self.CHOICES:
            with self.subTest(name):
                c = self.control(self.open(page), kind, name)
                if kind is Switch:
                    c.click()
                elif kind is Segmented:
                    c._pick([o[1] for o in c.options].index(value))
                else:
                    c._pick(value)
                self.assertEqual(getattr(self.host.settings, setting), value)
                self.assertEqual(self.saved()[setting], value)
                self.assertTrue(self.host.said)
                if heard:
                    self.assertIn(heard, self.host.said)

    def test_how_it_looks_is_kept_apart(self):
        """In `extra`, so an older version leaves it alone."""
        page = self.open("look")
        self.control(page, Segmented, "Размер на текста")._pick(2)
        self.control(page, Switch, "Подсказки, докато пишеш").click()
        self.assertEqual(self.saved()["extra"], {"text_scale": 1.3, "suggestions": False})
        self.assertIn("look", self.host.said)

    def test_every_setting_has_a_place(self):
        text = Path(sw.__file__).read_text() + Path(sw.__file__).with_name("voice_parts.py").read_text()
        for name in config.Settings.__dataclass_fields__:
            if name not in ("max_steps", "extra"):       # never had a control
                self.assertTrue(f'"{name}"' in text or f".{name}" in text, name)


class OldValues(Case):
    def test_values_set_by_hand_stay(self):
        page = self.open("listen", silence_stop=3.3, send_pause=5.0)
        c = self.control(page, Segmented, "Спирай, след като замълча")
        self.assertEqual(c.value(), 3.3)
        self.assertEqual(self.control(page, Select, "Изчакай, преди да пратя съобщение").value(), 5.0)
        page = self.open("reply", reply_hide=45.0)
        self.assertEqual(self.control(page, Segmented, "Скривай отговора").value(), 45.0)
        self.assertEqual(self.host.said, [])                      # only looking changes nothing
        self.assertFalse((self.dir / "settings.json").exists())

    def test_every_page_opens_with_odd_values(self):
        for page in sw.KINDS:
            if page == "check":
                continue
            with self.subTest(page):
                self.open(page, silence_stop=0, reply_hide=7, effort="xhigh", groq_model="new", whisper_model="large",
                          code_model="claude-next", voice_language="de", backend="api", cloudflare_account="x")
                self.assertEqual(self.host.said, [])


class Keys(Case):
    def put(self, row, key, result):
        with mock.patch.object(row, "test", lambda *a: result):
            row.field.setText(key)
            row.save.click()
            self.assertTrue(wait(lambda: row.mode != "test"))

    def test_a_good_key_is_saved_and_used(self):
        row = self.open("speech").groq_key
        self.assertTrue(wait(lambda: row.mode == "edit"))
        self.put(row, "gsk_good4Qz", keytest.Result(True, "ok", "Работи", .3))
        self.assertEqual(self.keys["groq"], "gsk_good4Qz")
        self.assertIn("speech", self.host.said)
        self.assertEqual(row.field.text(), "")                    # the key is nowhere in the window
        self.assertEqual(row.mode, "have")

    def test_a_wallet_that_opens_later(self):
        shut = {config.GROQ_USER, config.CLOUDFLARE_USER, config.KEYRING_USER}
        for name, row, said in (("speech", "groq_key", lambda p: p.groq.accessibleName() + p.cf.accessibleName()),
                                ("think", "key", lambda p: p.api.state.text())):
            with self.subTest(name), mock.patch.object(config, "unread", set(shut)):
                self.keys.update(groq="", api="")
                page = self.open(name)
                row = getattr(page, row)
                self.assertTrue(wait(lambda: row.mode == "edit"))
                page.tick()
                self.assertIn("не се отваря", said(page))
                self.keys.update(groq="gsk_saved", api="sk-ant-saved")
                config.unread.clear()
                page.tick()
                self.assertTrue(wait(lambda: row.mode == "have"))
                self.assertNotIn("не се отваря", said(page))

    def test_removing_with_a_closed_wallet_is_not_done(self):
        with mock.patch.object(config, "forget_secret", lambda user, path: False):
            self.assertFalse(sw.GROQ.forget())         # though it cannot be read either

    def test_a_refused_key_is_not_saved(self):
        row = self.open("speech").groq_key
        wait(lambda: row.mode == "edit")
        self.put(row, "gsk_bad", keytest.Result(False, "key", "Ключът не става", .3))
        self.assertEqual(self.keys["groq"], "")
        self.assertEqual((row.mode, row.field.text()), ("edit", "gsk_bad"))       # to look at and mend
        self.assertFalse(row.force.isVisible())

    def test_without_network_it_can_be_saved_unchecked(self):
        row = self.open("speech").groq_key
        wait(lambda: row.mode == "edit")
        self.put(row, "gsk_x", keytest.Result(False, "network", "Няма връзка", .3))
        self.assertTrue(row.force.isVisible())
        row.force.click()
        self.assertTrue(wait(lambda: row.mode == "have"))
        self.assertEqual(self.keys["groq"], "gsk_x")

    def test_removing_asks_first(self):
        self.keys["groq"] = "gsk_old"
        row = self.open("speech").groq_key
        self.assertTrue(wait(lambda: row.mode == "have"))
        gone = mock.Mock(side_effect=lambda: (self.keys.__setitem__("groq", ""), True)[1])
        with mock.patch.object(sw.Secret, "forget", lambda s: gone()):
            row.drop.click()
            gone.assert_not_called()
            row.back.click()
            self.assertEqual(row.mode, "have")
            row.drop.click()
            row.yes.click()
            self.assertTrue(wait(lambda: row.mode == "edit"))
        gone.assert_called_once()

    def test_the_account_is_cut_out_of_an_address(self):
        page = self.open("speech")
        page.account.setText("https://dash.cloudflare.com/" + "ab" * 16 + "/ai")
        page.account.editingFinished.emit()
        self.assertEqual(self.host.settings.cloudflare_account, "ab" * 16)


class Messages(Case):
    """What a button said stays to be read, though the page looks again every second."""

    def test_no_terminal_for_the_login(self):
        with mock.patch.object(claude_code, "logged_in", lambda: False), \
                mock.patch.object(claude_code, "claude_path", lambda: "/usr/bin/claude"), \
                mock.patch.object(checks, "go", lambda *a: False):
            page = self.open("think", backend="subscription")
            wait(lambda: not page.logged)
            page._login()
            page.tick()
            self.assertIn("Копирах командата", page.login.para.text())
            self.assertEqual(app.clipboard().text(), "claude auth login")

    def test_no_system_settings(self):
        page = self.open("keys")
        with mock.patch.object(sw, "open_shortcuts", lambda: False):
            page._change()
        page.tick()
        self.assertTrue(page.taken_box.isVisible())
        self.assertIn("Не намерих Системни настройки", page.taken.para.text())

    def test_their_own_keys(self):
        page = self.open("keys")
        with mock.patch.object(sw.plat, "TALK_KEY", "Meta+J"):
            page.tick()
            self.assertEqual(page.combos["talk"].caps.keys, ["Meta", "J"])

    def test_the_models_follow_the_way_it_thinks(self):
        yes = []
        with mock.patch.object(claude_code, "logged_in", lambda: bool(yes)):
            page = self.open("think")
            self.assertEqual(page.model.now, "claude-opus-5-5")
            yes.append(1)                                    # they signed in from another window
            page.tick()
            self.assertEqual(page.model.now, "")

    def test_an_unfinished_sentence_never_waits_less(self):
        self.assertEqual([sw.longest(s) for s in (1, 2.5, 3.5, 6, 10)], [5.0, 5.0, 7.0, 8.0, 10.0])

    def test_a_shown_key_is_hidden_for_the_next_one(self):
        f = Field("ключ", secret=True)
        f.setText("gsk_abc")
        f._show()
        f.empty()
        self.assertEqual((f.text(), f.echoMode()), ("", Field.Password))


class Look(Case):
    def test_text_size_and_theme_change_while_open(self):
        self.addCleanup(T.set, "dark", 1.0, False)
        self.open("look")
        for page in ("think", "keys", "voice"):
            self.win.show_page(page)
        for mode, scale in (("light", 1.3), ("dark", 1.0)):
            T.set(mode, scale, False)
            app.processEvents()
        self.assertTrue(self.win.isVisible())


if __name__ == "__main__":
    unittest.main()
