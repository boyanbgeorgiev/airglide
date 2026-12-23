import unittest

from airglide import voice


class VoiceTest(unittest.TestCase):
    WORDS = ["StampR", "T3 Code", "Ритъм"]

    def test_learns_mistakes_on_their_words_only(self):
        self.assertEqual(voice.learn("Отвори Zen и влез в StampR.", "Отвори Зен и влез в Стампер.", self.WORDS),
                         {"Зен": "Zen", "Стампер": "StampR"})   # Zen is one of the everyday command words
        self.assertEqual(voice.learn("Airglide, скролни надолу, още малко.", "Skydive, скрони Недобе, още малко.", []),
                         {"Skydive": "Airglide", "скрони": "скролни", "Недобе": "надолу"})
        self.assertEqual(voice.learn("Отвори сайта сега.", "Отвори сайтът сега.", []), {})   # not their words
        self.assertEqual(voice.learn("Пусни задача в T3 Code.", "Пусни задача в Т3 код.", self.WORDS),
                         {"Т3 код": "T3 Code"})
        self.assertEqual(voice.learn("Добави в Ритъм задача.", "Добави в ритъм задача.", self.WORDS), {})

    def test_apply_whole_words_any_case(self):
        m = {"Стампер": "StampR", "Т3 код": "T3 Code"}
        self.assertEqual(voice.apply("влез в стампер и в т3 код", m), "влез в StampR и в T3 Code")
        self.assertEqual(voice.apply("стамперите", m), "стамперите")

    def test_corrections_text_round_trip(self):
        m = voice.parse_corrections("Стампер → StampR\nритам -> Ритъм\nбез стрелка")
        self.assertEqual(m, {"Стампер": "StampR", "ритам": "Ритъм"})
        self.assertEqual(voice.parse_corrections(voice.format_corrections(m)), m)


if __name__ == "__main__":
    unittest.main()
