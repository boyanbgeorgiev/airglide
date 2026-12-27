"""Dictation with room to think, answers that stay, history with steps, two levels, T3 Code."""
import json
import os
import queue
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from airglide import speech


def _fake_mic(seconds_loud: float) -> str:
    """A pw-record that is loud for a while, then silent."""
    d = tempfile.mkdtemp()
    fake = os.path.join(d, "pw-record")
    loud = int(seconds_loud * 10)
    with open(fake, "w") as f:
        f.write(f"""#!{sys.executable}
import sys, time, array
loud = array.array('h', [8000, -8000] * 800).tobytes()
for i in range(400):
    sys.stdout.buffer.write(loud if i < {loud} else bytes(3200))
    sys.stdout.flush()
    time.sleep(0.1)
""")
    os.chmod(fake, 0o755)
    return d


@unittest.skipIf(sys.platform == "darwin", "fake pw-record microphone (Linux)")
class PauseToThinkTest(unittest.TestCase):
    def listen_for(self, said: str, **kw) -> float:
        d = _fake_mic(1.0)
        old = os.environ["PATH"]
        os.environ["PATH"] = d + os.pathsep + old
        try:
            class Cloud:   # recognises every phrase as `said`, at once
                last_model = "fake"

                def wait_time(self):
                    return 0.0

                def __call__(self, pcm, prompt=""):
                    return said
            l = speech.Listener("small", "bg", Cloud())
            t0 = time.time()
            text = l.listen(silence_stop=1.0, long_pause=3.0, **kw)
            self.assertEqual(text, said)
            return time.time() - t0
        finally:
            os.environ["PATH"] = old

    def test_finished_sentence_ends_after_the_short_pause(self):
        self.assertLess(self.listen_for("Отвори Zen."), 3.0)

    def test_unfinished_sentence_waits_longer(self):
        self.assertGreater(self.listen_for("Отвори Zen и после"), 3.6)

    def test_model_saying_not_finished_waits_longer(self):
        self.assertGreater(self.listen_for("Отвори Zen.", unfinished=lambda t: True), 3.6)

    def test_a_cancelled_dictation_leaves_nothing_behind(self):
        d = _fake_mic(30)
        with mock.patch.dict(os.environ, PATH=d + os.pathsep + os.environ["PATH"]):
            li = speech.Listener("small", "bg", lambda pcm, prompt="": "")
            t = threading.Thread(target=li.listen, daemon=True)
            t.start()
            end = time.time() + 5
            while not li.mid_phrase and time.time() < end:
                time.sleep(.02)
            self.assertTrue(li.mid_phrase)
            li.stop(discard=True)
            t.join(5)
            self.assertFalse(li.mid_phrase)      # or the voice window thinks the bar still listens

    def test_a_silent_microphone_does_not_hang(self):
        with mock.patch.object(speech, "mic_command", lambda: ["sleep", "20"]):
            stop = threading.Event()
            threading.Timer(.3, stop.set).start()
            t = time.time()
            self.assertEqual(speech.record_phrase(stop=stop), b"")
            self.assertEqual(speech.record_phrase(max_seconds=.3), b"")
        self.assertLess(time.time() - t, 4)

    def test_open_ends(self):
        for t in ("Отвори Zen и", "Влез в Gmail, после", "искам да,", "Open the tab and"):
            self.assertTrue(speech.sounds_unfinished(t), t)
        for t in ("Отвори Zen.", "Колко е 2+2?", "Надолу.", ""):
            self.assertFalse(speech.sounds_unfinished(t), t)


class WaitingTest(unittest.TestCase):
    def test_waiting_as_last_line(self):
        from airglide.app import is_waiting, strip_waiting
        self.assertTrue(is_waiting("WAITING"))
        self.assertTrue(is_waiting("Still unclear what action is wanted.\n\nWAITING"))
        self.assertFalse(is_waiting("Готово. [DONE]"))
        self.assertEqual(strip_waiting("Still unclear.\n\nWAITING"), "Still unclear.")


class LevelTest(unittest.TestCase):
    def make(self, mode="auto"):
        from airglide.app import Airglide
        a = Airglide.__new__(Airglide)
        a.settings = mock.Mock(think_mode=mode)
        a.deep_until, a.need_input = 0.0, False
        return a

    def test_short_commands_are_quick_goals_are_deep(self):
        a = self.make()
        self.assertEqual(a._level_for(1, "Натисни Save"), "quick")
        self.assertEqual(a._level_for(1, "Отвори ChatGPT таба"), "quick")
        self.assertEqual(a._level_for(1, "Продължи с попълването на Google Play"), "deep")
        self.assertEqual(a._level_for(1, "Пусни го в T3 Code"), "deep")
        self.assertEqual(a._level_for(1, "Искам да отидеш в Play Console и да видиш какво още трябва"), "deep")

    def test_go_on_stays_in_the_same_conversation(self):
        a = self.make()
        for level in ("quick", "deep"):
            a.last_level = (level, time.time() - 60)
            for text in ("Продължи.", "продължи", "Добре, продължи", "давай", "Continue"):
                self.assertEqual(a._level_for(1, text), level, text)
        self.assertEqual(a._level_for(1, "Продължи с попълването на Google Play"), "deep")
        a.last_level = ("quick", time.time() - 60)
        for text in ("Давай, провери пощата", "Давай, оправи тестовете", "Continue the upload"):     # new work
            self.assertEqual(a._level_for(1, text), "deep", text)

    def test_follow_ups_stay_deep(self):
        a = self.make()
        a.deep_until = time.time() + 100
        self.assertEqual(a._level_for(1, "Кодът е 650142"), "deep")
        a.deep_until = 0
        self.assertEqual(a._level_for(1, "Кодът е 650142"), "quick")

    def test_fixed_modes(self):
        self.assertEqual(self.make("deep")._level_for(1, "Надолу"), "deep")
        self.assertEqual(self.make("quick")._level_for(1, "Продължи с всичко докрай моля те"), "quick")


class HistoryStepsTest(unittest.TestCase):
    def setUp(self):
        from airglide import history
        self.history = history
        self.tmp = tempfile.mkdtemp()
        from pathlib import Path
        self.patch = mock.patch.object(history, "FILE", Path(self.tmp) / "h.jsonl")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def test_full_answer_and_steps_are_kept(self):
        long_reply = "Отговор. " * 200
        steps = [{"k": "think", "text": "Мисля как…"}, {"k": "tool", "text": "Натискам «Save»"},
                 {"k": "result", "text": "t3_wait: " + "агентът каза " * 300}]
        self.history.add("Качи приложението", long_reply, ["click_element(Save)"], "zen", steps=steps,
                         level="deep", seconds=12.3)
        e = self.history.entries()[-1]
        self.assertEqual(e["reply"], long_reply[:20000])
        self.assertEqual([s["k"] for s in e["steps"]], ["think", "tool", "result"])
        self.assertGreater(len(e["steps"][2]["text"]), 3000)
        self.assertEqual((e["level"], e["secs"]), ("deep", 12.3))

    def test_meanwhile_lists_what_the_other_conversation_did(self):
        t = time.time()
        time.sleep(0.01)
        self.history.add("Отвори Gmail", "Отворих го.", ["open_url(gmail.com)"])
        self.assertIn("Отвори Gmail", self.history.since(t))
        self.assertEqual(self.history.since(time.time() + 1), "")
        self.history.add("Прати го", "Пратих го.", [], conv="c1")          # what it did itself is not news to it
        self.assertNotIn("Прати го", self.history.since(t, conv="c1"))
        self.assertIn("Прати го", self.history.since(t, conv="c2"))

    def test_describe_steps(self):
        d = self.history.describe
        self.assertEqual(d("click_element", {"name": "Save"}), "Натискам «Save»")
        self.assertEqual(d("open_url", {"url": "play.google.com"}), "Отварям «play.google.com»")
        self.assertIn("Пиша «здравей»", d("steps", {"steps": [{"tool": "type_text", "args": {"text": "здравей"}}]}))


class TraceTest(unittest.TestCase):
    def test_thinking_steps_and_t3_answers_are_traced(self):
        from airglide.claude_code import CodeAgent
        ca = CodeAgent.__new__(CodeAgent)
        ca.cancel = mock.Mock(is_set=lambda: False)
        ca.events = queue.Queue()
        ca.lock = __import__("threading").Lock()
        ca.turn_lock = __import__("threading").Lock()
        ca.taken, ca.sent, ca.in_turn, ca.shots, ca.actions = 1, 1, True, 0, []
        seen = []
        ca.on_trace = lambda k, t: seen.append((k, t))
        evs = [
            {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "Първо отварям нишката."}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "a1", "name": "mcp__airglide__t3_wait",
                                                           "input": {"thread": "current"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a1",
                                                      "content": [{"type": "text", "text": "The agent's answer: готово"}]}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "a2", "name": "mcp__airglide__click",
                                                           "input": {"x": 1, "y": 2}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a2", "is_error": True,
                                                      "content": [{"type": "text", "text": "Not clicked"}]}]}},
            {"type": "result", "subtype": "success", "result": "Готово. [DONE]"},
        ]
        for e in evs:
            ca.events.put((1, json.dumps(e)))
        out = ca._read(1, lambda t: None, None)
        self.assertEqual(out, "Готово. [DONE]")
        kinds = [k for k, _ in seen]
        self.assertEqual(kinds, ["think", "tool", "result", "tool", "error"])
        self.assertIn("готово", seen[2][1])
        self.assertIn("Чакам T3 Code «current»", seen[1][1])


class T3Test(unittest.TestCase):
    def test_current_thread_is_the_one_open_in_the_window(self):
        from airglide import context
        wins = [{"app": "zen", "title": "x"}, {"app": "com.t3tools.T3Code", "title": "toplo v2 / Google Play Age"}]
        threads = [{"id": "a" * 36, "title": "Google Play Age", "project": "toplo v2", "status": "", "updated": ""},
                   {"id": "b" * 36, "title": "Other", "project": "StampR", "status": "", "updated": ""}]
        with mock.patch.object(context, "t3_threads", return_value=threads):
            self.assertEqual(context.t3_current(wins)["id"], "a" * 36)
            with mock.patch.object(context, "t3_current", return_value=threads[0]):
                self.assertEqual(context._resolve_thread("current")[0], "a" * 36)

    def test_same_message_is_not_sent_twice(self):
        from airglide import context
        tid = "11111111-2222-3333-4444-555555555555"
        ok = mock.Mock(returncode=0, stdout="", stderr="")
        context._recent_sends.clear()
        with mock.patch.object(context, "T3_CLI", mock.Mock(exists=lambda: True, __str__=lambda s: "t3")), \
                mock.patch.object(context, "_latest_run", return_value="r1"), \
                mock.patch.object(context.subprocess, "run", return_value=ok) as run:
            context.t3_send(tid, "Дай scp команда")
            again = context.t3_send(tid, "  дай scp   команда ")
            self.assertEqual(run.call_count, 1)
            self.assertIn("Not sent again", again)

    def test_read_formats_the_messages(self):
        from airglide import context
        tid = "11111111-2222-3333-4444-555555555555"
        shown = {"thread": {"title": "Play", "status": "idle"},
                 "messages": [{"role": "user", "text": "какво остава?"}, {"role": "assistant", "text": "Остава тест."}]}
        with mock.patch.object(context, "t3_show", return_value=shown):
            out = context.t3_read(tid)
        self.assertIn("«Play»", out)
        self.assertIn("--- Person:\nкакво остава?", out)
        self.assertIn("--- Agent:\nОстава тест.", out)


@unittest.skipIf(sys.platform == "darwin", "KWin")
class KwinRetryTest(unittest.TestCase):
    def test_a_busy_kwin_is_asked_again(self):
        from airglide import kwin
        calls = []

        def once(js, timeout):
            calls.append(timeout)
            if len(calls) == 1:
                raise TimeoutError("KWin did not answer")
            return 42
        with mock.patch.object(kwin, "_run_once", side_effect=once):
            self.assertEqual(kwin.run("reply(42);", timeout=3.0), 42)
        self.assertEqual(calls, [3.0, 6.0])


class ExpandTest(unittest.TestCase):
    def test_links_go_back_into_their_paragraph(self):
        from airglide import atspi

        class Node:
            def __init__(self, text, kids=()):
                self.text, self.kids = text, list(kids)

            def getChildAtIndex(self, i):
                return self.kids[i]

            def queryText(self):
                return mock.Mock(getText=lambda a, b: self.text)
        p = Node("Виж ￼ и ￼.", [Node("правилата"), Node("цените")])
        self.assertEqual(atspi._expand(p, p.text), "Виж правилата и цените.")


if __name__ == "__main__":
    unittest.main()


class HandleTest(unittest.TestCase):
    """A request through the app: its level, being sent on towards the goal, its steps kept."""

    def make(self, replies):
        import threading
        from airglide.app import Airglide
        a = Airglide.__new__(Airglide)
        a.settings = mock.Mock(think_mode="auto", effective_backend=lambda: "subscription")
        a.started, a.ended, a.local_done, a.pending = set(), set(), {}, []
        a.req_level, a.deep_until, a.need_input = {}, 0.0, False
        a.req_log = {1: {"ask": [], "did": [], "reply": "", "t0": time.time()}}
        a.cancel, a.work_lock, a.bridge = threading.Event(), threading.Lock(), mock.Mock()
        a.cur_id = 1
        agent = mock.Mock(actions=["click_element(Save)"])
        a._agents = {"deep": agent, "quick": mock.Mock(actions=[])}
        a.asked = []

        def ask(text, level="quick"):
            a.asked.append((text, level))
            return replies.pop(0)
        a._ask_model = ask
        return a

    def test_goal_goes_deep_and_is_sent_on_until_done(self):
        a = self.make(["Попълних първата част.", "Попълних и втората.", "Всичко е попълнено. [DONE]"])
        out = a._handle(1, "typed", ["Продължи с попълването на Google Play докрай"])
        self.assertEqual(out, "Всичко е попълнено.")
        self.assertEqual([lv for _, lv in a.asked], ["deep", "deep", "deep"])
        self.assertTrue(a.asked[1][0].startswith("[continue]"))
        self.assertGreater(a.deep_until, time.time())

    def test_steps_from_the_worker_go_into_the_request(self):
        a = self.make([])
        a._trace_from_worker("think", "Първо отварям Play Console.")
        a._trace_from_worker("tool", "Отварям «play.google.com»")
        self.assertEqual([s["k"] for s in a.req_log[1]["steps"]], ["think", "tool"])
        self.assertEqual(a.bridge.trace.emit.call_count, 2)
