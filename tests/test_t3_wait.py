import sys
import unittest
from unittest import mock

from airglide import context

TID = "11111111-2222-3333-4444-555555555555"


def state(status, active=None, latest="run:1", pending=0, messages=(), bg=()):
    return {"thread": {"title": "Build icons", "status": status, "activeRunId": active, "latestRunId": latest,
                       "pendingRequestCount": pending, "pendingBackgroundTasks": list(bg)},
            "messages": [{"role": r, "runId": run, "text": t} for r, run, t in messages]}


class Feed:
    def __init__(self, *states):
        self.states = list(states)

    def __call__(self, tid, messages=12):
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]


class T3WaitTest(unittest.TestCase):
    def setUp(self):
        context._sent.clear()
        p = mock.patch.object(context.time, "sleep")
        p.start()
        self.addCleanup(p.stop)

    def test_after_send_waits_for_the_new_run_and_returns_its_answer(self):
        context._sent[TID] = "run:1"
        feed = Feed(state("idle", latest="run:1", messages=[("assistant", "run:1", "old answer")]),  # not picked up yet
                    state("running", active="run:2", latest="run:2"),
                    state("completed", latest="run:2", messages=[("assistant", "run:1", "old answer"),
                                                                 ("user", "run:2", "make icons"),
                                                                 ("assistant", "run:2", "Done: icons in ~/out/icons")]))
        with mock.patch.object(context, "t3_show", feed):
            out = context.t3_wait(TID)
        self.assertIn("has finished", out)
        self.assertIn("Done: icons in ~/out/icons", out)
        self.assertNotIn("old answer", out)

    def test_new_thread_returns_when_its_first_run_is_done(self):
        context._sent[TID] = None
        feed = Feed(state("running", active="run:1", latest="run:1"),
                    state("completed", latest="run:1", messages=[("assistant", "run:1", "All set.")]))
        with mock.patch.object(context, "t3_show", feed):
            self.assertIn("All set.", context.t3_wait(TID))

    def test_agent_waiting_for_the_person(self):
        feed = Feed(state("running", active="run:1", pending=1, messages=[("assistant", "run:1", "Which project?")]))
        with mock.patch.object(context, "t3_show", feed):
            out = context.t3_wait(TID)
        self.assertIn("waiting for an answer", out)
        self.assertIn("Which project?", out)

    def test_stops_when_the_person_says_more_and_times_out(self):
        running = state("running", active="run:1")
        with mock.patch.object(context, "t3_show", Feed(running)):
            self.assertIn("Stopped waiting", context.t3_wait(TID, should_stop=lambda: True))
            with mock.patch.object(context.time, "time", side_effect=[0, 0, 5000, 5000]):
                self.assertIn("still working", context.t3_wait(TID, timeout=60))


if __name__ == "__main__":
    unittest.main()


class T3OpenTest(unittest.TestCase):
    def test_web_link_becomes_app_link(self):
        self.assertEqual(context.app_link("https://app.t3.codes/threads/4d25b401-af1f/c7644f8e-2a4b"),
                         "t3code://threads/4d25b401-af1f/c7644f8e-2a4b")
        self.assertIsNone(context.app_link("https://example.com/threads/a/b"))

    @unittest.skipIf(sys.platform == "darwin", "xdg-open on Linux")
    def test_open_runs_the_app_link(self):
        th = {"thread": {"title": "Build icons",
                         "link": f"https://app.t3.codes/threads/env1/{TID}"}}
        with mock.patch.object(context, "t3_show", return_value=th), \
                mock.patch.object(context.subprocess, "Popen") as popen:
            self.assertEqual(context.t3_open(TID), "Build icons")
        self.assertEqual(popen.call_args[0][0], ["xdg-open", f"t3code://threads/env1/{TID}"])
