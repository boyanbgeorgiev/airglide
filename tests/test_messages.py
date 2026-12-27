import time
import unittest

from airglide.ui import messages as m


class Problems(unittest.TestCase):
    def test_ordinary_answers_are_not_problems(self):
        for t in ("Готово.", "Лимитът на плана е 5 GB.", "", "Нямаш нови писма."):
            self.assertIsNone(m.problem(t), t)

    def test_what_the_workers_say(self):
        for text, kind in (
                ("Лимитът на абонамента е изчерпан засега: You've hit your limit · resets 6pm (Europe/Sofia)", "limit"),
                ("Claude Code не е логнат. Пусни `claude` в терминал и влез с акаунта си.", "login"),
                ("Не намирам Claude Code (командата claude). Инсталирай го или избери API ключ в Настройки.", "missing"),
                ("За това ми трябва модел. Избери абонамент или добави API ключ от ⋯ → Настройки. Без модел мога: …", "missing"),
                ("API ключът не е валиден. Смени го от ⋯ → Настройки.", "key"),
                ("Няма връзка с Anthropic. Провери интернета.", "network"),
                ("Микрофонът не проработи: No such file", "mic"),
                ("🤖 Задачата не стана: boom", "other"),
                ("Claude Code спря неочаквано. Опитай пак.", "other")):
            p = m.problem(text)
            self.assertEqual(p and p.kind, kind, text)
            self.assertTrue(p.title and p.text and p.buttons)

    def test_real_workers_use_these_sentences(self):
        """The sentences live in other files: if one is reworded there, this must be too."""
        import pathlib
        src = "".join((pathlib.Path(m.__file__).parent.parent / f).read_text()
                      for f in ("claude_code.py", "app.py", "agent.py"))
        for s in ("Лимитът на абонамента е изчерпан засега", "Claude Code не е логнат", "Не намирам Claude Code",
                  "За това ми трябва модел", "API ключът не е валиден", "Няма връзка с Anthropic", "Микрофонът не проработи",
                  "Claude Code спря неочаквано", "Claude Code върна грешка", "Твърде много заявки",
                  "Ключът няма достъп до този модел", "Ключът работи, но в Anthropic", "Нещо се обърка"):
            self.assertIn(s, src, s)
            self.assertIsNotNone(m.problem(s + ": x"), s)

    def test_status(self):
        self.assertEqual(m.status_of("Готово."), "done")
        self.assertEqual(m.status_of("Кой номер?", need=True), "need")
        self.assertEqual(m.status_of("Спрях."), "stopped")
        self.assertEqual(m.status_of("Нещо се обърка: x"), "failed")


class Times(unittest.TestCase):
    def setUp(self):
        self.now = time.mktime((2026, 12, 27, 14, 30, 0, 0, 0, -1))

    def at(self, *a):
        return time.mktime((*a, 0, 0, 0, -1))

    def test_reset(self):
        self.assertEqual(m.reset_time("resets 6pm (Europe/Sofia)", self.now), self.at(2026, 12, 27, 18, 0))
        self.assertEqual(m.reset_time("resets 9:15am", self.now), self.at(2026, 12, 28, 9, 15))
        self.assertEqual(m.reset_time("resets Dec 30, 3:30pm", self.now), self.at(2026, 12, 30, 15, 30))
        self.assertEqual(m.reset_time("resets Jan 2 at 1am", self.now), self.at(2027, 1, 2, 1, 0))
        self.assertEqual(m.reset_time("resets 18:45", self.now), self.at(2026, 12, 27, 18, 45))
        self.assertEqual(m.reset_time("usage limit reached|1798400000", self.now), 1798400000.0)
        self.assertEqual(m.reset_time("weekly limit reached", self.now), 0.0)

    def test_words(self):
        self.assertEqual(m.when_words(self.at(2026, 12, 27, 18, 0), self.now), "в 18:00")
        self.assertEqual(m.when_words(self.at(2026, 12, 28, 9, 5), self.now), "утре в 9:05")
        self.assertEqual(m.when_words(self.at(2026, 12, 30, 15, 30), self.now), "на 30 декември в 15:30")
        self.assertEqual(m.day_name(self.now - 86400, self.now), "Вчера")
        self.assertEqual(m.day_name(self.at(2026, 12, 24, 10, 0), self.now), "Четвъртък, 24 декември")
        self.assertEqual(m.ago(self.at(2026, 12, 24, 10, 0), self.now), "24 дек")


if __name__ == "__main__":
    unittest.main()
