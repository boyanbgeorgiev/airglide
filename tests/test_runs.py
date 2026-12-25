"""Runs: tasks handed to Airglide by other agents (`airglide run`), their reports and follow-ups."""
import contextlib
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from airglide import runs


class RunsDir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        p = mock.patch.object(runs, "RUNS", Path(self.tmp.name) / "runs")
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)


class FilesTest(RunsDir):
    def test_a_run_hands_over_the_task_and_context(self):
        with mock.patch.dict("os.environ", {"T3CODE_THREAD_ID": "c7644f8e-2a4b-4440-96ee-102b46b4664d"}):
            r = runs.new_run("Check the Play Console release", "Build 42 was uploaded.")
        self.assertEqual(r["status"], "queued")
        self.assertEqual(r["root"], r["id"])
        self.assertEqual(r["requester"]["t3_thread"], "c7644f8e-2a4b-4440-96ee-102b46b4664d")
        task = (runs.folder(r["id"]) / "task.md").read_text()
        self.assertIn("Build 42 was uploaded.", task)
        p = runs.prompt(r, continued=False)
        self.assertIn("Task from the agent in T3 Code thread c7644f8e", p)
        self.assertIn("do not t3_send to it", p)
        self.assertIn("<context>\nBuild 42 was uploaded.\n</context>", p)
        self.assertTrue(p.rstrip().endswith("Check the Play Console release"))

    def test_report_has_the_result_steps_and_how_to_continue(self):
        r = runs.new_run("Read the warning", requester={"t3_thread": "", "cwd": "/x", "agent": "codex"})
        steps = [{"k": "think", "text": "Отварям конзолата."}, {"k": "tool", "text": "Натискам «Warnings»"},
                 {"k": "result", "text": "read_text: Policy warning: target API 35 required\n- line two"}]
        runs.finish(r["id"], "done", "Предупреждението: target API 35.", steps, ["click(Warnings)"], "", 12.3)
        rep = (runs.folder(r["id"]) / "report.md").read_text()
        self.assertIn("Status: **done**", rep)
        self.assertIn("Предупреждението: target API 35.", rep)
        self.assertIn("- • Натискам «Warnings»", rep)
        self.assertIn("   - line two", rep)
        self.assertIn(f"airglide run --continue {r['id']}", rep)
        self.assertEqual(runs.load(r["id"])["steps"], 3)

    def test_outcome(self):
        self.assertEqual(runs.outcome("Готово. [DONE]", False), "done")
        self.assertEqual(runs.outcome("Кой акаунт? [NEED_INPUT]", False), "need_input")
        self.assertEqual(runs.outcome("Claude Code спря неочаквано.", False), "failed")
        self.assertEqual(runs.outcome("Отворих страницата.", False), "unfinished")
        self.assertEqual(runs.outcome("Готово. [DONE]", True), "stopped")

    def test_follow_up_shares_the_root_and_gets_the_earlier_report_in_a_new_instance(self):
        first = runs.new_run("Open the console", requester={})
        runs.finish(first["id"], "done", "Отворих я; има едно предупреждение.")
        second = runs.new_run("Copy the warning", parent=first["id"], requester={})
        self.assertEqual(second["root"], first["id"])
        self.assertIn("continuing run", runs.prompt(second, continued=True))
        fresh = runs.prompt(second, continued=False)
        self.assertIn("<earlier-report>", fresh)
        self.assertIn("има едно предупреждение", fresh)
        with self.assertRaises(SystemExit):
            runs.new_run("x", parent="nope", requester={})

    def test_unseen_reads_each_folder_once(self):
        a = runs.new_run("a", requester={})
        b = runs.new_run("b", requester={})
        runs.finish(b["id"], "done", "ok")
        seen = set()
        self.assertEqual([r["id"] for r in runs.unseen(seen)], [a["id"]])
        self.assertEqual(list(runs.unseen(seen)), [])
        self.assertEqual(seen, {a["id"], b["id"]})


class CommandTest(RunsDir):
    def fake_app(self, answer="Видях го. [DONE]", status="done"):
        """Plays the app: takes the queued run and finishes it."""
        def work():
            for _ in range(100):
                for r in list(runs.unseen(set())):
                    runs.update(r["id"], status="running")
                    runs.finish(r["id"], status, answer.replace(" [DONE]", ""),
                                [{"k": "tool", "text": "Гледам екрана"}])
                    return
                time.sleep(0.05)
        threading.Thread(target=work, daemon=True).start()

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(runs, "wake_app", return_value=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = runs.cli(argv)
        return code, out.getvalue()

    def test_run_waits_and_prints_the_report(self):
        self.fake_app()
        code, out = self.run_cli(["run", "Look at the screen", "--context", "nothing special", "--timeout", "10"])
        self.assertEqual(code, 0)
        self.assertIn("## Result", out)
        self.assertIn("Видях го.", out)
        self.assertIn("- • Гледам екрана", out)

    def test_need_input_exit_code(self):
        self.fake_app("Кой профил?", "need_input")
        code, out = self.run_cli(["run", "Log in", "--timeout", "10"])
        self.assertEqual(code, 2)
        self.assertIn("needs input", out)

    def test_still_running_says_how_to_wait(self):
        code, out = self.run_cli(["run", "Slow thing", "--timeout", "0"])
        self.assertEqual(code, 3)
        self.assertIn("airglide runs wait", out)

    def test_no_wait_prints_the_id(self):
        code, out = self.run_cli(["run", "Later", "--no-wait"])
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), runs.ids()[-1])

    def test_stop_marks_the_file(self):
        r = runs.new_run("x", requester={})
        with mock.patch.object(runs, "app_running", return_value=False), \
                mock.patch.object(runs, "wait", return_value={"status": "queued"}), \
                contextlib.redirect_stdout(io.StringIO()):
            runs.cli(["runs", "stop", r["id"][-4:]])
        self.assertTrue(runs.stop_requested(r["id"]))

    def test_clean_env_drops_the_agents_variables(self):
        with mock.patch.dict("os.environ", {"LD_LIBRARY_PATH": "/tmp/.mount_T3/usr/lib", "CLAUDECODE": "1",
                                            "CLAUDE_CODE_SESSION_ID": "x", "T3CODE_THREAD_ID": "y",
                                            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus"}):
            env = runs._clean_env()
        self.assertNotIn("LD_LIBRARY_PATH", env)
        self.assertNotIn("CLAUDECODE", env)
        self.assertNotIn("CLAUDE_CODE_SESSION_ID", env)
        self.assertNotIn("T3CODE_THREAD_ID", env)
        self.assertIn("DBUS_SESSION_BUS_ADDRESS", env)


class AppRunTest(RunsDir):
    """The app's side: a run goes into the queue, to an instance of its own, and gets a report."""

    def make(self, replies):
        from airglide.app import Airglide
        a = Airglide.__new__(Airglide)
        a.settings = mock.Mock(think_mode="auto", effective_backend=lambda: "subscription")
        a.started, a.ended, a.local_done, a.pending = set(), set(), {}, []
        a.req_level, a.req_log, a.run_of, a.runs_seen = {}, {}, {}, set()
        a.cancel, a.work_lock, a.bridge = threading.Event(), threading.Lock(), mock.Mock()
        a.seq, a.working, a.rec_id, a.cur_id, a.voice = 0, True, None, None, False
        a.bar = mock.Mock(listening=False)
        a._agents = {}
        a.asked = []

        def ask(text, level="quick"):
            a.asked.append((text, level))
            a._agents.setdefault(level, mock.Mock(actions=["click(Save)"], proc=None, effort=lambda: "high",
                                                  last_used=time.time()))
            return replies.pop(0)
        a._ask_model = ask
        return a

    def test_run_goes_to_its_own_instance_and_is_reported(self):
        a = self.make(["Отворих.", "Копирах текста: «API 35». [DONE]"])
        r = runs.new_run("Copy the warning", requester={"t3_thread": "", "cwd": "/w", "agent": "x"})
        a.check_runs()   # the worker is busy (working=True): it only queues
        self.assertEqual(a.pending[0]["kind"], "run")
        d = a.pending[0]["id"]
        self.assertEqual(a.req_level[d], "run:" + r["id"])
        self.assertEqual(runs.load(r["id"])["position"], 1)
        a.pending.clear()
        a.cur_id = d
        with mock.patch("airglide.app.desktop.capture", side_effect=RuntimeError("no screen")):
            out = a._handle(d, "run", [r["id"]])
        self.assertEqual(out, "🤖 Копирах текста: «API 35».")
        self.assertEqual([lv for _, lv in a.asked], ["run:" + r["id"]] * 2)
        self.assertTrue(a.asked[0][0].startswith("[Task from another program"))
        self.assertTrue(a.asked[1][0].startswith("[continue]"))
        done = runs.load(r["id"])
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["effort"], "high")
        self.assertNotIn(d, a.run_of)
        self.assertIn("«API 35»", (runs.folder(r["id"]) / "report.md").read_text())

    def test_follow_up_reuses_the_live_instance(self):
        a = self.make(["Готово. [DONE]"])
        first = runs.new_run("Open it", requester={})
        runs.finish(first["id"], "done", "ok")
        second = runs.new_run("Now copy it", parent=first["id"], requester={})
        a._agents["run:" + first["id"]] = mock.Mock(actions=[], proc=mock.Mock(poll=lambda: None),
                                                    effort=lambda: "high", last_used=time.time())
        a.check_runs()
        d = a.pending[0]["id"]
        self.assertEqual(a.req_level[d], "run:" + first["id"])
        a.pending.clear()
        a.cur_id = d
        with mock.patch("airglide.app.desktop.capture", side_effect=RuntimeError):
            a._handle(d, "run", [second["id"]])
        self.assertIn("continuing run", a.asked[0][0])
        self.assertTrue(runs.load(second["id"])["same_instance"])

    def test_stop_before_it_starts(self):
        a = self.make([])
        r = runs.new_run("x", requester={})
        a.check_runs()
        (runs.folder(r["id"]) / "stop").touch()
        a.check_runs()
        self.assertEqual(a.pending, [])
        self.assertEqual(runs.load(r["id"])["status"], "stopped")

    def test_a_run_left_running_by_a_gone_app_fails(self):
        a = self.make([])
        r = runs.new_run("x", requester={})
        runs.update(r["id"], status="running")
        a.check_runs()
        self.assertEqual(runs.load(r["id"])["status"], "failed")


if __name__ == "__main__":
    unittest.main()
