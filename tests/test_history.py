import tempfile
import unittest
from pathlib import Path
from unittest import mock

from airglide import history


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(history, "FILE", Path(self.dir.name) / "h.jsonl")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.dir.cleanup()

    def test_summary_keeps_recent_until_clear(self):
        history.add("отвори zen", "Готово.", ["open_app(Zen)"])
        history.clear()
        history.add("потърси времето", "14 градуса", ["type_text(времето)", "key(enter)"])
        s = history.summary()
        self.assertIn("потърси времето", s)
        self.assertNotIn("отвори zen", s)

    def test_an_odd_line_end_does_not_cut_an_entry(self):
        history.add("прочети го", "ред\u2028друг\u0085трети", [])
        with history.FILE.open("a") as f:
            f.write("[1, 2]\n{broken\n")                # damaged lines are passed over
        history.add("после", "Готово.", [])
        self.assertEqual([e["ask"] for e in history.entries()], ["прочети го", "после"])
        self.assertEqual(history.recent()[0]["reply"], "ред\u2028друг\u0085трети")
        first = history.entries()[0]
        at = history.remove(first)
        self.assertEqual([e["ask"] for e in history.entries()], ["после"])
        history.put_back(first, at)
        self.assertEqual([e["ask"] for e in history.entries()], ["прочети го", "после"])

    def test_summary_is_bounded(self):
        for i in range(30):
            history.add("заявка %d " % i + "x" * 300, "отговор " + "y" * 200, ["key(enter)"] * 12)
        self.assertLessEqual(len(history.summary(max_chars=2000)), 2000)

    def test_brief(self):
        self.assertEqual(history.brief("mcp__airglide__open_app", {"name": "Zen"}), "open_app(Zen)")
        self.assertEqual(history.brief("screenshot", {}), "")


if __name__ == "__main__":
    unittest.main()
