import unittest
from unittest import mock

from airglide import actions, desktop, kwin
from airglide.actions import Env, Executor, ToolError

ZEN = {"id": "zen", "app": "zen", "desktopFile": "zen", "title": "Gmail — Zen Browser",
       "x": 0, "y": 0, "w": 1920, "h": 1080}


def state(active=True, phrases=1, quiet=0.0, recognising=False, unread=False, hold=False):
    return {"active": active, "phrases": phrases, "quiet": quiet, "recognising": recognising,
            "unread": unread, "pause": 6.0, "hold": hold}


class Seq:
    """Dictation states, one per poll; the last one repeats."""
    def __init__(self, *states):
        self.states, self.polls = list(states), 0

    def __call__(self):
        self.polls += 1
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]


def executor(dictation):
    env = Env(vin=mock.Mock(), desktop_w=1920, desktop_h=1080, status=lambda t: None,
              confirm=lambda q: True, point=lambda *a: None, focus_target=lambda: ZEN,
              target_info=lambda: ZEN, dictation=dictation)
    return Executor(env, confirm_risky=False)


class SendWaitTest(unittest.TestCase):
    def setUp(self):
        p = [mock.patch.object(actions.time, "sleep"),
             mock.patch.multiple(kwin, windows=lambda: [ZEN], active_window=lambda: ZEN,
                                 activate=lambda i: True),
             mock.patch.object(desktop, "paste_text")]
        for x in p:
            x.start()
            self.addCleanup(x.stop)

    def test_t3_send_waits_for_pause_then_sends(self):
        seq = Seq(state(quiet=1), state(quiet=3, recognising=True), state(quiet=7))
        with mock.patch("airglide.context.t3_send", return_value="Sent.") as send:
            out = executor(seq).do("t3_send", {"thread": "x", "message": "т.4 …"})
        self.assertEqual(out, [("text", "Sent.")])
        self.assertGreaterEqual(seq.polls, 3)
        send.assert_called_once()

    def test_t3_send_refused_when_more_was_said(self):
        seq = Seq(state(phrases=3, quiet=1), state(phrases=4, quiet=0.5), state(phrases=4, quiet=8))
        with mock.patch("airglide.context.t3_send") as send, self.assertRaises(ToolError) as e:
            executor(seq).do("t3_send", {"thread": "x", "message": "половината"})
        send.assert_not_called()
        self.assertIn("said more", str(e.exception))

    def test_mic_off_with_unread_last_piece_is_refused(self):
        seq = Seq(state(active=False, unread=True))
        with mock.patch("airglide.context.t3_start", return_value="Started.") as start, \
                self.assertRaises(ToolError):
            executor(seq).do("t3_start_task", {"project": "p", "message": "m"})
        start.assert_not_called()

    def test_no_dictation_sends_at_once(self):
        with mock.patch("airglide.context.t3_send", return_value="Sent."):
            self.assertEqual(executor(lambda: None).do("t3_send", {"thread": "x", "message": "m"}),
                             [("text", "Sent.")])

    def test_actions_never_wait_for_the_dictation(self):
        # "act while I talk": one look at the state per action, no waiting
        seq = Seq(state(quiet=0))
        ex = executor(seq)
        ex.do("type_text", {"text": "времето в София"})
        ex.do("key", {"combo": "Return"})
        self.assertEqual(seq.polls, 2)
        self.assertEqual(ex.env.vin.press.call_args.args, ("Return", 1))

    def test_act_when_i_stop_holds_actions_until_the_mic_is_off(self):
        seq = Seq(state(hold=True), state(hold=True), state(active=False, hold=True))
        ex = executor(seq)
        ex.do("key", {"combo": "Return"})
        self.assertGreaterEqual(seq.polls, 3)
        self.assertEqual(ex.env.vin.press.call_args.args, ("Return", 1))

    def test_held_action_is_dropped_when_they_said_more(self):
        seq = Seq(state(hold=True), state(active=False, unread=True, hold=True))
        ex = executor(seq)
        with self.assertRaises(ToolError) as e:
            ex.do("key", {"combo": "Return"})
        self.assertIn("said more", str(e.exception))
        ex.env.vin.press.assert_not_called()

    def test_screenshots_are_not_held(self):
        seq = Seq(state(hold=True))
        ex = executor(seq)
        with mock.patch.object(desktop, "screenshot", return_value=mock.Mock(jpeg=b"x", width=1, height=1)):
            ex.do("screenshot", {})
        self.assertEqual(seq.polls, 0)

    def test_wait_tool_reports(self):
        out = executor(Seq(state(quiet=0), state(active=False)))
        self.assertIn("finished", out.do("wait_until_done_speaking", {})[0][1])


if __name__ == "__main__":
    unittest.main()
