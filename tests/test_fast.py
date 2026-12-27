import unittest
from unittest import mock

from airglide import a11y, actions, commands, desktop, kwin
from airglide.actions import Env, Executor, ToolError

ZEN = {"id": "zen", "app": "zen", "desktopFile": "zen", "title": "Gmail — Zen Browser", "pid": 5,
       "x": 0, "y": 0, "w": 1920, "h": 1080, "cx": 0, "cy": 30}


def elem(role, name, x=100, y=50):
    return a11y.Elem(role, name, x, y, 40, 20, acc=mock.Mock())


class CommandsTest(unittest.TestCase):
    def steps(self, text):
        p = commands.parse(text)
        return None if p is None else [(s.do, s.arg) for s in p.steps]

    def test_sites_search_tabs_and_clicks(self):
        self.assertEqual(self.steps("Отвори Gmail."), [("url", "mail.google.com")])
        self.assertEqual(self.steps("влез в youtube"), [("url", "youtube.com")])
        self.assertEqual(self.steps("гугълни python asyncio"),
                         [("url", "https://www.google.com/search?q=python+asyncio")])
        self.assertEqual(self.steps("отиди на третия таб"), [("key", "alt+3")])
        self.assertEqual(self.steps("Кликни на Изпрати."), [("click_name", "изпрати")])
        self.assertEqual(self.steps("натисни enter"), [("key", "return")])
        self.assertEqual(self.steps("скролни малко надолу"), [("scroll", "down")])

    def test_not_everything_is_local(self):
        self.assertIsNone(self.steps("потърси Иван във Viber"))
        self.assertIsNone(self.steps("Изпрати имейла на Иван"))
        self.assertIsNone(self.steps("кликни"))


class A11yTest(unittest.TestCase):
    def test_score_prefers_exact_buttons(self):
        found = sorted([elem("label", "Изпрати"), elem("push button", "Изпрати"),
                        elem("link", "Изпрати по-късно")], key=lambda e: -a11y.score(e, "изпрати"))
        self.assertEqual(found[0].role, "push button")
        self.assertEqual(a11y.score(elem("link", "Входящи"), "изпрати"), 0)


def executor():
    env = Env(vin=mock.Mock(), desktop_w=1920, desktop_h=1080, status=lambda t: None,
              confirm=lambda q: True, point=lambda *a: None, focus_target=lambda: ZEN,
              target_info=lambda: ZEN, dictation=lambda: None)
    return Executor(env, confirm_risky=False)


class ToolsTest(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(actions.time, "sleep"),
                  mock.patch.multiple(kwin, windows=lambda: [ZEN], active_window=lambda: ZEN,
                                      activate=lambda i: True),
                  mock.patch.object(a11y, "available", return_value=True)):
            p.start()
            self.addCleanup(p.stop)

    def test_click_element_presses_by_name(self):
        e = elem("push button", "Изпрати")
        with mock.patch.object(a11y, "find", return_value=[e]), \
                mock.patch.object(a11y, "press", return_value=True) as press:
            out = executor().do("click_element", {"name": "Изпрати"})
        press.assert_called_once_with(e)
        self.assertIn("pressed", out[0][1])

    def test_click_element_without_action_clicks_its_centre(self):
        ex = executor()
        with mock.patch.object(a11y, "find", return_value=[elem("push button", "OK", 300, 200)]), \
                mock.patch.object(a11y, "press", return_value=False):
            ex.do("click_element", {"name": "OK"})
        ex.env.vin.click.assert_called_once_with(300, 200)

    def test_a_row_scrolled_out_of_view_is_not_clicked(self):
        ex = executor()
        with mock.patch.object(a11y, "find", return_value=[elem("list item", "z.txt", 300, 2400)]), \
                mock.patch.object(a11y, "press", return_value=False), self.assertRaises(ToolError) as e:
            ex.do("click_element", {"name": "z.txt"})
        self.assertIn("scrolled out of view", str(e.exception))
        ex.env.vin.click.assert_not_called()

    def test_click_element_not_found_says_to_look(self):
        with mock.patch.object(a11y, "find", return_value=[]), self.assertRaises(ToolError) as e:
            executor().do("click_element", {"name": "Липсва"})
        self.assertIn("screenshot", str(e.exception))

    def test_steps_run_in_order_and_stop_at_a_failure(self):
        ex = executor()
        with mock.patch.object(desktop, "paste_text"):
            out = ex.do("steps", {"steps": [{"tool": "key", "args": {"combo": "ctrl+t"}},
                                            {"tool": "type_text", "args": {"text": "hi"}}]})
        self.assertIn("1. key", out[0][1])
        with mock.patch.object(a11y, "find", return_value=[]), self.assertRaises(ToolError) as e:
            ex.do("steps", {"steps": [{"tool": "key", "args": {"combo": "f5"}},
                                      {"tool": "click_element", "args": {"name": "X"}},
                                      {"tool": "key", "args": {"combo": "Return"}}]})
        self.assertIn("step 2", str(e.exception))
        self.assertEqual([c.args for c in ex.env.vin.press.call_args_list], [("ctrl+t", 1), ("f5", 1)])   # no Return

    def test_screenshot_after(self):
        shot = mock.Mock(jpeg=b"img", width=10, height=10)
        with mock.patch.object(desktop, "screenshot", return_value=shot):
            out = executor().do("key", {"combo": "f5", "screenshot_after": True})
        self.assertEqual(out[1], ("image", b"img"))


if __name__ == "__main__":
    unittest.main()
