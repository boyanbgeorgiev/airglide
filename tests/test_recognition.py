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
        self.assertEqual(l.engine, "whisper-large-v3")

    def test_chain_falls_through_to_the_next_service(self):
        class Groq:
            last_model = "groq/whisper-large-v3"
            def wait_time(self): return 0.0
            def __call__(self, pcm, prompt=""): raise RuntimeError("Groq лимитът е изчерпан за момента")
        class CF:
            last_model = "cloudflare/whisper-large-v3-turbo"
            def __call__(self, pcm, prompt=""): return "Скролни надолу."
        chain = speech.CloudChain([Groq(), CF()])
        self.assertEqual(chain(b""), "Скролни надолу.")
        self.assertEqual(chain.last_model, "cloudflare/whisper-large-v3-turbo")
        self.assertEqual(chain.wait_time(), 0.0)

    def test_chain_warms_every_service(self):
        warmed = []
        class S:
            def __init__(self, n): self.n = n
            def warm(self): warmed.append(self.n)
        speech.CloudChain([S("groq"), S("cf"), object()]).warm()
        self.assertEqual(warmed, ["groq", "cf"])

    def test_chain_prefers_a_service_that_is_free_now(self):
        used = []
        class Busy:
            last_model = "a"
            def wait_time(self): return 30.0
            def __call__(self, pcm, prompt=""): used.append("a"); return "a"
        class Free:
            last_model = "b"
            def __call__(self, pcm, prompt=""): used.append("b"); return "b"
        self.assertEqual(speech.CloudChain([Busy(), Free()])(b""), "b")
        self.assertEqual(used, ["b"])

    def test_cloudflare_request_and_daily_limit(self):
        from unittest import mock
        cf = speech.CloudflareTranscriber("acc123", "tok", "bg")
        ok = mock.Mock(status_code=200, text="{}")
        ok.json.return_value = {"success": True, "result": {"text": " Отвори Zen. "}}
        with mock.patch.object(cf._http, "post", return_value=ok) as post:
            self.assertEqual(cf(b"\0" * 3200, "Airglide"), "Отвори Zen.")
        url, body = post.call_args[0][0], post.call_args[1]["json"]
        self.assertIn("/accounts/acc123/ai/run/@cf/openai/whisper-large-v3-turbo", url)
        self.assertEqual((body["language"], body["initial_prompt"]), ("bg", "Airglide"))
        limit = mock.Mock(status_code=429, text="daily free allocation used up")
        with mock.patch.object(cf._http, "post", return_value=limit), self.assertRaises(RuntimeError):
            cf(b"\0" * 3200)
        self.assertGreater(cf.wait_time(), 0)


if __name__ == "__main__":
    unittest.main()


class EngineLabelTest(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(speech.engine_label("groq/whisper-large-v3"), "Groq · large-v3")
        self.assertEqual(speech.engine_label("cloudflare/whisper-large-v3-turbo"), "Cloudflare · large-v3-turbo")
        self.assertEqual(speech.engine_label("local:small"), "локален · small")

    def test_engine_now_before_and_after_a_phrase(self):
        g = speech.GroqTranscriber("k", "whisper-large-v3", "bg")
        l = speech.Listener("small", "bg", g)
        self.assertEqual(l.engine_now(), "groq/whisper-large-v3")
        g._blocked["whisper-large-v3"] = 1e12          # out for the day
        self.assertEqual(l.engine_now(), "groq/whisper-large-v3-turbo")
        g._blocked["whisper-large-v3-turbo"] = 1e12
        cf = speech.CloudflareTranscriber("a", "t", "bg")
        l.cloud = speech.CloudChain([g, cf])
        self.assertEqual(l.engine_now(), "cloudflare/whisper-large-v3-turbo")
        self.assertEqual(speech.Listener("small", "bg", None).engine_now(), "local:small")
        l.engine = "groq/whisper-large-v3"
        self.assertEqual(l.engine_now(), "groq/whisper-large-v3")


class GiveUpTest(unittest.TestCase):
    def test_follow_up_mic_stops_when_nobody_talks(self):
        import os, tempfile, time
        d = tempfile.mkdtemp()
        fake = os.path.join(d, "pw-record")
        with open(fake, "w") as f:   # a silent microphone
            f.write("#!/bin/sh\nexec python3 -c \"import sys,time\nwhile True:\n"
                    "    sys.stdout.buffer.write(bytes(3200)); sys.stdout.flush(); time.sleep(0.1)\"\n")
        os.chmod(fake, 0o755)
        old = os.environ["PATH"]
        os.environ["PATH"] = d + os.pathsep + old
        try:
            l = speech.Listener("small", "bg", lambda pcm, p: "x")
            t0 = time.time()
            self.assertEqual(l.listen(give_up=1.0), "")
            self.assertLess(time.time() - t0, 4.0)
        finally:
            os.environ["PATH"] = old
