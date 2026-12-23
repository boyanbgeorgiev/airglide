import unittest

from airglide import app


class GoalTagsTest(unittest.TestCase):
    def test_tags_are_not_shown(self):
        self.assertEqual(app.strip_tags("Качих файловете. [DONE]"), "Качих файловете.")
        self.assertEqual(app.strip_tags("Трябва ми кодът от SMS-а. [NEED_INPUT]"), "Трябва ми кодът от SMS-а.")
        self.assertEqual(app.strip_tags("Париж."), "Париж.")


if __name__ == "__main__":
    unittest.main()
