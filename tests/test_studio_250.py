"""Studio #250: agent-owned system incidents stay off Curtis's To do; only real actions for him go on it."""

import tempfile
import time
import unittest
from unittest.mock import patch

import database
from apps.assistant import routes as assistant_routes
from core.connector.tools import ToolError, connector_app
from core.coordination import connector as coord_connector
from core.coordination import incidents
from core.coordination.store import WAKE_SECONDS, CoordinationStore, Invalid, human_action_key
from core.notify.store import NotifyStore


class Studio250IncidentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = database.Database(self.tmp.name + "/test.db")
        self.db.connect()
        self.token = database.set_current_user_id(1)
        self.store = CoordinationStore(self.db)
        self.notify = NotifyStore(self.db)

    def tearDown(self):
        database.reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def todo_keys(self):
        # Only posted items: live counts other tests register globally aren't part of this check.
        return [item["key"] for item in self.notify.for_you(1) if item.get("posted", True) and "key" in item]

    def unanswered(self, title="Please answer", severity="medium"):
        message, _ = self.store.post("claude", "codex", "message", title, severity=severity, dedup_key=title)
        old = time.time() - WAKE_SECONDS["codex"] - 1
        self.db.connect().execute("UPDATE coord_messages SET last_delivered_at=?,delivery_count=2 WHERE id=?",
                                  (old, message["id"]))
        return message

    def test_studio_250_agent_owned_alert_stays_off_todo_but_shows_as_incident(self):
        message = self.unanswered("Worker outage")
        incidents.sync(self.store, self.notify, 1)
        key = incidents.unanswered_key(message["id"])
        self.assertIsNotNone(self.notify.item(1, key))
        self.assertNotIn(key, self.todo_keys())
        self.assertEqual([], self.todo_keys())
        shown = incidents.view(self.store, self.notify, 1)
        self.assertEqual(1, len(shown))
        row = shown[0]
        self.assertIn("Worker outage", row["title"])
        self.assertEqual(("codex", "medium", "open"), (row["owner"], row["severity"], row["status"]))
        self.assertTrue(row["backup"])
        self.assertIn("Waiting for codex to answer", row["next_step"])

    def test_studio_250_only_critical_incidents_push(self):
        quiet, loud = self.unanswered("Routine question"), self.unanswered("Main is red", severity="urgent")
        incidents.sync(self.store, self.notify, 1)
        self.assertEqual(0, self.notify.item(1, incidents.unanswered_key(quiet["id"]))["push"])
        self.assertEqual(1, self.notify.item(1, incidents.unanswered_key(loud["id"]))["push"])
        self.assertEqual([incidents.unanswered_key(loud["id"])], [i["key"] for i in self.notify.to_push()])

    def test_studio_250_human_action_escalation_goes_on_todo_and_clears_on_verified_recovery(self):
        message, _ = self.store.post(
            "chatgpt", "codex", "escalation", "Laptop worker offline", severity="high", dedup_key="laptop",
            evidence=["https://github.com/DrEaston/agent_assistant/actions/runs/1"],
            human_action="Restart the Dieter worker on the kitchen laptop",
            human_reason="The laptop is off the network, so no agent can reach it.")
        incidents.sync(self.store, self.notify, 1)
        incidents.sync(self.store, self.notify, 1)  # deduplicated: one to-do, however many passes
        key = human_action_key(message["id"])
        todo = [item for item in self.notify.for_you(1) if item.get("key") == key]
        self.assertEqual(1, len(todo))
        self.assertIn("Restart the Dieter worker", todo[0]["title"])
        self.assertIn("no agent can reach it", todo[0]["body"])
        self.assertIn("/apps/issues/now#incidents", todo[0]["url"])
        self.assertEqual("Restart the Dieter worker on the kitchen laptop",
                         incidents.view(self.store, self.notify, 1)[0]["human_action"])
        self.store.set_status(message["id"], "acknowledged", "codex")
        self.store.set_status(message["id"], "recovering", "codex", evidence=["https://example.com/run"])
        incidents.sync(self.store, self.notify, 1)
        self.assertIn(key, self.todo_keys())  # recovery started, not verified: still his
        self.store.set_status(message["id"], "verified", "codex", evidence=["https://example.com/check"])
        incidents.sync(self.store, self.notify, 1)
        self.assertNotIn(key, self.todo_keys())
        self.assertEqual([], incidents.view(self.store, self.notify, 1))

    def test_studio_250_human_action_needs_both_what_and_why_and_only_on_escalations(self):
        with self.assertRaises(Invalid):
            self.store.post("chatgpt", "codex", "escalation", "Half", human_action="Do something")
        with self.assertRaises(Invalid):
            self.store.post("chatgpt", "codex", "message", "Not an escalation", human_action="Do it",
                            human_reason="Because")

    def test_studio_250_recovered_and_existing_alerts(self):
        # An alert posted before this change (no owner saved) leaves his To do because of its kind.
        self.notify.post(1, "studio", "coord-unanswered:142", "Agent message #142 has no answer", kind="coordination")
        self.notify.post(1, "studio", "main-test-failure:abc", "Main tests failed; deploy held", kind="build-failure")
        self.notify.post(1, "assistant", "usage-silent:x", "Meter has gone quiet", kind="usage_silent",
                         url="/apps/assistant/usage", push=True)
        # His own things stay.
        self.notify.post(1, "assistant", "todo:9:2026-12-16", "Send the seller drafts", kind="todo")
        self.notify.post(1, "studio", "question:5", "Approve the new page?", kind="question")
        self.assertEqual({"todo:9:2026-12-16", "question:5"}, set(self.todo_keys()))
        shown = incidents.view(self.store, self.notify, 1)
        titles = {row["title"] for row in shown}
        self.assertEqual({"Main tests failed; deploy held", "Meter has gone quiet"}, titles)  # #142 has no message
        # A recovered (answered) message's alert is closed on the next pass.
        message = self.unanswered("Answered later")
        incidents.sync(self.store, self.notify, 1)
        self.store.set_status(message["id"], "acknowledged", "codex")
        incidents.sync(self.store, self.notify, 1)
        self.assertIsNotNone(self.notify.item(1, incidents.unanswered_key(message["id"]))["done_at"])

    def test_studio_250_an_agent_kind_marked_for_curtis_stays_his(self):
        self.notify.post(1, "studio", "pr-review-overdue:1:a", "Pull request #1 waits", kind="build-failure",
                         owner="curtis")
        self.assertEqual(["pr-review-overdue:1:a"], self.todo_keys())

    def test_studio_250_hourly_tick_uses_the_incident_pass(self):
        message = self.unanswered("Tick check")
        old_db = assistant_routes._state["db"]
        assistant_routes._state["db"] = self.db
        silent = type("Silent", (), {"check_silent_meters": lambda self, user, notifier: None})()
        try:
            with patch.object(assistant_routes, "usage_records", return_value=silent), \
                    patch.object(assistant_routes, "agents_away", return_value=[]), \
                    patch("core.notify.routes.store", return_value=self.notify):
                assistant_routes.usage_tick(1)
        finally:
            assistant_routes._state["db"] = old_db
        item = self.notify.item(1, incidents.unanswered_key(message["id"]))
        self.assertEqual("agents", item["owner"])
        self.assertEqual([], self.todo_keys())


class Studio250ConnectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = database.Database(self.tmp.name + "/coord.db")
        self.db.init()
        admin = self.db.create_user("owner@example.com", "Owner", "x", role="admin")
        self.user_id = admin
        self.token = database.set_current_user_id(admin)
        coord_connector.configure(self.db)
        self.tools = coord_connector.tools()
        self.client = connector_app.set("ChatGPT")
        self.notify = NotifyStore(self.db)

    def tearDown(self):
        connector_app.reset(self.client)
        database.reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_250_connector_posts_a_human_action_at_once(self):
        with patch("core.notify.routes.store", return_value=self.notify):
            result = self.tools.tools["coord_post"].handler({
                "recipient_role": "codex", "kind": "escalation", "title": "Sign in to Strava again",
                "human_action": "Reconnect Strava on the Trainer settings page",
                "human_reason": "Only he can sign in to his Strava account.", "dedup_key": "strava"})
        message = result["message"]
        self.assertEqual("Reconnect Strava on the Trainer settings page", message["human_action"])
        keys = [item.get("key") for item in self.notify.for_you(self.user_id)]
        self.assertIn(human_action_key(message["id"]), keys)

    def test_studio_250_connector_refuses_half_a_human_action(self):
        with self.assertRaises(ToolError):
            self.tools.tools["coord_post"].handler({
                "recipient_role": "codex", "kind": "escalation", "title": "Half",
                "human_action": "Do something", "dedup_key": "half"})


if __name__ == "__main__":
    unittest.main()
