"""An answer on a project starts Claude on it (docs/answer_restarts_plan.md, step 1). Made-up projects only."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from apps.assistant.board import Board
from apps.assistant import project_builds
from core.chat import builds as chat_builds
from core.chat.store import ChatStore
from core.memory import store as memory_store
from database import Database, reset_current_user_id, set_current_user_id


class Notify:
    def post(self, *a, **k):
        pass

    def done_prefix(self, *a, **k):
        pass


class ProjectBuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "p.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.dispatched = []
        self.builds = chat_builds.Builds(self.db, ChatStore(self.db), dispatch=self.dispatched.append,
                                         pr_state=lambda work: "open")
        patch = mock.patch("core.chat.routes.builds", lambda: self.builds)
        patch.start()
        self.addCleanup(patch.stop)
        self.board = Board(self.db)
        self.projects = [self.db.add_project(f"Project {n}", "A made-up project") for n in "ABCD"]

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def answer(self, i, text="Yes, go ahead"):
        return self.board.answer(Notify(), self.projects[i], text, start=project_builds.start_after_answer)

    def test_an_answer_starts_a_build_and_the_project_says_so(self):
        project = self.answer(0)
        self.assertTrue(project["build"]["started"])
        self.assertEqual(len(self.dispatched), 1)
        self.assertEqual(self.board.state(self.projects[0])["waiting_note"], "Claude's working on it now.")
        run = self.builds.for_run(self.dispatched[0])
        self.assertEqual(run["project"]["name"], "Project A")
        self.assertIn("His answer: Yes, go ahead", run["request"])

    def test_two_projects_start_two_builds_side_by_side(self):
        self.answer(0)
        self.answer(1)
        self.assertEqual(len(self.dispatched), 2)
        self.assertEqual(len(self.builds.running(1)), 2)

    def test_a_second_answer_on_the_same_project_waits_then_goes_when_the_build_ends(self):
        self.answer(0, "first")
        again = self.answer(0, "second")
        self.assertTrue(again["build"]["queued"])
        self.assertEqual(len(self.dispatched), 1)
        self.builds.update(self.dispatched[0], reply="Done.", pull_request=7, branch="chat-1-a", notes="Did it.")
        self.assertEqual(len(self.dispatched), 2)
        work = self.builds.for_run(self.dispatched[1])["work"]
        self.assertEqual((work["branch"], work["continue"]), ("chat-1-a", True))

    def test_at_most_three_at_once(self):
        for i in range(4):
            self.answer(i)
        self.assertEqual(len(self.dispatched), 3)
        self.builds.update(self.dispatched[0], reply="Done.")
        self.assertEqual(len(self.dispatched), 4)

    def test_unlocked_memories_or_no_setup_start_nothing(self):
        token = memory_store.UNLOCKED.set(True)
        try:
            self.assertFalse(self.answer(0)["build"]["started"])
        finally:
            memory_store.UNLOCKED.reset(token)
        with mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": ""}):
            self.assertFalse(self.answer(1)["build"]["started"])
        self.assertEqual(self.dispatched, [])
        self.assertEqual(self.board.state(self.projects[0])["waiting_on"], "claude")


class ReplyTests(ProjectBuildTests):
    def finish(self, project, status="replied"):
        from core.chat import routes
        build = self.builds.update(self.dispatched[0], reply="Done.", status=status)
        with mock.patch.object(routes, "_setup", {"db": self.db}), \
                mock.patch("core.notify.routes.store", lambda: Notify()), \
                mock.patch("apps.assistant.connector.board", lambda: self.board):
            routes._apply_project_reply(build, project)

    def test_reply_adds_note_actions_and_hands_back(self):
        pid = self.projects[0]
        old = self.db.add_recommended_action(pid, "Pick a dataset")
        self.answer(0)
        self.finish({"note": "Chose one.", "done_actions": ["pick a dataset"], "add_actions": ["Clean it"]})
        self.assertEqual([dict(a)["action"] for a in self.db.get_open_recommended_actions(pid)], ["Clean it"])
        self.assertTrue(any("Chose one." in dict(n)["content"] for n in self.db.get_notes(pid)))
        self.assertEqual(self.board.state(pid)["waiting_on"], "nobody")
        self.assertEqual(self.board.last_runs()[0]["project_id"], pid)

    def test_reply_question_puts_project_on_him(self):
        self.answer(0)
        self.finish({"question": "Which one?", "minutes": 2})
        state = self.board.state(self.projects[0])
        self.assertEqual((state["waiting_on"], state["question"]), ("you", "Which one?"))

    def test_failed_build_goes_back_to_scheduled_run(self):
        self.answer(0)
        self.finish(None, status="failed")
        self.assertEqual(self.board.state(self.projects[0])["waiting_on"], "claude")


if __name__ == "__main__":
    unittest.main()
