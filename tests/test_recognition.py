import unittest

from airglide import speech, voice


class RecognitionCleanupTest(unittest.TestCase):
    def test_invented_subtitle_sentences_are_removed(self):
        self.assertEqual(speech._clean("Благодаря ви, че гледахте тази серия. Добре, аз отворя ритъм."),
                         "Добре, аз отворя ритъм.")
        self.assertEqual(speech._clean("Абонирайте се!"), "")
        self.assertEqual(speech._clean("Благодаря, ще го направя."), "Благодаря, ще го направя.")

    def test_russian_is_detected_bulgarian_is_not(self):
        self.assertGreater(speech.russian_score("Да, да, но в основном не вижу. Игнорируем бе."), 0)
        self.assertGreater(speech.russian_score("Это мой аккаунт"), 0)
        self.assertEqual(speech.russian_score("Добре, искам да скролнеш надолу в акаунта."), 0)
        self.assertEqual(speech.russian_score("Давайте, нищо не пречи, просто така."), 0)

    def test_default_corrections(self):
        fix = lambda t: voice.apply(t, voice.DEFAULT_CORRECTIONS)
        self.assertEqual(fix("Надол. Недобе. дадол."), "Надол. Надолу. надолу.")
        self.assertEqual(fix("смени таба на Skydive"), "смени таба на Airglide")
        self.assertEqual(fix("чата за SetupR Glide"), "чата за Set Up Airglide")
        self.assertEqual(fix("отвори нов тапа в Т3 Code"), "отвори нов таб в T3 Code")

    def test_previous_russian_text_is_not_fed_back(self):
        l = speech.Listener("small", "bg", None)
        self.assertNotIn("Игнорируем", l._prompt("Да, в основном. Игнорируем бе."))
        self.assertIn("Отвори Zen", l._prompt("Отвори Zen"))

    def test_russian_result_is_tried_again_with_bulgarian_lead_in(self):
        prompts = []

        def cloud(pcm, prompt):
            prompts.append(prompt)
            return "Это мой аккаунт, сейчас." if len(prompts) == 1 else "Това е моят акаунт, сега."
        cloud.last_model = "whisper-large-v3"
        l = speech.Listener("small", "bg", cloud)
        l.corrections = {}
        self.assertEqual(l.transcribe(b"\0" * 32000), "Това е моят акаунт, сега.")
        self.assertEqual(len(prompts), 2)
        self.assertTrue(prompts[1].startswith(speech.BULGARIAN_ANCHOR))
        self.assertEqual(l.engine, "groq:whisper-large-v3")


if __name__ == "__main__":
    unittest.main()
