import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import airglide
from airglide import checks as k, claude_code, commands, config, desktop, kwin, plat, speech, voice
from airglide.checks import Check, Result
from airglide.ui.help_win import CLAUDE, INSTANT, found, pick


def host(cloud=object(), model=object(), keys=(True, True), **settings):
    listener = types.SimpleNamespace(cloud=cloud, cloud_error="", _model=model, model_size="small",
                                     _model_lock=threading.Lock())
    return types.SimpleNamespace(settings=config.Settings(**settings), listener=listener, desktop_w=1920, desktop_h=1080,
                                 shortcuts_ok={"talk": keys[0], "toggle": keys[1]})


class Case(unittest.TestCase):
    """Nothing here asks the network, the keyring, KWin or the person's files."""
    groq = token = api = None

    def setUp(self):
        k._idle.clear()
        for target, name, value in (
                (config, "get_groq_key", lambda: self.groq), (config, "get_cloudflare_token", lambda: self.token),
                (config, "get_api_key", lambda: self.api), (k, "online", lambda: True),
                (k, "ask_groq", lambda key: .31), (k, "ask_cloudflare", lambda a, t: .8),
                (k, "ask_anthropic", lambda key: .2), (claude_code, "claude_path", lambda: "/bin/claude"),
                (claude_code, "logged_in", lambda: True), (plat, "MAC", False), (k, "have_model", lambda size: False),
                (desktop, "helper_capture", lambda: None)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def patch(self, target, name, value):
        p = mock.patch.object(target, name, value)
        p.start()
        self.addCleanup(p.stop)

    def good(self, r, fact=""):
        self.assertEqual(r.state, "ok", r)
        self.assertIn(fact, r.fact)

    def problem(self, r, state, action):
        self.assertEqual((r.state, r.action), (state, action), r)
        self.assertTrue(r.title and r.why and r.button, r)


class Claude(Case):
    def test_subscription(self):
        self.good(k.check_claude(host(backend="subscription")), "абонамент")
        self.good(k.check_claude(host(backend="subscription", code_model="opus")), "opus")
        self.patch(claude_code, "logged_in", lambda: False)
        self.problem(k.check_claude(host(backend="subscription")), "bad", "login")
        self.patch(claude_code, "claude_path", lambda: None)
        self.problem(k.check_claude(host(backend="subscription")), "bad", "install")

    def test_nothing_chosen_yet(self):
        self.patch(claude_code, "logged_in", lambda: False)
        self.problem(k.check_claude(host()), "bad", "login")
        self.patch(claude_code, "claude_path", lambda: None)
        self.problem(k.check_claude(host()), "bad", "settings:think")

    def test_api_key(self):
        self.problem(k.check_claude(host(backend="api")), "bad", "settings:think")
        self.api = "sk-ant-x"
        self.good(k.check_claude(host(backend="api")), "Opus 5.5")

        def wrong(key):
            raise k.BadKey
        self.patch(k, "ask_anthropic", wrong)
        self.assertIn("не става", k.check_claude(host(backend="api")).title)

    def test_no_internet_is_said_once(self):
        self.groq, self.token = "gsk_x", "t"
        self.patch(k, "online", lambda: False)
        h = host(backend="subscription", cloudflare_account="a", speech_service="groq")
        self.problem(k.check_claude(h), "bad", "retry")
        self.good(k.check_speech(h))
        self.assertIsNone(k.check_reserve(h))


class Hearing(Case):
    def test_groq(self):
        self.problem(k.check_speech(host()), "warn", "settings:speech")
        self.assertEqual(k.check_speech(host(model=None, cloud=None)).state, "bad")     # nobody would hear them
        self.groq = "gsk_x"
        self.good(k.check_speech(host()), "Groq large-v3, отговори за 0,3 s")
        self.good(k.check_speech(host(speech_service="local")), "само на този компютър")

        def fails(e):
            def ask(key):
                raise e
            return ask
        self.patch(k, "ask_groq", fails(k.BadKey()))
        self.problem(k.check_speech(host()), "warn", "settings:speech")
        self.patch(k, "ask_groq", fails(OSError("timeout")))
        self.problem(k.check_speech(host()), "warn", "retry")

    def test_a_locked_wallet_is_not_a_missing_key(self):
        self.patch(config, "unread", {config.GROQ_USER, config.CLOUDFLARE_USER, config.KEYRING_USER})
        for r, state in ((k.check_speech(host()), "warn"), (k.check_claude(host(backend="api")), "bad")):
            self.problem(r, state, "retry")
            self.assertIn("не се отваря", r.title)
        self.groq = "gsk_x"
        self.assertIsNone(k.check_reserve(host(cloudflare_account="a")))

    def test_groq_limit(self):
        self.groq = "gsk_x"
        groq = speech.GroqTranscriber("gsk_x")
        groq.left["whisper-large-v3"] = 156
        self.good(k.check_speech(host(cloud=groq)), "остават 156 фрази")
        groq._blocked = {m: time.time() + 3600 for m in groq.models}
        self.problem(k.check_speech(host(cloud=groq)), "warn", "settings:speech")
        self.token = "t"
        self.good(k.check_speech(host(cloud=groq, cloudflare_account="a")), "през Cloudflare")

    def test_reserve(self):
        self.assertIsNone(k.check_reserve(host()))           # first the main key
        self.assertIsNone(k.check_reserve(host(speech_service="local")))
        self.groq = "gsk_x"
        self.problem(k.check_reserve(host()), "warn", "settings:speech")
        self.token = "t"
        self.good(k.check_reserve(host(cloudflare_account="a")), "Cloudflare")

    def test_cloudflare_answers(self):
        """The sentences are speech.CloudflareTranscriber's: if they change there, this must too."""
        src = Path(speech.__file__).read_text()
        for said, want in (("Cloudflare токенът или Account ID не е валиден", k.BadKey),
                           ("Cloudflare лимитът е изчерпан за днес", k.Spent)):
            self.assertIn(said, src)

            def ask(self, pcm, prompt="", said=said):
                raise RuntimeError(said)
            with mock.patch.object(speech.CloudflareTranscriber, "__call__", ask), self.assertRaises(want):
                ASK_CLOUDFLARE("a", "t")

    def test_local_model(self):
        self.good(k.check_offline(host()), "small")
        h = host(model=None)
        self.assertEqual(k.check_offline(h).state, "wait")   # its turn has not come
        with h.listener._model_lock:
            self.assertIn("480 MB", k.check_offline(h).fact)
        k._idle[id(h.listener)] = time.monotonic() - 60
        self.problem(k.check_offline(h), "warn", "load")
        h.listener.cloud = None
        self.assertEqual(k.check_offline(h).state, "bad")
        # On the disk is enough while the cloud answers: it stays out of memory until it is needed.
        self.patch(k, "have_model", lambda size: True)
        self.good(k.check_offline(host(model=None)), "ако облакът не отговори")

    def test_voice(self):
        self.patch(voice, "has_profile", lambda: False)
        self.problem(k.check_voice(host()), "warn", "voice")
        self.good(k.check_voice(host(only_my_voice=False)), "всички")
        self.patch(voice, "has_profile", lambda: True)
        self.good(k.check_voice(host(only_my_voice=False)), "изключен")
        self.patch(voice, "available", lambda: True)
        self.patch(voice, "MODEL_FILE", Path("/nonexistent/model.onnx"))
        self.problem(k.check_voice(host()), "warn", "voice-model")
        self.patch(voice, "MODEL_FILE", Path(__file__))
        self.good(k.check_voice(host()), "само теб")

    def test_microphone(self):
        out = {"get-volume": "Volume: 0.59\n", "inspect": '  * node.name = "alsa_input.pci-0000_00_1f.3"\n'}
        self.patch(k, "_out", lambda *cmd: out[cmd[1]])
        self.patch(k.shutil, "which", lambda name: "/usr/bin/" + name)
        self.good(k.check_mic(host()), "вграден, сила 59%")
        out["get-volume"] = "Volume: 0.59 [MUTED]\n"
        self.problem(k.check_mic(host()), "bad", "unmute")
        out["get-volume"] = ""
        self.problem(k.check_mic(host()), "bad", "retry")
        self.patch(k.shutil, "which", lambda name: "/usr/bin/dnf" if name == "dnf" else None)
        self.problem(k.check_mic(host()), "bad", "copy:sudo dnf install pipewire-utils")


ASK_CLOUDFLARE = k.ask_cloudflare


class Desktop(Case):
    def test_keys(self):
        self.good(k.check_keys(host()))
        self.problem(k.check_keys(host(keys=(False, True))), "warn", "settings:keys")
        self.assertIn(plat.TALK_KEY, k.check_keys(host(keys=(False, True))).title)
        self.assertIn(plat.TOGGLE_KEY, k.check_keys(host(keys=(True, False))).title)
        self.problem(k.check_keys(host(keys=(False, False))), "bad", "settings:keys")

    def test_keys_are_asked_again(self):
        h = host(keys=(False, True))
        h.read_keys = lambda: h.shortcuts_ok.update(talk=True)        # the other program let it go
        self.good(k.check_keys(h))

    def test_keys_on_a_mac_wait_for_a_restart(self):
        self.patch(plat, "MAC", True)
        with mock.patch.dict(sys.modules, {"airglide.macperm": mock.Mock(accessibility=lambda: True)}), \
                mock.patch.object(airglide, "macperm", mock.Mock(accessibility=lambda: True), create=True):
            r = k.check_keys(host(keys=(False, False)))
        self.assertEqual((r.state, r.why), ("bad", k.MAC_AGAIN))

    def test_a_wrong_account_is_said(self):
        import httpx
        r = httpx.Response(400, request=httpx.Request("POST", "https://api.cloudflare.com/x"))

        def answer(*_):
            r.raise_for_status()
        with mock.patch("airglide.speech.CloudflareTranscriber", lambda *a: answer):
            self.assertRaises(k.BadKey, ASK_CLOUDFLARE, "име", "токен")

    def test_windows(self):
        self.patch(kwin, "cursor", lambda: (1, 2))
        self.good(k.check_windows(host()))

        def silent():
            raise TimeoutError
        self.patch(kwin, "cursor", silent)
        self.problem(k.check_windows(host()), "bad", "retry")

    def test_screen(self):
        self.patch(k.os, "environ", {})
        self.patch(desktop, "kwin_capture", lambda: object())
        self.good(k.check_screen(host()), "през KWin, 0,01 s")
        self.patch(desktop, "kwin_capture", lambda: None)
        self.patch(desktop, "capture", lambda: object())
        self.good(k.check_screen(host()), "Spectacle")
        self.patch(desktop, "helper_capture", lambda: object())
        self.good(k.check_screen(host()), "през KWin")
        self.patch(desktop, "helper_capture", lambda: None)
        self.patch(desktop, "capture", lambda: time.sleep(1.05))
        self.problem(k.check_screen(host()), "warn", "retry")

        def missing():
            raise FileNotFoundError("spectacle")
        self.patch(desktop, "capture", missing)
        self.assertTrue(k.check_screen(host()).action.startswith("copy:sudo "))

    def test_input(self):
        self.patch(k, "_virtual_devices", lambda: False)
        self.patch(k, "UINPUT", Path("/nonexistent"))
        self.problem(k.check_input(host()), "bad", "copy:" + k.UINPUT_RULE)
        self.patch(k, "_virtual_devices", lambda: True)
        self.good(k.check_input(host()), "1920×1080")


class Mac(Case):
    """What a Mac asks for, tried on any computer."""

    def setUp(self):
        super().setUp()
        self.patch(plat, "MAC", True)
        from airglide import macperm
        for name in ("accessibility", "screen_recording", "microphone"):
            self.patch(macperm, name, lambda: self.allowed)

    def test_nothing_allowed(self):
        self.allowed = False
        self.problem(k.check_access(host()), "bad", "mac:accessibility")
        self.problem(k.check_screen(host()), "bad", "mac:screen")
        self.problem(k.check_mic(host()), "bad", "mac:mic")
        self.assertIsNone(k.check_keys(host(keys=(False, False))))      # the first one says so
        self.assertIsNone(k.check_windows(host()))
        self.assertIsNone(k.check_input(host()))

    def test_allowed(self):
        self.allowed = True
        self.patch(desktop, "capture", lambda: object())
        self.patch(k.os, "environ", {})
        for check in (k.check_access, k.check_screen, k.check_mic, k.check_keys):
            self.good(check(host()))

    def test_microphone_not_asked_yet(self):
        self.allowed = None
        self.good(k.check_mic(host()), "ще попита")

    def test_opens_the_right_pane(self):
        from airglide import macperm
        opened = []
        self.patch(macperm, "open_settings", opened.append)
        for which in macperm.SETTINGS:
            self.assertTrue(k.go(None, "mac:" + which))
        self.assertEqual(opened, list(macperm.SETTINGS))


class Running(unittest.TestCase):
    def test_a_stuck_check_does_not_hold_the_others(self):
        hang = threading.Event()
        checks = [Check("a", "А", lambda h: Result("ok", "А", "готово"), 5),
                  Check("stuck", "Екран", lambda h: hang.wait(5) and Result("ok", "Екран"), .15),
                  Check("broken", "Б", lambda h: 1 / 0, 5), Check("none", "В", lambda h: None, 5)]
        got, full = [], threading.Event()
        runner = k.Runner()

        def on(n, cid, r):
            got.append((cid, r))
            if len(got) >= 4:
                full.set()
        from PySide6.QtCore import Qt
        runner.result.connect(on, Qt.DirectConnection)
        t = time.monotonic()
        runner.start(None, checks)
        self.assertTrue(full.wait(3))
        self.assertLess(time.monotonic() - t, 2)
        by = dict(got)
        self.assertEqual(by["a"].state, "ok")
        self.assertIsNone(by["none"])
        self.assertEqual((by["broken"].state, by["broken"].action), ("warn", "retry"))
        self.assertIn("няма отговор", by["stuck"].title)
        full.clear()
        hang.set()                                   # it answers after all: the real result follows
        self.assertTrue(full.wait(3))
        self.assertEqual(got[-1], ("stuck", Result("ok", "Екран")))


class Words(unittest.TestCase):
    def test_verdict(self):
        ok, warn, bad = Result("ok", ""), Result("warn", ""), Result("bad", "")
        self.assertEqual(k.verdict([ok, Result("wait", "")])[0], "Всичко работи")
        self.assertEqual(k.verdict([ok, warn, warn]), ("Всичко важно работи", "Още две неща ще помогнат."))
        self.assertEqual(k.verdict([ok, warn])[1], "Още едно нещо ще помогне.")
        self.assertEqual(k.verdict([ok, warn, bad])[0], "Нещо важно не работи")
        self.assertEqual(k.verdict([bad, bad])[0], "Две важни неща не работят")

    def test_small_things(self):
        self.assertEqual([k.took(x) for x in (.001, .06, .1, .44, 2.0, 12)],
                         ["0,01 s", "0,06 s", "0,1 s", "0,4 s", "2 s", "12 s"])
        self.assertEqual(k.model_name("claude-opus-5-5"), "Opus 5.5")
        self.assertEqual(k.model_name("claude-haiku-4-5-20251001"), "Haiku 4.5")
        self.assertEqual(k.model_name("opus"), "opus")
        self.assertEqual((k.things(1), k.things(3), k.things(12)), ("едно нещо", "три неща", "12 неща"))

    def test_report_tells_no_secrets(self):
        home = str(Path.home())
        text = k.report([Result("ok", "Claude", "през абонамента ти"),
                         Result("bad", "Не виждам екрана", why=f"грешка в {home}/x и /home/maria/y, gsk_abcDEF123456, "
                                "sk-ant-api03-Ab_c-1, 0123456789abcdef0123456789abcdef, maria@example.com")], 0)
        for secret in (home, "maria", "gsk_", "sk-ant", "0123456789abcdef", "@example"):
            self.assertNotIn(secret, text)
        self.assertLess(text.index("Не виждам екрана"), text.index("Claude: през"))     # problems first
        self.assertIn("[не работи]", text)
        self.assertIn("[работи] Claude", text)


class Windows(unittest.TestCase):
    """The page and the help window with a stand-in for the controller."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.calls = []
        self.host = host()
        for name in ("open_settings", "open_voice", "try_it", "talk", "changed"):
            setattr(self.host, name, lambda *a, name=name, **kw: self.calls.append((name, *a, *kw.values())))

    def wait(self, until, seconds=3.0):
        end = time.monotonic() + seconds
        while not until() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(until())

    def test_problems_come_first_and_their_buttons_work(self):
        from airglide.ui.check_page import CheckPage, Problem
        some = [Check("a", "А", lambda h: Result("ok", "А", "добре"), 5),
                Check("w", "Б", lambda h: Result("warn", "Няма Б", why="x", button="Добави", action="settings:speech"), 5),
                Check("n", "Г", lambda h: None, 5),
                Check("b", "В", lambda h: Result("bad", "Няма В", why="x", button="Гласът", action="voice"), 5)]
        with mock.patch.object(k, "CHECKS", some):
            page, told = CheckPage(self.host), []
            page.problems.connect(told.append)
            page.start()
            self.assertFalse(page.again.isEnabled())
            self.wait(lambda: told)
            self.assertEqual(told, [2])
            self.assertTrue(page.again.isEnabled())
            rows = page.track.rows
            self.assertEqual([isinstance(r, Problem) for r in rows], [True, True, False])
            self.assertEqual([r.button.kind for r in rows[:2]], ["primary", "quiet"])
            rows[0].button.click()
            rows[1].button.click()
            self.assertEqual(self.calls, [("open_voice",), ("open_settings", "speech")])
            some[1:] = []
            page.results = {}
            page.start()
            self.wait(lambda: len(told) > 1)
            self.assertEqual((told[-1], page.title.text()), (0, "Всичко работи"))

    def test_a_click_on_an_example(self):
        from airglide.ui.help_win import HelpWindow
        win = HelpWindow(self.host)
        rows = {r.say.text: r for r in win.board.examples()}
        for text, send in (("отвори YouTube", True), ("заключи екрана", False), ("обобщи тази страница", False)):
            rows[text].click()
            self.assertEqual(self.calls[-1], ("try_it", text, send))
        win.search.setText("нещо, което го няма")
        self.assertEqual(win.board.examples(), [])
        win.none_try.click()
        self.assertEqual(self.calls[-1], ("try_it", "нещо, което го няма", False))


HARMLESS = {"open", "switch", "url", "scroll", "wait_app"}
HARMLESS_KEYS = {"ctrl+t", "ctrl+tab", "ctrl+shift+t", "ctrl+home", "ctrl+f", "ctrl+equal", "ctrl+minus", "alt+3", "audioplay",
                 "audionext", "audioprev", "audiomute", "audioraisevolume", "audiolowervolume"}


class Examples(unittest.TestCase):
    def test_the_instant_ones_need_no_model(self):
        for topic in INSTANT:
            for say in topic.says:
                self.assertIsNotNone(commands.parse(say.text), say.text)

    def test_the_others_do(self):
        for topic in CLAUDE:
            for say in topic.says:
                self.assertIsNone(commands.parse(say.text), say.text)
                self.assertFalse(say.run, say.text)

    def test_a_click_never_acts_on_their_work(self):
        for topic in INSTANT:
            for say in topic.says:
                steps = commands.parse(say.text).steps
                safe = all(s.do in HARMLESS or s.do == "key" and s.arg in HARMLESS_KEYS for s in steps)
                self.assertFalse(say.run and (not safe or any(s.risky for s in steps)), say.text)
        for text in ("напиши Здравей", "заключи екрана", "затвори таба", "затвори прозореца", "запази"):
            self.assertIn(text, [s.text for t in INSTANT for s in t.says if not s.run])

    def test_apps_they_open_have_a_name_for_every_computer(self):
        for topic in INSTANT:
            for say in topic.says:
                for s in commands.parse(say.text).steps:
                    if s.do in ("open", "switch"):
                        self.assertTrue(s.arg in desktop.ALIASES and s.arg in desktop.MAC_ALIASES, say.text)

    def test_search(self):
        def texts(q):
            return [s.text for _, says in pick(INSTANT + CLAUDE, q) for s in says]
        self.assertIn("затвори таба", texts("таб"))           # one that is not shown at first
        self.assertNotIn("назад", texts("таб"))
        self.assertIn("следваща песен", texts("музика"))      # by what the topic is about
        self.assertEqual(texts("полей цветята"), [])
        self.assertEqual(texts("„третия таб“"), ["третия таб"])
        few, everything = pick(INSTANT), pick(INSTANT, everything=True)
        self.assertEqual(len(few), len(INSTANT))
        self.assertGreater(sum(len(s) for _, s in everything), sum(len(s) for _, s in few))
        self.assertEqual(len(found(INSTANT[0], "youtube")), 1)
