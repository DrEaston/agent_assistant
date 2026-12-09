"""Follow-ups in a chat continue the same work: one branch, one pull request (docs/build_followups_plan.md, part 2)."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.chat import builds as chat_builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class FollowUpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "work.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.chat_id = self.chats.create()["id"]
        self.dispatched, self.states = [], {}
        self.builds = chat_builds.Builds(self.db, self.chats, dispatch=self.dispatched.append,
                                         pr_state=lambda work: self.states.get(work["pull_request"], "open"))

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def finish(self, build, number=120, branch="chat-1-darker", notes="Made the list darker."):
        self.builds.update(build["id"], reply="Done.", pull_request=number, branch=branch, notes=notes)

    def test_first_build_has_nothing_to_continue_then_a_follow_up_does(self):
        first = self.builds.start(self.chat_id, "make the list darker")
        self.assertIsNone(self.builds.for_run(first["id"]).get("work"))
        self.finish(first)
        second = self.builds.start(self.chat_id, "now the headings too")
        work = self.builds.for_run(second["id"])["work"]
        self.assertEqual((work["branch"], work["pull_request"], work["continue"]), ("chat-1-darker", 120, True))
        self.assertEqual(work["notes"], "Made the list darker.")
        self.finish(second, notes="Headings done.")
        third = self.builds.start(self.chat_id, "and the footer")
        self.assertEqual(self.builds.for_run(third["id"])["work"]["notes"], "Headings done.")
        self.assertEqual(self.builds._row(second["id"])["work_id"], self.builds._row(third["id"])["work_id"])

    def test_merged_work_starts_new_work_but_remembers_what_it_was(self):
        self.finish(self.builds.start(self.chat_id, "make the list darker"))
        self.states[120] = "merged"
        run = self.builds.for_run(self.builds.start(self.chat_id, "now make it lighter")["id"])
        self.assertNotIn("work", run)
        self.assertEqual((run["last_work"]["pull_request"], run["last_work"]["notes"]), (120, "Made the list darker."))

    def test_start_fresh_and_a_named_pull_request(self):
        self.finish(self.builds.start(self.chat_id, "one"), number=120, branch="chat-1-a")
        # A reply with no branch can't be continued, and a second piece of work can exist alongside.
        self.builds.start(self.chat_id, "start fresh: something else")  # fresh: new work
        self.finish({"id": 2}, number=121, branch="chat-2-b", notes="b")
        newest = self.builds.start(self.chat_id, "tweak it")
        self.assertEqual(self.builds.for_run(newest["id"])["work"]["pull_request"], 121)
        named = self.builds.start(self.chat_id, "on 120, tweak it")
        self.assertEqual(self.builds.for_run(named["id"])["work"]["pull_request"], 120)
        fresh = self.builds.start(self.chat_id, "new pull request please")
        self.assertNotIn("work", self.builds.for_run(fresh["id"]))

    def test_a_bad_branch_name_is_not_kept_and_a_failed_run_changes_nothing(self):
        first = self.builds.start(self.chat_id, "x")
        self.builds.update(first["id"], status="failed", reply="Didn't finish.", pull_request=5, branch="a", notes="n")
        self.assertIsNone(self.builds.for_run(self.builds.start(self.chat_id, "y")["id"]).get("work"))
        second = self.builds.start(self.chat_id, "z")
        self.builds.update(second["id"], reply="ok", pull_request=7, branch="x; rm -rf /")
        work = self.builds.for_run(self.builds.start(self.chat_id, "w")["id"])["work"]
        self.assertEqual((work["branch"], work["pull_request"]), ("", 7))

    def test_project_origin_uses_the_same_entry_point(self):
        self.assertEqual(self.builds.continue_work("project", 9, "answer"), (None, None))


if __name__ == "__main__":
    unittest.main()


class ProgressLineTests(FollowUpTests):
    test_first_build_has_nothing_to_continue_then_a_follow_up_does = None
    test_merged_work_starts_new_work_but_remembers_what_it_was = None
    test_start_fresh_and_a_named_pull_request = None
    def test_lines_are_saved_capped_and_rate_limited(self):
        build = self.builds.start(self.chat_id, "make the list darker")
        self.assertTrue(self.builds.update(build["id"], progress="Plan: darker list page.")["status"])
        self.assertFalse(self.builds.add_progress(build["id"], "too soon"))
        with mock.patch("core.chat.builds.time.time", side_effect=lambda n=[__import__("time").time()]: n.__setitem__(0, n[0] + 10) or n[0]):
            for i in range(40):
                self.builds.add_progress(build["id"], f"line {i}")
        import json
        lines = json.loads(self.builds._row(build["id"])["progress"])
        self.assertEqual(len(lines), 30)
        self.assertEqual(self.builds.running(1)[0]["progress"], self.builds._row(build["id"])["progress"])

    def test_nothing_is_added_after_the_reply(self):
        build = self.builds.start(self.chat_id, "x")
        self.finish(build)
        self.builds.update(build["id"], progress="late")
        self.assertEqual(self.builds._row(build["id"])["progress"] or "", "")


class AskAndProgressTests(FollowUpTests):
    def test_progress_lines_are_listed_and_a_question_waits_for_his_answer(self):
        build = self.builds.start(self.chat_id, "make the list darker")
        self.builds._set(build["id"], status="working")
        self.builds.add_progress(build["id"], "Plan: darken the list page.")
        self.assertEqual([l["line"] for l in self.builds.progress_lines(self.builds._row(build["id"]))],
                         ["Plan: darken the list page."])
        self.assertIsNone(self.builds.waiting(self.chat_id))
        self.assertTrue(self.builds.ask(build["id"], "Just the background?", ["Yes", "Headings too"]))
        self.assertEqual(self.builds.waiting(self.chat_id)["id"], build["id"])
        self.assertIsNone(self.builds.answer_for(build["id"]))
        self.builds.answer(build["id"], "Headings too")
        self.assertEqual(self.builds.answer_for(build["id"]), "Headings too")
        self.assertIsNone(self.builds.waiting(self.chat_id))
        last = self.chats.messages(self.chat_id)[-1]
        self.assertEqual(last["actions"][0]["options"], ["Yes", "Headings too"])

    def test_the_reply_carries_the_progress_lines_to_fold_under_it(self):
        build = self.builds.start(self.chat_id, "make the list darker")
        self.builds._set(build["id"], status="working")
        self.builds.add_progress(build["id"], "Plan: darken the list page.")
        self.builds.update(build["id"], reply="Done.")
        action = self.chats.messages(self.chat_id)[-1]["actions"][0]
        self.assertEqual(action["lines"], ["Plan: darken the list page."])

    def test_only_a_running_build_can_ask(self):
        build = self.builds.start(self.chat_id, "x")
        self.builds.update(build["id"], reply="Done.")
        self.assertFalse(self.builds.ask(build["id"], "Still there?"))


class StaleStopTests(FollowUpTests):
    def test_stale_build_is_listed_and_stops_without_cancelling(self):
        import time
        b = self.builds.start(self.chat_id, "do a thing")
        self.builds._set(b["id"], status="working", run_url="https://github.com/x/y/actions/runs/5")
        self.builds._conn().execute("UPDATE dieter_chat_builds SET created_at = ?, updated_at = ? WHERE id = ?",
                                    (time.time() - chat_builds.STALE_SECONDS - 60,
                                     time.time() - chat_builds.STALE_SECONDS - 60, b["id"]))
        self.db._commit()
        self.assertEqual(self.builds.active(self.chat_id), [])
        self.assertEqual(self.builds.stale(self.chat_id), [b["id"]])
        cancelled = []
        self.builds.cancel = lambda *a: cancelled.append(a)
        row, say = self.builds.stop(b["id"])
        self.assertEqual(row["status"], "stopped")
        self.assertEqual(cancelled, [])
        self.assertEqual(self.builds.stale(self.chat_id), [])

    def test_unresponsive_build_is_stopped_after_ten_minutes(self):
        import time
        b = self.builds.start(self.chat_id, "do a thing")
        self.builds._set(b["id"], status="working")
        self.builds._conn().execute("UPDATE dieter_chat_builds SET updated_at = ? WHERE id = ?",
                                    (time.time() - chat_builds.STALE_SECONDS - 1, b["id"]))
        self.db._commit()
        self.assertEqual(self.builds.stop_unresponsive(1), [b["id"]])
        self.assertEqual(self.builds._row(b["id"])["status"], "stopped")

    def test_old_build_with_a_recent_heartbeat_stays_active(self):
        import time
        b = self.builds.start(self.chat_id, "do a long thing")
        self.builds._set(b["id"], status="working")
        self.builds._conn().execute("UPDATE dieter_chat_builds SET created_at = ? WHERE id = ?",
                                    (time.time() - chat_builds.STALE_SECONDS - 60, b["id"]))
        self.db._commit()
        self.assertEqual([row["id"] for row in self.builds.active(self.chat_id)], [b["id"]])
        self.assertEqual(self.builds.stale(self.chat_id), [])
