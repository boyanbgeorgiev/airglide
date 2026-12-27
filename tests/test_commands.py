import sys
import unittest

from airglide import commands as c
from airglide.inputdev import parse_combo


def steps(text, can_open=lambda n: n not in ("safari", "mail")):
    plan = c.parse(text, can_open)
    return None if plan is None else [(s.do, s.arg) for s in plan.steps]


class Parse(unittest.TestCase):
    def test_shortcuts(self):
        self.assertEqual(steps("нов таб"), [("key", "ctrl+t")])
        self.assertEqual(steps("Open a new tab."), [("key", "ctrl+t")])
        self.assertEqual(steps("превърти надолу"), [("scroll", "down")])
        self.assertTrue(c.parse("затвори таба").steps[0].risky)

    def test_press(self):
        self.assertEqual(steps("press 7"), [("key", "7")])
        self.assertEqual(steps("натисни ентър"), [("key", "return")])

    def test_open_chain(self):
        self.assertEqual(steps("отвори zen и viber"), [("open", "zen"), ("open", "viber")])
        self.assertIsNone(steps("open safari and mail"))

    def test_calculator(self):
        plan = c.parse("open calculator and add 2 and 2", lambda n: True)
        self.assertEqual(plan.reply, "2 + 2 = 4")
        keys = [s.arg for s in plan.steps if s.do == "key"]
        self.assertEqual(keys, ["escape", "2", "kp_add", "2", "kp_enter"])

    def test_maths(self):
        self.assertEqual(c.parse("колко е 84 по 36").reply, "84 × 36 = 3 024")
        self.assertEqual(c.parse("what is 10 divided by 4").reply, "10 ÷ 4 = 2.5")
        self.assertEqual(c.parse("колко е 10 делено на 4").reply, "10 ÷ 4 = 2,5")
        self.assertEqual(c.parse("колко е 15% от 240").reply, "15% от 240 = 36")

    def test_type_keeps_case(self):
        self.assertEqual(steps("напиши Здравей, Иване!"), [("type", "Здравей, Иване!")])

    def test_needs_model(self):
        self.assertIsNone(steps("какво има на екрана ми"))
        self.assertIsNone(steps("обобщи тази страница"))


class Combos(unittest.TestCase):
    @unittest.skipIf(sys.platform == "darwin", "Linux key codes")
    def test_parse(self):
        self.assertEqual(parse_combo("ctrl+shift+t"), [29, 42, 20])
        self.assertEqual(parse_combo("Return"), [28])
        self.assertEqual(parse_combo("alt+Tab"), [56, 15])


if __name__ == "__main__":
    unittest.main()
