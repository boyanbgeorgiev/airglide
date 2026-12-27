"""T3 Code's threads read from its database: the person's own ones, in milliseconds."""
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from airglide import context

A, B, C = (f"{n * 8}-2222-3333-4444-555555555555" for n in "abc")


def ago(minutes: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


class T3Db(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / "userdata").mkdir()
        (home / "userdata" / "environment-id").write_text("env1\n")
        self.db = sqlite3.connect(home / "userdata" / "statev2.sqlite")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            create table projection_projects (project_id, title, workspace_root, deleted_at, archived_at);
            create table orchestration_v2_projection_threads (thread_id, project_id, title, updated_at, archived_at,
                deleted_at, payload_json);
            create table orchestration_v2_projection_runs (run_id, thread_id, ordinal, status, requested_at,
                payload_json);
            create table orchestration_v2_projection_turn_items (thread_id, run_id, type, status, payload_json);
            create table orchestration_v2_projection_messages (message_id, thread_id, run_id, role, created_at, payload_json);
            create table orchestration_v2_projection_runtime_requests (thread_id, status, resolved_at);
            create table orchestration_v2_projection_provider_threads (thread_id, updated_at, payload_json);
            insert into projection_projects values ('p1', 'MarcR', '/tmp/marcr', null, null),
                                                   ('p2', 'OffLoad', '/tmp/offload', null, null);""")
        self.thread(A, "p1", "Course assignments", 600)
        self.thread(B, "p2", "Backend progress", 1)
        for i in range(30):                           # helpers of the agent in B, all newer than A
            self.thread(f"thread:subagent:{i}", "p2", f"review:service {i}", 2, "subagent")
        self.cli = mock.Mock(side_effect=RuntimeError("the t3 command was asked"))
        for p in (mock.patch.object(context, "T3_HOME", home), mock.patch.object(context, "_used", {}),
                  mock.patch.object(context, "T3_DB", home / "userdata" / "statev2.sqlite"),
                  mock.patch.object(context, "_show_cli", self.cli)):
            p.start()
            self.addCleanup(p.stop)

    def thread(self, tid, project, title, minutes, kind=None):
        self.db.execute("insert into orchestration_v2_projection_threads values (?, ?, ?, ?, null, null, ?)",
                        (tid, project, title, ago(minutes), json.dumps({"lineage": {"relationshipToParent": kind}})))
        self.db.commit()

    def run_(self, tid, n, status, **more):
        self.db.execute("insert into orchestration_v2_projection_runs values (?, ?, ?, ?, ?, ?)",
                        (f"{tid}:{n}", tid, n, status, ago(100 - n), json.dumps(more)))
        self.db.commit()

    def item(self, tid, n, kind, status, native, **more):
        self.db.execute("insert into orchestration_v2_projection_turn_items values (?, ?, ?, ?, ?)",
                        (tid, f"{tid}:{n}", kind, status, json.dumps({"nativeItemRef": {"nativeId": native}, **more})))
        self.db.commit()

    def message(self, tid, n, role, text, minutes, by="user", source="web"):
        self.db.execute("insert into orchestration_v2_projection_messages values (?, ?, ?, ?, ?, ?)",
                        (f"m{minutes}", tid, n and f"{tid}:{n}", role, ago(minutes),
                         json.dumps({"text": text, "createdBy": by, "creationSource": source})))
        self.db.commit()

    def test_threads_of_helpers_are_left_out(self):
        self.message(A, 1, "user", "реши и\nпетте задачи", 601)
        self.message(A, 1, "user", "A background task has ended", 600.5, "agent", "provider")
        got = context.t3_threads()
        self.assertEqual([t["title"] for t in got], ["Backend progress", "Course assignments"])
        self.assertEqual(got[1]["asked"], "реши и петте задачи")

    def test_a_fork_is_theirs(self):
        self.thread(C, "p1", "Another way", 3, "fork")
        self.assertIn("Another way", [t["title"] for t in context.t3_threads()])

    def test_the_list_says_what_each_is_about(self):
        self.message(A, 1, "user", "реши петте задачи", 601)
        context._used[A] = 1.0
        text = context.snapshot(None)
        line = next(x for x in text.splitlines() if "Course assignments" in x)
        self.assertIn("in MarcR", line)
        self.assertIn("used it in this conversation", line)
        self.assertIn("реши петте задачи", line)

    def test_found_by_title_id_and_project(self):
        for ref in ("Course assignments", "assign", A[:8], "marcr"):
            self.assertEqual(context._resolve_thread(ref)[0], A, ref)
        self.assertEqual(context._resolve_thread(A), (A, "Course assignments"))
        self.assertIn(A, context._used)

    def test_state_and_messages(self):
        self.run_(A, 1, "completed")
        self.run_(A, 2, "completed")
        self.message(A, 1, "user", "first", 50)
        self.message(A, 2, "user", "second, written while it worked", 45)
        self.message(A, 1, "assistant", "answer 1", 40)
        self.message(A, 1, "user", "note from the program", 39, "agent", "server")
        self.message(A, 2, "assistant", "answer 2", 30)
        d = context.t3_show(A, 3)
        self.assertEqual((d["thread"]["status"], d["thread"]["latestRunId"], d["thread"]["activeRunId"]),
                         ("completed", A + ":2", None))
        self.assertEqual([m["text"] for m in d["messages"]], ["answer 1", "second, written while it worked", "answer 2"])
        self.assertEqual(d["thread"]["link"], f"https://app.t3.codes/threads/env1/{A}")
        self.cli.assert_not_called()

    def test_working_waiting_and_queued(self):
        self.run_(A, 1, "running")
        self.run_(A, 2, "queued")
        th = context.t3_show(A, 0)["thread"]
        self.assertEqual((th["status"], th["activeRunId"], th["latestRunId"]), ("running", A + ":1", A + ":2"))
        self.assertEqual(th["pendingRequestCount"], 0)
        self.db.execute("insert into orchestration_v2_projection_runtime_requests values (?, 'pending', null)", (A,))
        self.db.execute("insert into orchestration_v2_projection_provider_threads values (?, ?, ?)",
                        (A, ago(1), json.dumps({"pendingBackgroundTasks": [{"taskId": "x"}]})))
        self.db.commit()
        th = context.t3_show(A, 0)["thread"]
        self.assertEqual((th["pendingRequestCount"], len(th["pendingBackgroundTasks"])), (1, 1))

    def test_a_held_message_is_not_work(self):
        self.run_(A, 1, "interrupted")
        self.run_(A, 2, "queued", queueHeld=True)
        self.run_(A, 3, "completed")
        self.message(A, 3, "assistant", "the answer", 30)
        th = context.t3_show(A, 0)["thread"]
        self.assertEqual((th["status"], th["activeRunId"], th["latestRunId"], th["heldRunId"]),
                         ("completed", None, A + ":3", A + ":2"))
        with mock.patch.object(context, "_sent", {A: A + ":1"}):
            text = context.t3_wait(A, timeout=0)
        self.assertIn("has finished", text)
        self.assertIn("the answer", text)
        self.assertIn("held in its queue", context.t3_read(A))

    def test_waiting_for_a_held_message_ends_at_once(self):
        self.run_(A, 1, "interrupted")
        self.message(A, 1, "assistant", "half an old answer", 30)
        self.run_(A, 2, "queued", queueHeld=True)
        clock = iter(range(0, 1000, 4))
        with mock.patch.object(context, "_sent", {A: A + ":1"}), mock.patch.object(context.time, "sleep"), \
                mock.patch.object(context.time, "time", lambda: next(clock)):
            text = context.t3_wait(A)
        self.assertIn("held in its queue", text)
        self.assertNotIn("half an old answer", text)

    def test_helpers_still_at_work_after_the_answer(self):
        self.run_(A, 1, "completed")
        self.message(A, 1, "assistant", "I started a reviewer", 30)
        self.item(A, 1, "subagent", "completed", "done")
        self.item(A, 1, "dynamic_tool", "running", "server", input={"persistent": True})
        self.assertEqual(context.t3_show(A, 0)["thread"]["status"], "completed")
        self.item(A, 1, "subagent", "running", "w1")
        th = context.t3_show(A, 0)["thread"]
        self.assertEqual((th["status"], len(th["pendingBackgroundTasks"])), ("waiting", 1))
        self.assertIn("1 background task(s)", context.t3_wait(A, timeout=0))
        self.db.execute("insert into orchestration_v2_projection_provider_threads values (?, ?, ?)",
                        (A, ago(1), json.dumps({"pendingBackgroundTasks": [{"taskId": "w1", "kind": "subagent"}]})))
        self.db.commit()
        self.assertEqual(len(context.t3_show(A, 0)["thread"]["pendingBackgroundTasks"]), 1)     # the same one

    def test_a_project_with_several_threads_is_not_a_choice(self):
        self.thread(C, "p1", "Another topic", 3)
        with self.assertRaises(RuntimeError) as e:
            context._resolve_thread("MarcR")
        self.assertIn("Another topic", str(e.exception))
        self.assertIn(A[-8:], str(e.exception))
        self.assertNotIn("review:service", str(e.exception))

    def test_an_open_helper_and_imported_threads_are_found(self):
        wins = [{"app": "t3code", "title": "OffLoad / review:service 7"}]
        self.assertEqual(context.t3_current(wins)["id"], "thread:subagent:7")
        self.assertEqual(context._resolve_thread("thread:subagent:7"), ("thread:subagent:7", "review:service 7"))
        self.message("thread:subagent:7", None, "user", "review the service", 5, "agent", "provider")
        self.assertIn("review the service", context.t3_read("thread:subagent:7"))
        imported = f"import:claudeAgent:{C}"
        self.thread(imported, "p1", "From Claude Code", 60000)
        for ref in (imported, C, f"(id {imported})"):
            self.assertEqual(context._resolve_thread(ref), (imported, "From Claude Code"), ref)

    def test_a_new_conversation_has_used_no_thread(self):
        from airglide.agent import Agent
        context._resolve_thread(A)
        a = Agent.__new__(Agent)
        a.ex = mock.Mock()
        a.reset()
        self.assertEqual(context._used, {})

    def test_a_taken_back_run_is_not_the_latest(self):
        self.run_(A, 1, "completed")
        self.run_(A, 2, "rolled_back")
        self.assertEqual(context.t3_show(A, 0)["thread"]["latestRunId"], A + ":1")

    def test_the_command_is_asked_when_the_database_changed(self):
        self.db.execute("drop table orchestration_v2_projection_runs")
        self.db.commit()
        self.cli.side_effect, self.cli.return_value = None, {"thread": {"title": "from the command"}, "messages": []}
        self.assertEqual(context.t3_show(A)["thread"]["title"], "from the command")
        self.assertEqual(context.t3_show(C)["thread"]["title"], "from the command")      # not in the database

    def test_opening_needs_no_command(self):
        with mock.patch.object(context.subprocess, "Popen") as popen:
            self.assertEqual(context.t3_open("Course assignments"), "Course assignments")
        self.assertEqual(popen.call_args[0][0][1], f"t3code://threads/env1/{A}")


if __name__ == "__main__":
    unittest.main()
