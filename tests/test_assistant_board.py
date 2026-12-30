"""The work board (apps/assistant/board.py): panels per project, who each waits on, Claude's questions and his
answers, Claude's reports. Made-up projects only."""

import tempfile
import unittest
from pathlib import Path

from apps.assistant import board
from core.notify.store import NotifyStore
from database import Database, reset_current_user_id, set_current_user_id


class BoardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "board.db"))
        self.db.init()
        self.notify = NotifyStore(self.db)
        self.token = set_current_user_id(1)
        self.board = board.Board(self.db)
        self.alpha = self.db.add_project("Alpha", "First project")
        self.beta = self.db.add_project("Beta", "Second project")
        self.db.add_recommended_action(self.alpha, "Write the outline", "high")
        self.db.add_note(self.beta, "Drafted the intro\nmore detail")

    def tearDown(self):
        reset_current_user_id(self.token)
        self.tmp.cleanup()

    def test_studio_056_panels_show_next_step_and_latest_note(self):
        panels = {p["name"]: p for p in self.board.panels()}
        self.assertEqual(panels["Alpha"]["next"], "Write the outline")
        self.assertEqual(panels["Beta"]["latest"], "Drafted the intro")
        self.assertEqual(panels["Alpha"]["waiting_label"], "Ready to pick up")

    def test_project_can_record_worker_requirements_without_waiting_on_him(self):
        saved = self.board.set_execution_requirements(self.alpha, ["pc_repo", "needs_gpu", "dieter_connector", "pc_repo"])
        self.assertEqual(saved, ["dieter_connector", "needs_gpu", "pc_repo"])
        state = self.board.state(self.alpha)
        self.assertEqual(state["waiting_on"], "nobody")
        self.assertEqual(state["execution_requirements_json"], '["dieter_connector", "needs_gpu", "pc_repo"]')
        with self.assertRaises(board.Invalid):
            self.board.set_execution_requirements(self.alpha, ["any_path"])

    def test_a_question_waits_on_him_until_he_answers(self):
        self.board.ask(self.notify, self.beta, "Which journal should the draft target?")
        first = self.board.panels()[0]
        self.assertEqual((first["name"], first["waiting_on"]), ("Beta", "you"))
        self.assertIn("dieter_asks=Which%20journal", first["url"])
        posted = self.notify.posted(1)
        self.assertEqual(posted[0]["title"], "Beta: Which journal should the draft target?")
        self.assertEqual(posted[0]["push"], 1)

        self.board.answer(self.notify, self.beta, "Journal of Neuroscience")
        self.assertEqual(self.notify.posted(1), [])
        self.assertEqual(self.board.state(self.beta)["waiting_on"], "claude")
        self.assertTrue(next(p for p in self.board.panels() if p["name"] == "Beta")["latest"].startswith("Claude asked"))
        note = max((dict(n) for n in self.db.get_notes(self.beta)), key=lambda n: n["id"])["content"]
        self.assertEqual(note, "Claude asked: Which journal should the draft target?\nCurtis: Journal of Neuroscience")

    def test_an_answer_clears_every_question_of_that_project(self):
        self.board.ask(self.notify, self.beta, "Is the checklist right?")
        self.board.set_waiting(self.beta, "claude", "He said something on the page")  # the question left behind
        self.board.ask(self.notify, self.alpha, "Ship it?")
        self.board.answer(self.notify, self.beta, "Merged it")
        self.assertEqual([p["title"] for p in self.notify.posted(1)], ["Alpha: Ship it?"])

    def test_a_handoff_waits_on_him_and_posts_a_link_and_push(self):
        self.board.handoff(self.notify, self.alpha, "Review the outline")
        state = self.board.state(self.alpha)
        self.assertEqual((state["waiting_on"], state["waiting_note"]), ("you", "Review the outline"))
        posted = self.notify.posted(1)
        self.assertEqual(posted[0]["title"], "Alpha: Review the outline")
        self.assertEqual((posted[0]["url"], posted[0]["push"]), (f"/projects/{self.alpha}", 1))

    def test_generic_reply_does_not_replace_a_decision_or_create_a_task(self):
        self.board.ask(self.notify, self.alpha, "Which edition?")
        self.board.handoff(self.notify, self.alpha, "Claude's reply is in.")
        self.board.handoff(self.notify, self.beta, "Open this project for your next step.")
        self.assertEqual("Which edition?", self.board.state(self.alpha)["question"])
        self.assertEqual(["Alpha: Which edition?"], [i["title"] for i in self.notify.posted(1)])
        self.assertEqual(1, len(self.db.get_open_recommended_actions(self.alpha)))

    def test_a_new_handoff_replaces_a_task_but_keeps_a_pr_review(self):
        self.board.handoff(self.notify, self.alpha, "Review PR #4 and merge if satisfied.")
        self.board.handoff(self.notify, self.alpha, "Choose a jacket")
        self.board.handoff(self.notify, self.alpha, "Choose a cover")
        self.assertEqual(["Alpha: Choose a cover", "Alpha: Review PR #4 and merge if satisfied."],
                         [i["title"] for i in self.notify.posted(1)])

    def test_claude_reports_and_bad_input(self):
        self.board.report("Opened #103: the board page.", self.alpha)
        self.assertEqual(self.board.last_runs()[0]["summary"], "Opened #103: the board page.")
        for bad in (lambda: self.board.report(""), lambda: self.board.ask(self.notify, self.alpha, " "),
                    lambda: self.board.set_waiting(self.alpha, "someone"), lambda: self.board.set_waiting(999, "you")):
            with self.assertRaises(board.Invalid):
                bad()

    def test_a_question_closes_when_the_project_stops_waiting_on_him(self):
        # Dec 7: a logged session set the project to "nobody" but its question stayed on Now and For you.
        self.board.ask(self.notify, self.alpha, "Run it on the laptop?")
        self.board.ask(self.notify, self.beta, "Which journal?")
        self.assertEqual(len(self.notify.posted(1)), 2)
        self.board.set_waiting(self.alpha, "nobody", "Claude did it on the laptop.")
        self.assertEqual([p["title"] for p in self.notify.posted(1)], ["Beta: Which journal?"])  # only that project's
        self.board.set_waiting(self.beta, "you", "Still his call")
        self.assertEqual(len(self.notify.posted(1)), 1)  # waiting on him: the question stays

    def test_another_persons_board_is_their_own(self):
        self.board.ask(self.notify, self.alpha, "Ship it?")
        reset_current_user_id(self.token)
        self.token = set_current_user_id(2)
        self.assertEqual(self.board.panels(), [])
        with self.assertRaises(board.Invalid):
            self.board.answer(self.notify, self.alpha, "Yes")
        self.assertEqual(self.board.last_runs(), [])


class BoardPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import secrets
        import uuid
        import warnings
        from datetime import datetime, timedelta

        from fastapi.testclient import TestClient

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api = api
        user_id = api.db.create_user(f"board-{uuid.uuid4().hex[:8]}@example.com", "Boarder", "x", "member")
        conn = api.db.connect()
        conn.execute("UPDATE users SET status = 'active' WHERE id = ?", (user_id,))
        conn.commit()
        session = secrets.token_urlsafe(16)
        api.db.create_session(user_id, api.hash_session_token(session),
                              (datetime.utcnow() + timedelta(days=1)).isoformat())
        cls.client = TestClient(api.app)
        cls.client.cookies.set(api.SESSION_COOKIE_NAME, session)
        cls.user_id = user_id

    def test_board_and_kitchen_screen(self):
        name = f"Gamma {self.user_id}"
        token = set_current_user_id(self.user_id)
        try:
            project = self.api.db.add_project(name, "A test project")
            self.api.assistant_routes.board_store().ask(self.api.notify_routes.store(), project, "Pick a name?")
        finally:
            reset_current_user_id(token)
        page = self.client.get("/apps/assistant/board")
        self.assertEqual(page.status_code, 200)
        self.assertIn(name, page.text)
        self.assertIn("Pick a name?", page.text)
        self.assertIn('class="dock"', page.text)
        kitchen = self.client.get("/apps/assistant/board?kitchen=1").text
        self.assertIn("board-kitchen", kitchen)
        self.assertIn('http-equiv="refresh"', kitchen)
        self.assertNotIn('class="dock"', kitchen)

    def test_board_links_a_project_with_a_build_running(self):
        from core.chat import routes as chat_routes
        name = f"Delta build-link test {self.user_id}"
        token = set_current_user_id(self.user_id)
        try:
            project = self.api.db.add_project(name, "Another test project")
            builds = chat_routes.builds()
            chat_id = builds._project_chat(project, name)
            cur = builds._queue_project(self.user_id, chat_id, "work on it", project)
            builds._conn().execute("UPDATE dieter_chat_builds SET status = 'working' WHERE id = ?", (cur.lastrowid,))
            builds.db._commit()
        finally:
            reset_current_user_id(token)
        page = self.client.get("/apps/assistant/board")
        self.assertEqual(page.status_code, 200)
        self.assertIn(f'href="/chat/{chat_id}"', page.text)
        self.assertIn("Claude's working on it now", page.text)


if __name__ == "__main__":
    unittest.main()


class ProjectStatusTests(unittest.TestCase):
    def test_archiving_takes_a_project_off_the_board(self):
        from apps.assistant import connector
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        db = Database(str(Path(tmp.name) / "status.db"))
        db.init()
        token = set_current_user_id(1)
        self.addCleanup(reset_current_user_id, token)
        old = dict(connector._state)
        self.addCleanup(connector._state.update, old)
        connector.configure(db)
        project = db.add_project("Old prep", "From when he was hiring")
        self.assertIn("Old prep", [p["name"] for p in connector.board().panels()])
        out = connector.update_project({"project_id": project, "status": "archived"})
        self.assertEqual(out["status"], "archived")
        self.assertNotIn("Old prep", [p["name"] for p in connector.board().panels()])


class LogSessionTests(unittest.TestCase):
    def setUp(self):
        from apps.assistant import connector
        self.connector = connector
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "log.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        connector.configure(self.db)
        self.trainer = self.db.add_project("Trainer", "Workouts")
        self.db.add_project("Music", "Playlists")
        self.db.add_project("Music research", "More")

    def tearDown(self):
        reset_current_user_id(self.token)
        self.tmp.cleanup()

    def test_logs_note_action_waiting_and_board_line(self):
        out = self.connector.log_session({"project": "trainer", "done": "Added rides", "next": "Try it on a run",
                                          "waiting_on": "claude"})
        self.assertTrue(out["logged"])
        notes = [dict(n)["content"] for n in self.db.get_notes(self.trainer)]
        self.assertTrue(any("Done: Added rides" in n and "Next: Try it on a run" in n for n in notes))
        self.assertEqual([a["action"] for a in self.db.get_open_recommended_actions(self.trainer)], ["Try it on a run"])
        self.assertEqual(self.connector.board().state(self.trainer)["waiting_on"], "claude")
        self.assertEqual(self.connector.board().last_runs()[0]["project_id"], self.trainer)

    def test_started_session_shows_running_until_finished(self):
        out = self.connector.log_session({"project": "Trainer", "status": "started"})
        self.assertTrue(out["started"])
        self.assertEqual([r["project"] for r in self.connector.board().running_sessions()], ["Trainer"])
        from core import now
        data = now.build_now(builds=[], for_you=[], questions=[], startables=[],
                             sessions=self.connector.board().running_sessions())
        self.assertEqual(data["running"][0]["title"], "Claude session: Trainer")
        self.connector.log_session({"project": "Trainer", "done": "Did it"})
        self.assertEqual(self.connector.board().running_sessions(), [])

    def test_leaves_waiting_alone_when_not_given(self):
        self.connector.board().set_waiting(self.trainer, "you", "x")
        self.connector.log_session({"project": "Trainer", "done": "Did a thing"})
        self.assertEqual(self.connector.board().state(self.trainer)["waiting_on"], "you")

    def test_two_matches_are_asked_about_not_guessed(self):
        with self.assertRaises(self.connector.ToolError) as cm:
            self.connector.log_session({"project": "mus", "done": "x"})
        self.assertIn("More than one", str(cm.exception))
        # an exact name still wins over a longer one
        self.assertEqual(self.connector.log_session({"project": "Music", "done": "x"})["project"], "Music")

    def test_is_claude_only(self):
        from core.connector.tools import CLAUDE_ONLY
        schema = next(t for t in self.connector.tools().list() if t["name"] == "assistant_log_session")
        self.assertTrue(schema["_meta"][CLAUDE_ONLY])
