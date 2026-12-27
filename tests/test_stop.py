"""„Спри“: the work stops at once, the conversation stays."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from airglide import claude_code as cc
from airglide.config import Settings

ROOT = str(Path(__file__).resolve().parent.parent)
# Claude Code as far as these tests need it: answers "say …" at once, works for ever on anything else.
CLAUDE = """#!%s
import json, sys
def out(**k): print(json.dumps(k), flush=True)
n = 0
for line in sys.stdin:
    m = json.loads(line)
    if m["type"] == "control_request":
        if %r:
            out(type="control_response", response={"subtype": "success", "request_id": m["request_id"]})
            out(type="result", subtype="error_during_execution", is_error=True)
        continue
    n += 1
    text = m["message"]["content"].splitlines()[-1]
    if text.startswith("think"):
        continue            # it says that it has taken a message in only with its first words
    if not %r or n == 1:
        out(type="user", isReplay=True, message=m["message"])
    if text.startswith("all"):
        out(type="result", subtype="success", is_error=False, result=repr(m["message"]["content"]))
    elif text.startswith("tool"):
        out(type="assistant", message={"content": [
            {"type": "tool_use", "id": "a", "name": "mcp__airglide__open_app", "input": {"name": "Viber"}},
            {"type": "tool_use", "id": "b", "name": "mcp__airglide__type_text", "input": {"text": "Hi Ivan"}}]})
        out(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "a", "content": "ok"}]})
        out(type="assistant", message={"content": [{"type": "text", "text": "working"}]})
    elif text.startswith("say"):
        out(type="result", subtype="success", is_error=False, result=f"{n}: {text[4:]}")
    else:
        out(type="assistant", message={"content": [{"type": "text", "text": "working"}]})
"""


class InterruptTest(unittest.TestCase):
    def agent(self, listens=True, slow=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        exe = Path(tmp.name) / "claude"
        exe.write_text(CLAUDE % (sys.executable, listens, slow))
        exe.chmod(0o755)
        for p in (mock.patch.object(cc, "DATA_DIR", Path(tmp.name)), mock.patch.object(cc, "claude_path", lambda: str(exe)),
                  mock.patch.object(cc, "STOP_WAIT", 1.0), mock.patch.object(cc, "request_context", lambda *a, **k: "")):
            p.start()
            self.addCleanup(p.stop)
        a = cc.CodeAgent(Settings(), lambda: None, "deep")
        self.addCleanup(a.close)
        return a

    def stop_while_working(self, a, more=None, ask="work"):
        working = threading.Event()

        def status(t):
            if t == "working":
                working.set()
        out = []
        th = threading.Thread(target=lambda: out.append(a.run(ask, status)))
        th.start()
        self.assertTrue(working.wait(10))
        if more:
            self.assertTrue(a.send_more(more))
        t = time.time()
        a.stop()
        th.join(10)
        self.assertEqual(out, ["Спрях."])
        return time.time() - t

    def test_the_conversation_goes_on_after_it(self):
        a = self.agent()
        self.assertEqual(a.run("say hello", lambda t: None), "1: hello")
        pid = a.proc.pid
        self.assertLess(self.stop_while_working(a), 1.0)
        self.assertEqual(a.run("say again", lambda t: None), "3: again")       # it remembers: the third message
        self.assertEqual(a.proc.pid, pid)

    def test_the_conversation_stays_when_stopped_in_the_first_thought(self):
        a = self.agent()
        a.run("say hello", lambda t: None)
        pid = a.proc.pid
        out = []
        th = threading.Thread(target=lambda: out.append(a.run("think", lambda t: None)))
        th.start()
        time.sleep(.5)
        a.stop()
        th.join(5)
        self.assertEqual(out, ["Спрях."])
        self.assertEqual(a.run("say again", lambda t: None), "3: again")
        self.assertEqual(a.proc.pid, pid)

    def test_what_was_taken_back_is_said_to_be_so(self):
        a = self.agent()
        a.asked_as = 7
        self.assertNotIn("took back", a.run("all", lambda t: None))
        a.withdrawn, a.asked_as = 7, 8
        self.assertIn("took back", a.run("all", lambda t: None))
        a.asked_as = 9
        self.assertNotIn("took back", a.run("all", lambda t: None))     # once
        a.withdrawn, a.asked_as = 10, 11
        self.assertNotIn("took back", a.run("all", lambda t: None))     # it never got that one

    def test_a_step_that_was_stopped_may_have_been_done(self):
        """Claude Code tells the model that it was rejected; it would send the message once more."""
        a = self.agent()
        self.stop_while_working(a, ask="tool")
        told = a.run("all", lambda t: None)
        self.assertIn("in the middle of this step: Пиша «Hi Ivan»", told)
        self.assertNotIn("Viber", told)                  # that one came back
        self.assertNotIn("in the middle", a.run("all", lambda t: None))
        self.stop_while_working(a)                       # stopped in a thought
        self.assertNotIn("in the middle", a.run("all", lambda t: None))

    def test_stopped_before_it_began(self):
        a = self.agent()
        a.actions, a.called_off = ["click(#1)"], lambda: True
        self.assertEqual(a.run("say hello", lambda t: None), "Спрях.")
        self.assertEqual((a.proc, a.actions), (None, []))

    def test_one_that_does_not_stop_is_ended(self):
        a = self.agent(listens=False)
        a.run("say hello", lambda t: None)
        proc = a.proc
        self.assertLess(self.stop_while_working(a), 3.0)
        self.assertIsNotNone(proc.poll())
        self.assertEqual(a.run("say again", lambda t: None), "1: again")

    def test_words_it_has_not_read_do_not_start_it_again(self):
        a = self.agent(slow=True)
        a.warm()
        proc = a.proc
        self.stop_while_working(a, more="and send it")
        self.assertIsNotNone(proc.poll())


class ActionStopTest(unittest.TestCase):
    """Stopped while it was being prepared, an action does not happen."""

    def executor(self):
        from airglide.actions import Env, Executor
        no = lambda *a, **k: None  # noqa: E731
        self.vin = mock.Mock()
        return Executor(Env(vin=self.vin, desktop_w=100, desktop_h=100, status=no, confirm=no, point=no,
                            focus_target=lambda: {"id": "w", "app": "zen", "title": "x"}, target_info=no,
                            dictation=no, request_id=lambda: 1))

    def test_a_button_that_was_being_looked_for_is_not_pressed(self):
        from airglide import a11y, actions
        ex = self.executor()

        def find(*_):
            ex.cancel.set()
            return [mock.Mock(role="push button")]
        with mock.patch.multiple(a11y, available=lambda: True, find=find, press=mock.DEFAULT, focus=mock.DEFAULT) as m, \
                mock.patch.object(actions.kwin, "active_window", lambda: None), \
                mock.patch.object(actions.kwin, "activate") as activate:
            with self.assertRaises(actions.Cancelled):
                ex.do("click_element", {"name": "Изпрати"})
        m["press"].assert_not_called()
        activate.assert_not_called()
        self.vin.click.assert_not_called()

    def test_an_app_that_was_starting_does_not_come_to_the_front(self):
        from airglide import actions
        ex = self.executor()
        threading.Timer(.3, ex.cancel.set).start()
        with mock.patch.multiple(actions.desktop, find_window=lambda *a, **k: None, launch=mock.DEFAULT,
                                 names_protected=lambda n: False, find_app=lambda n: mock.Mock(name="Viber")), \
                mock.patch.object(actions.kwin, "activate") as activate:
            t = time.time()
            with self.assertRaises(actions.Cancelled):
                ex.do("open_app", {"name": "Viber"})
        self.assertLess(time.time() - t, 1.5)
        activate.assert_not_called()

    @unittest.skipIf(sys.platform == "darwin", "the Linux virtual keyboard")
    def test_a_repeated_key_ends_with_the_keys_up(self):
        from airglide import inputdev
        v = inputdev.VirtualInput.__new__(inputdev.VirtualInput)
        v.lock, stop, sent = threading.Lock(), threading.Event(), []

        def keys(codes, value):
            sent.append(value)
            if len(sent) == 5:
                stop.set()
        v._keys = keys
        v.press("BackSpace", 50, stop=stop)
        self.assertEqual(sent, [1, 0, 1, 0, 1, 0])
        stop.clear()
        sent.clear()
        threading.Timer(.1, stop.set).start()
        t = time.time()
        v.hold("Down", 20, stop=stop)
        self.assertLess(time.time() - t, 2)
        self.assertEqual(sent, [1, 0])


class YesTest(unittest.TestCase):
    def test_a_yes_is_good_for_one_request(self):
        """The tool server lives on between requests; what was allowed in one is asked again in the next."""
        from airglide import mcp_server as m
        seen, over = [], threading.Event()
        ex = mock.Mock(confirmed=False)
        ex._request.side_effect = [1, 1, 2]

        def do(name, args):
            seen.append(ex.confirmed)
            ex.confirmed = True
            if len(seen) == 3:
                over.set()
            return []
        ex.do = do

        def stdin():
            for i in range(3):
                yield json.dumps({"id": i, "method": "tools/call", "params": {"name": "key"}}) + "\n"
            over.wait(5)
        with mock.patch.object(m, "make_executor", lambda: ex), mock.patch.object(m.sys, "stdin", stdin()), \
                mock.patch.object(m.sys, "stdout", mock.Mock()):
            m.main()
        self.assertEqual(seen, [False, True, False])


class ToolStopTest(unittest.TestCase):
    """The tools' side: a tool that is running hears it."""
    SERVER = """
import sys
sys.path.insert(0, %r)
from airglide import mcp_server as m
from airglide.actions import Env, Executor
no = lambda *a, **k: None
m.make_executor = lambda: Executor(Env(vin=None, desktop_w=1, desktop_h=1, status=no, confirm=no, point=no,
                                       focus_target=no, target_info=no, dictation=no, request_id=no))
m.main()
""" % ROOT

    def setUp(self):
        self.p = subprocess.Popen([sys.executable, "-c", self.SERVER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True, bufsize=1, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
        self.addCleanup(self.p.stdout.close)
        self.addCleanup(self.p.wait)
        self.addCleanup(self.p.kill)
        self.ask(0, "ping")
        self.answer()

    def ask(self, mid, method, **params):
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": mid, "method": method, "params": params}) + "\n")

    def answer(self):
        return json.loads(self.p.stdout.readline())

    def wait_tool(self, mid, seconds=15):
        self.ask(mid, "tools/call", name="wait", arguments={"seconds": seconds})

    def cancel(self, mid):
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled",
                                       "params": {"requestId": mid}}) + "\n")

    def test_a_cancelled_call_stops_and_the_next_one_works(self):
        self.wait_tool(1)
        self.wait_tool(2)
        time.sleep(.5)
        t = time.time()
        self.cancel(2)                              # not begun yet: never begins
        self.cancel(1)
        r = self.answer()
        self.assertEqual((r["id"], r["result"]["isError"]), (1, True))
        self.assertLess(time.time() - t, 2)
        self.wait_tool(3, .1)
        r = self.answer()
        self.assertEqual((r["id"], r["result"]["isError"]), (3, False))

    def test_it_stops_when_claude_code_is_gone(self):
        self.wait_tool(1)
        time.sleep(.5)
        self.p.stdin.close()
        self.p.wait(3)


if __name__ == "__main__":
    unittest.main()
