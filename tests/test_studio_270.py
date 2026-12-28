"""Studio #270: Claude and ChatGPT can stop queued builds with an audit reason."""

from unittest import mock

from apps.issues import connector, routes
from core.connector.tools import ToolError, connector_app
from tests.test_studio_180 import _Setup


class Studio270StopBuildTests(_Setup):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.db.create_user("owner@example.com", "Owner", "x", role="admin"), 1)
        self.saved_routes = dict(routes._state)
        routes.configure(self.db, require_admin=lambda request: None)
        self.tools = connector.tools()

    def tearDown(self):
        routes._state.clear()
        routes._state.update(self.saved_routes)
        super().tearDown()

    def call(self, build_id, reason="Duplicate of the original queued build", agent="ChatGPT"):
        token = connector_app.set(agent)
        try:
            with mock.patch.object(connector, "_duet_builds", return_value=self.builds):
                return self.tools.tools["studio_stop_build"].handler({"build_id": build_id, "reason": reason})
        finally:
            connector_app.reset(token)

    def queued(self):
        build = self.start()
        self.builds._set(build["id"], status="queued")
        return build

    def test_connector_stop_keeps_a_non_secret_client_tag(self):
        from core.chat.builds import stop_context, stop_tag
        build = self.queued()
        tag = stop_tag("client", "private-client")
        token = stop_context.set(tag)
        try:
            self.call(build["id"])
        finally:
            stop_context.reset(token)
        actor = self.builds._row(build["id"])["stopped_by"]
        self.assertEqual(actor, f"ChatGPT ({tag})")
        self.assertNotIn("private-client", actor)

    def test_studio_270_stops_queued_build_and_records_reason(self):
        build = self.queued()
        result = self.call(build["id"])
        self.assertEqual((result["stopped"], result["status"]), (True, "stopped"))
        row = self.builds._row(build["id"])
        self.assertEqual((row["stop_source"], row["stopped_by"]), ("studio_stop_build", "ChatGPT"))
        self.assertTrue(row["stopped_at"])
        self.assertIn("Duplicate of the original queued build", self.chats.messages(build["chat_id"])[-1]["text"])

    def test_studio_270_refuses_running_build_and_requires_reason(self):
        build = self.queued()
        with self.assertRaisesRegex(ToolError, "reason"):
            self.call(build["id"], reason="")
        self.builds._set(build["id"], status="working")
        with self.assertRaisesRegex(ToolError, "Only a queued build"):
            self.call(build["id"])
        self.assertEqual(self.builds._row(build["id"])["status"], "working")

    def test_studio_270_refuses_another_users_build(self):
        build = self.queued()
        self.db.connect().execute("UPDATE dieter_chat_builds SET user_id=2 WHERE id=?", (build["id"],))
        self.db._commit()
        with self.assertRaisesRegex(ToolError, "isn't here"):
            self.call(build["id"])

    def test_studio_270_stopping_duplicate_leaves_original_queued(self):
        original, duplicate = self.queued(), self.queued()
        # Keep the synthetic queue parked; production drain may start the original when a runner is free.
        with mock.patch.object(self.builds, "drain"):
            self.call(duplicate["id"], "Duplicate project build")
        self.assertEqual(self.builds._row(original["id"])["status"], "queued")
        self.assertEqual(self.builds._row(duplicate["id"])["status"], "stopped")

    def test_studio_270_tool_is_available_to_claude_and_chatgpt_only(self):
        schema = self.tools.tools["studio_stop_build"].schema()
        self.assertEqual(schema["inputSchema"]["required"], ["build_id", "reason"])
        build = self.queued()
        with self.assertRaisesRegex(ToolError, "Only Claude or ChatGPT"):
            self.call(build["id"], agent="Antigravity")
