"""Only the person's own voice keeps the microphone open and gets recognised; the local model stays
out of memory while the cloud does the work."""
import array
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from airglide import speech, voice

ME, VIDEO, QUIET = 8000, 5000, 0
MIC = """import sys,time
d=open(sys.argv[1],'rb').read()
for i in range(600):
    sys.stdout.buffer.write(d[i*3200:i*3200+3200].ljust(3200,b'\\0'))
    sys.stdout.flush(); time.sleep(.1)
"""


def sound(*parts) -> bytes:
    """[(seconds, how loud)]: the check below knows the voices by their loudness."""
    out = b""
    for s, v in parts:                      # with a breath now and then: an even tone is background
        for i in range(round(s * 10)):
            x = v if i % 7 != 5 else 0
            out += array.array("h", [x, -x] * 800).tobytes()
    return out


class Check:
    """A voice.VoiceCheck for these sounds: how much of what is heard is ME."""
    threshold, me, slow = .38, .7, 0.0

    def score(self, pcm):
        time.sleep(self.slow)
        a = [abs(x) for x in array.array("h", pcm)[::160] if x]
        return self.me * sum(x == ME for x in a) / len(a) if a else 0.0

    def check(self, pcm, lenient=False):
        if len(pcm) / 32000 < voice.MIN_CHECK_SECONDS:
            return True, None
        s = self.score(pcm)
        return s >= (.23 if lenient else self.threshold), s


class Cloud:
    last_model = "fake"

    def __init__(self, *answers):
        self.answers, self.got, self.prompts = list(answers), [], []

    def wait_time(self):
        return 0.0

    def __call__(self, pcm, prompt=""):
        self.got.append(pcm)
        self.prompts.append(prompt)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


@unittest.skipIf(sys.platform == "darwin", "fake pw-record microphone (Linux)")
class WhoTalksTest(unittest.TestCase):
    def listen(self, *parts, answers=("Отвори Zen.",), limit=speech.NOTHING_HEARD, **kw):
        """(seconds until the microphone closed, seconds of sound recognised, rejected phrases)"""
        with tempfile.TemporaryDirectory() as d:
            raw = os.path.join(d, "raw")
            with open(raw, "wb") as f:
                f.write(sound(*parts))
            cloud, li, no = Cloud(*answers), None, []
            li = speech.Listener("small", "bg", cloud)
            li.voice_check = Check()
            with mock.patch.object(speech, "mic_command", lambda: [sys.executable, "-c", MIC, raw]), \
                    mock.patch.object(speech, "NOTHING_HEARD", limit):
                t = time.time()
                li.listen(silence_stop=1.0, long_pause=2.0, max_seconds=20, on_rejected=no.append, **kw)
                return time.time() - t, sum(len(p) for p in cloud.got) / 32000, no

    def test_a_video_does_not_keep_the_microphone_open(self):
        took, heard, _ = self.listen((.3, QUIET), (3, ME), (20, VIDEO))
        self.assertLess(took, 9)            # it used to stay on for as long as the video talked
        self.assertGreater(heard, 2.9)
        self.assertLess(heard, 5)           # their words, without the rest of the video

    def test_a_video_alone_is_nobody(self):
        took, heard, no = self.listen((20, VIDEO), give_up=3.0)
        self.assertLess(took, 7.5)          # they may be talking along with it: that takes a longer look
        self.assertEqual(heard, 0)

    def test_their_words_come_out_of_the_middle(self):
        took, heard, _ = self.listen((4, VIDEO), (4, ME), (20, VIDEO), give_up=8.0)
        self.assertGreater(heard, 3.5)
        self.assertLess(heard, 8)
        self.assertLess(took, 14)

    def test_only_them_works_as_before(self):
        took, heard, no = self.listen((.3, QUIET), (2, ME), (20, QUIET))
        self.assertLess(took, 4.2)
        self.assertEqual(no, [])
        self.assertGreater(heard, 2)


    def test_they_start_just_before_the_microphone_would_close(self):
        # A video since the start, and they begin talking 0.6 s before the 3 s limit.
        took, heard, _ = self.listen((2.4, VIDEO), (4, ME), (20, VIDEO), give_up=3.0)
        self.assertGreater(heard, 3.9)
        self.assertLess(took, 11)

    def test_a_noise_then_a_pause_then_they_go_on(self):
        # „Искам да“, somebody's cough, and they go on just before the time for thinking is over.
        took, heard, no = self.listen((.3, QUIET), (1.2, ME), (.7, QUIET), (.9, VIDEO), (.1, QUIET), (3, ME), (20, QUIET),
                                      answers=("Искам да", "отвори Zen."))
        self.assertEqual(len(no), 0 if heard > 5 else 1)
        self.assertGreater(heard, 4.1)

    def test_film_talk_in_short_sentences_does_not_keep_it_open(self):
        talk = [(1.2, VIDEO), (.8, QUIET)] * 10
        with mock.patch.object(Check, "slow", .25):
            took, heard, no = self.listen(*talk, give_up=3.0)
        self.assertLess(took, 6)
        self.assertEqual(heard, 0)

    def test_an_unsure_voice_is_heard_to_the_end(self):
        # Far from the microphone they score between OTHER and OWN, and the whole phrase just passes.
        with mock.patch.object(Check, "me", .24):
            took, heard, _ = self.listen((.9, VIDEO), (1, QUIET), (5, ME), (20, QUIET), give_up=0.0, limit=3.0)
        self.assertGreater(heard, 4.9)

    def test_a_cancelled_dictation_stays_out_of_the_next(self):
        gate, got = threading.Event(), []
        li = speech.Listener("small", "bg", None)

        def recognise(pcm, before=""):
            if not got:
                got.append("old")
                gate.wait(10)
                return "грешни думи"
            return "верни думи"
        li.transcribe = recognise
        said = []
        with tempfile.TemporaryDirectory() as d:
            raw = os.path.join(d, "raw")
            with open(raw, "wb") as f:
                f.write(sound((.3, QUIET), (1, ME), (10, QUIET)))
            with mock.patch.object(speech, "mic_command", lambda: [sys.executable, "-c", MIC, raw]):
                first = threading.Thread(target=li.listen, kwargs={"on_phrase": said.append})
                first.start()
                while not got:
                    time.sleep(.02)
                li.stop(discard=True)
                first.join(5)
                threading.Timer(.5, gate.set).start()
                text = li.listen(silence_stop=1.0, on_phrase=said.append)
        self.assertEqual((said, text), (["верни думи"], "верни думи"))
        self.assertFalse(li.recognising)


class JudgeTest(unittest.TestCase):
    """One phrase at a time, without a microphone."""

    def judge(self, *parts, marks=(), lenient=True):
        got, no, over = [], [], threading.Event()

        def accepted(pcm):
            over.set() if pcm is None else got.append(len(pcm) / 32000)
        who = voice.WhoTalks(Check(), lenient, accepted, no.append)
        ph = voice.Phrase(sound(*parts))
        ph.marks = list(marks)
        who.cut(ph, 100.0)
        who.close()
        self.assertTrue(over.wait(5))
        return who, got, no

    def test_theirs_and_not_theirs(self):
        who, got, no = self.judge((2, ME))
        self.assertEqual((got, no, who.other, who.own_at), ([2.0], [], False, 100.0))
        who, got, no = self.judge((2, VIDEO))
        self.assertEqual((got, len(no), who.other, who.own_at), ([], 1, True, 0.0))

    def test_the_video_after_them_is_cut_off(self):
        marks = [(0, 2, .7), (2, 4, .7), (4, 6, .05), (6, 8, .0), (8, 10, .1)]
        who, got, _ = self.judge((4, ME), (6, VIDEO), marks=marks)
        self.assertEqual([round(x, 1) for x in got], [4.6])
        self.assertAlmostEqual(who.own_at, 100 - 5.4, places=1)

    def test_one_weak_moment_cuts_nothing(self):
        _, got, _ = self.judge((8, ME), marks=[(0, 2, .7), (2, 4, .1), (4, 6, .7), (6, 8, .7)])
        self.assertEqual(got, [8.0])

    def test_a_film_that_talks_along_cuts_nothing_short(self):
        """Their pieces are weak because of it, so three strange seconds are no proof; five as one are."""
        weak = [(0, 2, .3), (1, 3, .33), (2, 4, .1), (3, 5, .1), (4, 6, .35)]
        _, got, _ = self.judge((2, ME), (3, VIDEO), (3, ME), marks=weak)
        self.assertEqual(got, [8.0])
        long = [(0, 2, .3), (1, 3, .33), *((a, a + 2, .1) for a in range(3, 11)), (12, 14, .35)]
        _, got, _ = self.judge((3, ME), (9, VIDEO), (3, ME), marks=long)
        self.assertLess(got[0], 9)

    def test_nothing_is_decided_early_while_a_film_talks_along(self):
        for along, theirs in ((VIDEO, False), (ME, True)):
            who = voice.WhoTalks(Check(), True, lambda p: None, print)
            self.addCleanup(who.close)
            who._theirs_so_far, who.other, who.own_at, now = [.3, .35, .28], True, 10.0, 10.0
            ph, chunk = voice.Phrase(start=10.0), sound((.1, along))
            sure = []
            for i in range(75):
                now += .1
                ph.add(chunk, True, now)
                who._sound.append((now, chunk))
                sure.append(who._sure_of_it(now))
                time.sleep(.002)
            if theirs:
                self.assertFalse(any(sure))
                self.assertGreater(who.own_at, 14)
            else:
                self.assertTrue(5.5 < sure.index(True) / 10 < 7)
        who._theirs_so_far = [.7, .66, .6]                # a quiet room: two strange pieces were enough
        self.assertTrue(who._sure_of_it(now))

    def test_what_is_unsure_is_not_cut(self):
        # An echoing room: the phrase passes as a whole, though its pieces score low.
        marks = [(0, 2, .19), (1, 3, .16), (2, 4, .19), (3, 5, .24), (4, 6, .31)]
        with mock.patch.object(Check, "me", .31):
            _, got, no = self.judge((6.6, ME), marks=marks)
        self.assertEqual((got, no), ([6.6], []))

    def test_a_weak_rest_is_judged_with_its_beginning(self):
        with mock.patch.object(Check, "check", lambda s, pcm, lenient=False: (len(pcm) > 32000 * 5, .2)):
            got, over = [], threading.Event()
            who = voice.WhoTalks(Check(), True, lambda p: over.set() if p is None else got.append(len(p) / 32000), print)
            for before in (None, voice.Phrase(sound((4, ME)))):
                ph = voice.Phrase(sound((3, ME)))
                ph.marks, ph.before = [(0, 2, .2), (1, 3, .22)], before
                who.cut(ph, 100.0)
            who.close()
            over.wait(5)
        self.assertEqual(got, [3.0])

    def test_a_broken_check_lets_everything_through(self):
        with mock.patch.object(Check, "check", side_effect=RuntimeError):
            _, got, no = self.judge((2, VIDEO))
        self.assertEqual((got, no), ([2.0], []))


class BackgroundTest(unittest.TestCase):
    def test_quiet_after_a_loud_noise_is_noticed_at_once(self):
        for judged in (True, False):
            level = None
            for _ in range(60):
                level = speech.background(level, 15000, judged)
            for _ in range(2):
                level = speech.background(level, 60, judged)
            self.assertLess(level * 2.5, 1000)   # so quiet speech after it counts as speech

    def test_short_dips_are_not_the_level(self):
        import random
        r, level, over = random.Random(1), 600.0, 0
        for _ in range(600):                     # a fan that is now louder, now quieter
            rms = 600 * max(.02, r.gauss(1, .3))
            over += rms > max(level * 2.5, 500)
            level = speech.background(level, rms, judged=False)
        self.assertLess(over, 150)               # each one is "speech" and keeps the microphone on

    def test_long_speech_does_not_become_the_background(self):
        level = speech.background(None, 50)
        for _ in range(60):                      # 6 s without a breath
            level = speech.background(level, 3000)
        self.assertLess(level * 2.5, 3000)


class EchoTest(unittest.TestCase):
    def listener(self, *answers):
        cloud = Cloud(*answers)
        li = speech.Listener("small", "bg", cloud)
        li.vocabulary = "T3 Code, Airglide, Claude"
        return li, cloud

    def test_the_phrase_before_again_is_asked_once_more(self):
        li, cloud = self.listener("Добре, запиши всичко това.", "Затвори таба.")
        self.assertEqual(li.transcribe(b"\0" * 32000, "Отвори го. Добре, запиши всичко това."), "Затвори таба.")
        self.assertNotIn("запиши", cloud.prompts[1])

    def test_said_twice_stays(self):
        li, cloud = self.listener("Още малко надолу.", "Още малко надолу")
        self.assertEqual(li.transcribe(b"\0" * 32000, "Още малко надолу."), "Още малко надолу.")

    def test_only_the_prompt_is_nothing(self):
        li, cloud = self.listener("Отвори Zen и T3 Code, смени таба.", "T3 Code, Airglide, Claude")
        self.assertEqual(li.transcribe(b"\0" * 32000), "")

    def test_a_russian_second_answer_is_not_taken(self):
        li, _ = self.listener("Още малко надолу.", "Ещё немного вниз, пожалуйста.")
        self.assertEqual(li.transcribe(b"\0" * 32000, "Още малко надолу."), "Още малко надолу.")

    def test_thanks_in_their_voice_after_other_words_stays(self):
        li, _ = self.listener("Благодаря ви много.")
        self.assertEqual(li.transcribe(b"\0" * 32000, "Ще закъснея."), "")
        li.voice_check = Check()
        self.assertEqual(li.transcribe(b"\0" * 32000, "Ще закъснея."), "Благодаря ви много.")
        self.assertEqual(li.transcribe(b"\0" * 32000), "")

    def test_new_words_cost_one_request(self):
        li, cloud = self.listener("Провери пощата ми.")
        li.transcribe(b"\0" * 32000, "Отвори Gmail.")
        self.assertEqual(len(cloud.prompts), 1)

    def test_lone_thanks_is_invented(self):
        self.assertEqual(speech._clean("Благодаря ви!"), "")
        self.assertEqual(speech._clean("Благодаря!"), "Благодаря!")
        self.assertEqual(speech._clean("Благодаря ви, продължете."), "Благодаря ви, продължете.")


class LocalModelTest(unittest.TestCase):
    def load(self, cloud, on_disk=True):
        from airglide.app import Airglide
        a = Airglide.__new__(Airglide)
        a.settings = mock.Mock(only_my_voice=False)
        a.listener = li = mock.Mock(cloud=cloud, model_size="small")
        done = threading.Event()
        (li.fetch if cloud and not on_disk else li.load).side_effect = done.set
        with mock.patch("airglide.checks.have_model", lambda size: on_disk):
            a._load_listener()
            done.wait(.5)
        return li

    def test_it_stays_on_the_disk_while_the_cloud_answers(self):
        self.load(mock.Mock(warm=lambda: True)).load.assert_not_called()
        li = self.load(mock.Mock(warm=lambda: True), on_disk=False)
        li.fetch.assert_called_once()
        li.load.assert_not_called()

    def test_it_is_loaded_when_it_will_be_needed(self):
        self.load(mock.Mock(warm=lambda: False)).load.assert_called_once()
        self.load(None).load.assert_called_once()

    def test_memory_is_given_back_after_a_while(self):
        li = speech.Listener("small", "bg", None)
        li._model, li._model_used = object(), time.time() - 100
        self.assertFalse(li.unload(600))
        with li._model_lock:
            self.assertFalse(li.unload(60))       # it is being loaded or used
        self.assertTrue(li.unload(60))
        self.assertIsNone(li._model)

    def test_it_loads_from_the_disk_without_the_internet(self):
        import types
        for on_disk in (True, False):
            asked = []

            def model(size, local_files_only=False, **_):
                asked.append(local_files_only)
                if local_files_only and not on_disk:
                    raise RuntimeError("not there")
                return size
            li = speech.Listener("small", "bg", None)
            with mock.patch.dict(sys.modules, {"faster_whisper": types.SimpleNamespace(WhisperModel=model)}):
                li.load()
            self.assertEqual((li._model, asked, li.load_error), ("small", [True] if on_disk else [True, False], ""))

    def test_a_download_can_be_seen_and_a_failure_is_remembered(self):
        import types
        li = speech.Listener("small", "bg", None)
        seen = []
        fake = types.SimpleNamespace(download_model=lambda size: seen.append(li._model_lock.locked()),
                                     WhisperModel=mock.Mock(side_effect=OSError("disk full")))
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}):
            li.fetch()
            with self.assertRaises(OSError):
                li.load()
        self.assertEqual((seen, li.load_error, li._model_lock.locked()), ([True], "disk full", False))


if __name__ == "__main__":
    unittest.main()
