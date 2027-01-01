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
    def __init__(self):
        self.posts = []

    def post(self, *a, **k):
        self.posts.append((a, k))

    def done_prefix(self, *a, **k):
        pass


class _Base(unittest.TestCase):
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


class ProjectBuildTests(_Base):
    def test_studio_138_picker_skips_dated_and_human_only_actions(self):
        board = mock.Mock()
        board.panels.return_value = [{
            "id": 18, "name": "Project", "away": False, "lives_in": "dieter", "waiting_on": "nobody",
            "open": 3, "next": "Recheck the Fellows page in early January",
            "actions": ["Recheck the Fellows page in early January", "Curtis write the model myself",
                        "Build the experiment harness"], "waiting_note": "",
        }]
        picked = project_builds.idle_projects(board)
        self.assertEqual([p["note"] for p in picked], ["Build the experiment harness"])

    def test_studio_140_explicit_eligibility_and_selected_action_reach_worker(self):
        stored_id = self.db.add_recommended_action(
            self.projects[0], "Build for Curtis early", owner="assistant", not_before="2026-12-01")
        stored = dict(self.db.get_recommended_action(stored_id))
        self.assertEqual((stored["owner"], stored["not_before"]), ("assistant", "2026-12-01"))

        board = mock.Mock()
        board.panels.return_value = [{
            "id": 18, "name": "Project", "away": False, "lives_in": "dieter", "waiting_on": "nobody",
            "open": 3, "next": "Build for Curtis early",
            "actions": [
                {"id": 1, "action": "Build for Curtis early", "owner": "assistant", "not_before": ""},
                {"id": 2, "action": "Build a future item", "owner": "assistant", "not_before": "2099-01-01"},
                {"id": 3, "action": "Build a human item", "owner": "human", "not_before": ""},
            ], "waiting_note": "",
        }]

        picked = project_builds.idle_projects(board)
        self.assertEqual((picked[0]["action_id"], picked[0]["note"]), (1, "Build for Curtis early"))

        self.assertTrue(project_builds.start_idle(self.builds, picked[0]))
        run = self.builds.for_run(self.dispatched[0])
        self.assertIn("Selected action #1: Build for Curtis early", run["request"])

    def test_studio_061_answer_starts_a_build_and_the_project_says_so(self):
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
        self.notify = Notify()
        with mock.patch.object(routes, "_setup", {"db": self.db}), \
                mock.patch("core.notify.routes.store", lambda: self.notify), \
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

    def test_studio_506_structured_question_reads_as_plain_text(self):
        self.answer(0)
        self.finish({"question": {"question": "Should action #281 run in the main repository?",
                                  "options": ["Route it there", "Keep it here"], "recommended": "Route it there"}})
        state = self.board.state(self.projects[0])
        plain = "Should action #281 run in the main repository? Options: Route it there; Keep it here."
        self.assertEqual((state["waiting_on"], state["question"]), ("you", plain))
        self.assertEqual(self.notify.posts[0][0][3], "Project A: " + plain)
        self.assertNotIn("{", self.notify.posts[0][0][3])

    def test_studio_093_reply_handoff_puts_action_in_for_you(self):
        self.answer(0)
        self.finish({"add_actions": ["Review the labels"], "waiting_on": "you"})
        state = self.board.state(self.projects[0])
        self.assertEqual((state["waiting_on"], state["waiting_note"]), ("you", "Review the labels"))
        self.assertEqual(self.notify.posts[0][0][3], "Project A: Review the labels")
        self.assertTrue(self.notify.posts[0][1]["push"])
        self.assertEqual(project_builds.idle_projects(self.board), [])

    def test_failed_build_goes_back_to_scheduled_run(self):
        self.answer(0)
        self.finish(None, status="failed")
        self.assertEqual(self.board.state(self.projects[0])["waiting_on"], "claude")


if __name__ == "__main__":
    unittest.main()


class OtherRepoBuildTests(_Base):
    """Studio #71: a project that lives in a GitHub repo builds in that repo."""

    def setUp(self):
        super().setUp()
        self.sent = []
        self.builds = chat_builds.Builds(self.db, ChatStore(self.db),
                                         dispatch=lambda *a: self.sent.append(a), pr_state=lambda work: "open")
        patch = mock.patch("core.chat.routes.builds", lambda: self.builds)
        patch.start()
        self.addCleanup(patch.stop)
        from apps.assistant import routes

        self.routes = routes

    def test_answer_dispatches_to_the_projects_repo(self):
        from apps.assistant import other_repos

        with mock.patch.object(self.routes, "repo_store") as rs, \
                mock.patch.object(other_repos, "installed", return_value=True):
            rs.return_value.lives_in.return_value = "github:Owner/some-repo"
            project = self.answer(0)
        self.assertTrue(project["build"]["started"])
        self.assertEqual(self.sent, [(project["build"]["build_id"], "Owner/some-repo")])
        run = self.builds.for_run(project["build"]["build_id"])
        self.assertEqual(run["repo"], "Owner/some-repo")
        self.assertNotIn("claude_runs.md", run["request"])

    def test_a_project_in_dieter_dispatches_here(self):
        with mock.patch.object(self.routes, "repo_store") as rs:
            rs.return_value.lives_in.return_value = "dieter"
            project = self.answer(1)
        self.assertEqual(self.sent, [(project["build"]["build_id"],)])

    def test_no_workflow_installed_says_so_on_the_project(self):
        from apps.assistant import other_repos

        with mock.patch.object(self.routes, "repo_store") as rs, \
                mock.patch.object(other_repos, "installed", return_value=False), \
                mock.patch.object(self.routes, "_db", return_value=self.db):
            rs.return_value.lives_in.return_value = "github:Owner/some-repo"
            project = self.answer(2)
        self.assertFalse(project["build"]["started"])
        self.assertEqual(self.sent, [])
        notes = [dict(n)["content"] for n in self.db.get_notes(self.projects[2])]
        self.assertTrue(any("isn't installed" in n for n in notes))

    def test_never_two_builds_in_one_repo(self):
        from apps.assistant import other_repos

        with mock.patch.object(self.routes, "repo_store") as rs, \
                mock.patch.object(other_repos, "installed", return_value=True):
            rs.return_value.lives_in.return_value = "github:Owner/some-repo"
            first = self.answer(0)
            second = self.answer(1)
        self.assertTrue(first["build"]["started"])
        self.assertTrue(second["build"]["queued"])
        self.assertEqual(len(self.sent), 1)

    def test_studio_071_dispatch_url_and_workflow(self):
        with mock.patch("httpx.post") as post:
            post.return_value.status_code = 204
            chat_builds._dispatch(5, "Owner/some-repo")
            chat_builds._dispatch(6)
        self.assertIn("/repos/Owner/some-repo/actions/workflows/claude-build.yml/", post.call_args_list[0].args[0])
        self.assertIn("/actions/workflows/claude-chat.yml/", post.call_args_list[1].args[0])

    def test_dispatch_runs_on_the_repos_default_branch(self):
        with mock.patch("httpx.post") as post, mock.patch("httpx.get") as get:
            post.return_value.status_code = 204
            get.return_value.status_code = 200
            get.return_value.json.return_value = {"default_branch": "master"}
            chat_builds._dispatch(5, "Owner/some-repo")
            get.return_value.status_code = 404
            chat_builds._dispatch(6, "Owner/other")
            chat_builds._dispatch(7)
        self.assertEqual(post.call_args_list[0].kwargs["json"]["ref"], "master")
        self.assertEqual(post.call_args_list[1].kwargs["json"]["ref"], "main")
        self.assertEqual(post.call_args_list[2].kwargs["json"]["ref"], "main")
        self.assertEqual(get.call_count, 2)

    def test_studio_089_pull_request_state_asks_the_other_repo(self):
        with mock.patch("httpx.get") as get:
            get.return_value.status_code = 200
            get.return_value.json.return_value = {"merged_at": None, "state": "open"}
            chat_builds._pr_state({"pull_request": 3, "repo": "Owner/some-repo"})
        self.assertIn("/repos/Owner/some-repo/pulls/3", get.call_args.args[0])

    def test_the_picker_starts_a_github_project_only_with_the_workflow(self):
        from apps.assistant import other_repos

        board = mock.Mock()
        board.panels.return_value = [
            {"id": 1, "name": "A", "away": True, "lives_in": "github:Owner/some-repo", "waiting_on": "claude",
             "open": 1, "next": "n", "waiting_note": ""},
            {"id": 2, "name": "B", "away": True, "lives_in": "local:thing", "waiting_on": "claude", "open": 1,
             "next": "n", "waiting_note": ""}]
        with mock.patch.object(other_repos, "installed", return_value=False):
            self.assertEqual(project_builds.idle_projects(board), [])
        with mock.patch.object(other_repos, "installed", return_value=True):
            self.assertEqual([p["id"] for p in project_builds.idle_projects(board)], [1])
            self.assertEqual(project_builds.idle_projects(board)[0]["repo"], "Owner/some-repo")


class ManualStartNowTests(_Base):
    """Studio #404: the project page's one-shot Start now for a private local-repo project."""

    def _repo_store(self):
        from apps.assistant import repos

        return next(getattr(repos, n)(self.db) for n in dir(repos)
                    if n[0].isupper() and hasattr(getattr(repos, n), "set_lives_in"))

    def test_local_project_starts_once_and_routes_to_the_repo(self):
        pid = self.projects[0]
        self._repo_store().set_lives_in(pid, "local:dieter-research")
        self.db.add_recommended_action(pid, "Prepare the synthetic examples")
        self.board.set_waiting(pid, "nobody", "ready")
        state = project_builds.manual_start_state(self.board, self.builds, pid)
        self.assertTrue(state["can"], state)
        first = project_builds.start_now(self.board, self.builds, pid)
        self.assertTrue(first["started"], first)
        build = self.builds.project_open_build(pid)
        self.assertEqual(build["status"], "queued")  # no worker advertises the repo yet: truthfully queued
        self.assertEqual(self.builds._row(build["id"])["repo"], "")
        second = project_builds.start_now(self.board, self.builds, pid)
        self.assertFalse(second["started"])
        self.assertIn("Waiting", second["say"])
        rows = self.builds._conn().execute(
            "SELECT COUNT(*) FROM dieter_chat_builds WHERE project_id=?", (pid,)).fetchone()[0]
        self.assertEqual(rows, 1)

    def test_a_dieter_project_with_no_repo_is_not_startable_by_hand(self):
        state = project_builds.manual_start_state(self.board, self.builds, self.projects[1])
        self.assertFalse(state["can"])
        self.assertIsNone(state["build"])

    def test_unlisted_local_repo_is_refused(self):
        pid = self.projects[2]
        self._repo_store().set_lives_in(pid, "local:somewhere-else")
        self.db.add_recommended_action(pid, "Do a thing")
        self.assertFalse(project_builds.manual_start_state(self.board, self.builds, pid)["can"])
