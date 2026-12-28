"""Stop and redirect a running build (docs/build_followups_plan.md, part 5)."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.chat import builds as chat_builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class StopRedirectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "stop.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.chat_id = self.chats.create()["id"]
        self.dispatched, self.cancelled = [], []
        self.builds = chat_builds.Builds(self.db, self.chats, dispatch=self.dispatched.append,
                                         pr_state=lambda work: "open",
                                         cancel=lambda url, repo=None: self.cancelled.append(url),
                                         find_branch=lambda bid, repo=None: f"chat-{bid}-darker")

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def running(self):
        build = self.builds.start(self.chat_id, "make it darker")
        self.builds.update(build["id"], status="working", run_url="https://github.com/o/r/actions/runs/55")
        return build

    def test_stop_cancels_the_run_and_keeps_the_branch_for_a_follow_up(self):
        build = self.running()
        row, say = self.builds.stop(build["id"])
        self.assertEqual(row["status"], "stopped")
        self.assertEqual(self.cancelled, ["https://github.com/o/r/actions/runs/55"])
        self.assertIn(f"chat-{build['id']}-darker", say)
        self.assertEqual(self.builds.active(self.chat_id), [])
        again = self.builds.start(self.chat_id, "carry on")
        self.assertEqual(self.builds.for_run(again["id"])["work"]["branch"], f"chat-{build['id']}-darker")

    def test_a_stopped_build_ignores_its_late_reply(self):
        build = self.running()
        self.builds.stop(build["id"])
        before = len(self.chats.messages(self.chat_id))
        self.builds.update(build["id"], reply="Done.", status="failed")
        self.builds.update(build["id"], status="working")
        self.assertEqual(self.builds._row(build["id"])["status"], "stopped")
        self.assertEqual(len(self.chats.messages(self.chat_id)), before)

    def test_only_a_running_build_of_his_can_be_stopped(self):
        build = self.running()
        self.builds.stop(build["id"])
        self.assertIsNone(self.builds.stop(build["id"])[0])
        other = set_current_user_id(2)
        try:
            self.assertIsNone(self.builds.stop(build["id"])[0])
        finally:
            reset_current_user_id(other)

    def test_a_cancel_github_wont_confirm_is_said(self):
        def refuse(url, repo=None):
            raise RuntimeError("no")
        self.builds.cancel = refuse
        build = self.running()
        row, say = self.builds.stop(build["id"])
        self.assertEqual(row["status"], "stopped")
        self.assertIn("didn't confirm", say)

    def test_messages_are_fetched_once_and_counted(self):
        build = self.running()
        self.builds.add_message(build["id"], "use a bar chart")
        self.assertEqual(self.builds.message_state(build["id"]), (1, 0))
        self.assertEqual(self.builds.take_messages(build["id"]), ["use a bar chart"])
        self.assertEqual(self.builds.take_messages(build["id"]), [])
        self.assertEqual(self.builds.message_state(build["id"]), (0, 1))

    def test_an_unpicked_message_restarts_the_build_after_three_minutes(self):
        build = self.running()
        self.builds.add_message(build["id"], "use a bar chart")
        self.assertIsNone(self.builds.restart_overdue(self.chat_id))
        self.builds._conn().execute("UPDATE dieter_build_messages SET created_at = ?", (time.time() - 200,))
        new = self.builds.restart_overdue(self.chat_id)
        self.assertEqual(new["request"], "use a bar chart")
        self.assertEqual(self.builds._row(build["id"])["status"], "stopped")
        row = self.builds._row(build["id"])
        self.assertEqual((row["stop_source"], row["stopped_by"]), ("Overdue message restart", "Dieter"))
        self.assertEqual(len(self.dispatched), 2)


class RouteTests(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from core.chat import routes

        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "r.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.answered = []
        patch = mock.patch.dict(routes._setup, {
            "db": self.db, "answer": lambda *a, **k: self.answered.append(a) or {"reply": "Dieter says hi"},
            "dispatch": lambda *a: None, "cancel": lambda *a, **k: None, "find_branch": lambda *a, **k: "",
            "allowed": lambda request: True, "private": lambda unlock: False, "pr_state": lambda work: "open"})
        patch.start()
        self.addCleanup(patch.stop)
        self.routes = routes
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.chat_id = routes.store().create()["id"]

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_a_message_during_a_build_goes_to_the_build_not_the_model(self):
        b = self.routes.builds().start(self.chat_id, "build it")
        self.routes.builds().update(b["id"], status="working")
        r = self.client.post(f"/chat/api/{self.chat_id}/send", json={"text": "actually a bar chart", "client_id": "a"})
        self.assertTrue(r.json()["building"])
        self.assertEqual(self.answered, [])
        got = self.client.get(f"/chat/api/builds/{b['id']}/messages", headers={"X-Dieter-Build": "secret"}).json()
        self.assertEqual(got["messages"], ["actually a bar chart"])
        self.assertEqual(self.client.get(f"/chat/api/builds/{b['id']}/messages").status_code, 401)

    def test_a_message_during_a_codex_build_names_codex(self):
        b = self.routes.builds().start(self.chat_id, "build it")
        self.routes.builds()._set(b["id"], status="working", model="codex")
        r = self.client.post(f"/chat/api/{self.chat_id}/send",
                             json={"text": "actually a bar chart", "client_id": "b", "ask_dieter": True})
        self.assertEqual(r.json()["reply"], 'Passing that to Codex; you\'ll see "Codex got it" when it picks it up.')
        self.assertEqual(self.answered, [])
        self.assertEqual(self.routes.builds().take_messages(b["id"]), ["actually a bar chart"])

    def test_an_answer_to_a_codex_build_names_codex(self):
        b = self.routes.builds().start(self.chat_id, "build it")
        self.routes.builds()._set(b["id"], status="working", model="codex", question="Which chart?")
        r = self.client.post(f"/chat/api/{self.chat_id}/send",
                             json={"text": "A bar chart", "client_id": "c"})
        self.assertEqual(r.json()["reply"], "Got it, passing that to Codex.")
        self.assertEqual(self.routes.builds().answer_for(b["id"]), "A bar chart")

    def test_studio_115_build_chat_has_no_ask_dieter_control(self):
        page = self.client.get(f"/chat/{self.chat_id}").text
        self.assertNotIn("chat-ask-dieter", page)
        self.assertNotIn("Ask Dieter instead", page)

    def test_typed_stop_is_distinct_from_the_button(self):
        b = self.routes.builds().start(self.chat_id, "build it")
        self.client.post(f"/chat/api/{self.chat_id}/send", json={"text": "stop build", "client_id": "stop"})
        bars = self.routes.builds().timeline(1)["builds"]
        bar = next(item for item in bars if item["build_id"] == b["id"])
        self.assertEqual((bar["stop_source"], bar["stopped_by"]), ("Build chat command", "User #1"))

    def test_the_stop_route_stops_it(self):
        b = self.routes.builds().start(self.chat_id, "build it")
        self.routes.builds().update(b["id"], status="working")
        self.assertTrue(self.client.post(f"/chat/api/builds/{b['id']}/stop").json()["ok"])
        self.assertEqual(self.routes.builds()._row(b["id"])["status"], "stopped")
        row = self.routes.builds()._row(b["id"])
        self.assertEqual((row["stop_source"], row["stopped_by"]), ("Build chat Stop button", "User #1"))
        self.assertEqual(self.client.post(f"/chat/api/builds/{b['id']}/stop").status_code, 404)

    def test_studio_254_queued_build_page_has_a_stop_control(self):
        b = self.routes.builds().start(self.chat_id, "build it")
        self.routes.builds()._set(b["id"], status="queued")
        page = self.client.get(f"/chat/{self.chat_id}").text
        self.assertIn("Stop queued build", page)
        self.assertIn(f"let polling = false, stopId = {b['id']};", page)
        self.assertTrue(self.client.post(f"/chat/api/builds/{b['id']}/stop").json()["ok"])
        self.assertEqual(self.routes.builds()._row(b["id"])["status"], "stopped")


if __name__ == "__main__":
    unittest.main()
