import sys
import unittest
from unittest import mock

from airglide import actions, desktop, kwin
from airglide.actions import Env, Executor, ToolError

T3 = {"id": "t3", "app": "com.t3tools.T3Code", "desktopFile": "com.t3tools.T3Code",
      "title": "toplo v2 / Google Play Developer Age Verification", "x": 0, "y": 0, "w": 960, "h": 1080}
ZEN = {"id": "zen", "app": "zen", "desktopFile": "zen", "title": "Google Play Console — Zen Browser",
       "x": 960, "y": 0, "w": 960, "h": 1080}
BAR = {"id": "bar", "app": "airglide", "desktopFile": "", "title": "Airglide"}


class FakeKWin:
    """Active window that changes only when activate() works."""
    def __init__(self, active, obeys=True):
        self.active, self.obeys, self.calls = active, obeys, []

    def windows(self):
        return [T3, ZEN]

    def active_window(self):
        return self.active

    def activate(self, wid):
        self.calls.append(wid)
        if self.obeys:
            self.active = {"t3": T3, "zen": ZEN}[wid]
        return True


def executor(fake, target):
    env = Env(vin=mock.Mock(), desktop_w=1920, desktop_h=1080, status=lambda t: None,
              confirm=lambda q: True, point=lambda *a: None, focus_target=lambda: target,
              target_info=lambda: target)
    return Executor(env), env


class FocusTest(unittest.TestCase):
    def run_with(self, fake, target, name, args):
        ex, env = executor(fake, target)
        with mock.patch.multiple(kwin, windows=fake.windows, active_window=fake.active_window,
                                 activate=fake.activate), \
                mock.patch.object(desktop, "find_app", return_value=None), \
                mock.patch.object(desktop, "paste_text") as paste, \
                mock.patch.object(actions.time, "sleep"):
            return ex.do(name, args), paste, env

    def test_t3_in_front_and_no_target_types_into_zen(self):
        fake = FakeKWin(active=T3)
        with mock.patch.object(desktop, "default_browser_name", return_value="zen-browser"):
            out, paste, _ = self.run_with(fake, T3, "type_text", {"text": "play.google.com/console"})
        self.assertEqual(paste.call_args[0][2]["id"], "zen")
        self.assertNotIn("t3", [c for c in fake.calls if c == "t3"])

    def test_no_click_into_t3_by_accident(self):
        fake = FakeKWin(active=T3)
        with self.assertRaises(ToolError) as e, \
                mock.patch.object(Executor, "xy", lambda self, x, y: (float(x), float(y))):
            self.run_with(fake, ZEN, "click", {"x": 100, "y": 100})
        self.assertIn("T3 Code", str(e.exception))

    def test_t3_when_asked_for(self):
        req = [1]
        for name, args in [("switch_to_app", {"name": "T3 Code"}), ("open_app", {"name": "t3code"}),
                           ("type_text", {"text": "x", "window": "T3 Code"})]:
            fake = FakeKWin(active=ZEN)
            ex, env = executor(fake, ZEN)
            env.request_id = lambda: req[0]
            with mock.patch.multiple(kwin, windows=fake.windows, active_window=fake.active_window,
                                     activate=fake.activate), \
                    mock.patch.object(desktop, "find_app", return_value=None), \
                    mock.patch.object(desktop, "paste_text") as paste, \
                    mock.patch.object(actions.time, "sleep"), \
                    mock.patch.object(Executor, "xy", lambda self, x, y: (float(x), float(y))):
                ex.do(name, args)
                self.assertEqual(fake.active["id"], "t3", name)
                # in the same request: typing without window and clicking stay in T3 Code
                ex.do("type_text", {"text": "здравей"})
                self.assertEqual(paste.call_args[0][2]["id"], "t3")
                ex.do("click", {"x": 100, "y": 100})
                # a new request: T3 Code is off again, text goes to the last other window
                req[0] += 1
                ex.do("type_text", {"text": "y"})
                self.assertEqual(paste.call_args[0][2]["id"], "zen")
                fake.active = T3
                with self.assertRaises(ToolError):
                    ex.do("click", {"x": 100, "y": 100})

    def test_click_on_zen_is_fine(self):
        fake = FakeKWin(active=ZEN)
        with mock.patch.object(Executor, "xy", lambda self, x, y: (float(x), float(y))):
            out, _, _ = self.run_with(fake, ZEN, "click", {"x": 1200, "y": 300})
        self.assertEqual(out, [("text", "OK")])

    def test_find_window_skips_t3_unless_allowed(self):
        with mock.patch.object(kwin, "windows", return_value=[T3, ZEN]), \
                mock.patch.object(desktop, "find_app", return_value=None):
            self.assertIsNone(desktop.find_window("T3 Code"))
            self.assertEqual(desktop.find_window("T3 Code", allow_protected=True)["id"], "t3")

    @unittest.skipIf(sys.platform == "darwin", "Zen on Linux")
    def test_open_url_starts_zen_and_activates_it(self):
        fake = FakeKWin(active=T3)
        with mock.patch.object(desktop, "default_browser_name", return_value="zen-browser"), \
                mock.patch.object(desktop.shutil, "which", return_value="/usr/bin/zen-browser"), \
                mock.patch.object(desktop.subprocess, "Popen") as popen, \
                mock.patch.object(desktop.time, "sleep"):
            out, _, _ = self.run_with(fake, None, "open_url", {"url": "play.google.com/console"})
        self.assertEqual(popen.call_args[0][0], ["/usr/bin/zen-browser", "https://play.google.com/console"])
        self.assertEqual(fake.active["id"], "zen")
        self.assertIn("zen", out[0][1])

    def test_normalize_url(self):
        self.assertEqual(desktop.normalize_url("https://x.com/a"), "https://x.com/a")
        self.assertEqual(desktop.normalize_url("stampr.bg"), "https://stampr.bg")
        self.assertTrue(desktop.normalize_url("времето в София").startswith("https://www.google.com/search?q="))

    def test_title_match_prefers_browser_over_t3(self):
        with mock.patch.object(kwin, "windows", return_value=[T3, ZEN]), \
                mock.patch.object(desktop, "find_app", return_value=None):
            self.assertEqual(desktop.find_window("google play")["id"], "zen")

    def test_window_argument_brings_that_window_and_reports_it(self):
        fake = FakeKWin(active=T3)
        out, paste, _ = self.run_with(fake, T3, "type_text", {"text": "здравей", "window": "Zen"})
        self.assertEqual(fake.active["id"], "zen")
        self.assertEqual(paste.call_args[0][2]["id"], "zen")
        self.assertIn("zen", out[0][1])

    def test_bar_in_front_gives_keys_back_to_target(self):
        fake = FakeKWin(active=BAR)
        out, paste, _ = self.run_with(fake, ZEN, "type_text", {"text": "x"})
        self.assertEqual(paste.call_args[0][2]["id"], "zen")

    def test_refuses_when_focus_cannot_be_moved(self):
        fake = FakeKWin(active=T3, obeys=False)
        with self.assertRaises(ToolError) as e:
            self.run_with(fake, ZEN, "type_text", {"text": "x"})
        self.assertIn("Nothing was typed", str(e.exception))


if __name__ == "__main__":
    unittest.main()


class NoConfirmTest(unittest.TestCase):
    def test_confirmations_off_approves_without_asking(self):
        from airglide import agent, config
        asked = []
        env = Env(vin=mock.Mock(), desktop_w=1920, desktop_h=1080, status=lambda t: None,
                  confirm=lambda q: asked.append(q) or False, point=lambda *a: None,
                  focus_target=lambda: None, target_info=lambda: None)
        ex = Executor(env, confirm_risky=False)
        self.assertEqual(ex.do("confirm_with_user", {"question": "Да изпратя?"}), [("text", "approved")])
        with mock.patch("airglide.context.t3_send", return_value="Sent."):
            self.assertEqual(ex.do("t3_send", {"thread": "x", "message": "hi"}), [("text", "Sent.")])
        self.assertEqual(asked, [])
        off = agent.system_prompt(config.Settings(confirm_risky=False))
        self.assertNotIn("call confirm_with_user and stop", off)
        self.assertIn("without asking first", off)
        self.assertIn("call confirm_with_user and stop", agent.system_prompt(config.Settings(confirm_risky=True)))
