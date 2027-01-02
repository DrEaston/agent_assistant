"""Studio pipeline inspection and audited build stops (#270, #427)."""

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

    def call(self, build_id, reason="Duplicate of the original queued build", agent="ChatGPT", **options):
        token = connector_app.set(agent)
        try:
            with mock.patch.object(connector, "_duet_builds", return_value=self.builds):
                return self.tools.call("studio_stop_build", {"build_id": build_id, "reason": reason, **options})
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

    def test_only_known_agents_can_stop(self):
        schema = self.tools.tools["studio_stop_build"].schema()
        self.assertEqual(schema["inputSchema"]["required"], ["build_id", "reason"])
        for agent in ("Claude", "ChatGPT", "Antigravity", "Codex", "Codex worker"):
            with self.subTest(agent=agent):
                build = self.queued()
                self.call(build["id"], agent=agent)
                self.assertEqual(self.builds._row(build["id"])["stopped_by"], agent)
        build = self.queued()
        with self.assertRaisesRegex(ToolError, "Only Claude"):
            self.call(build["id"], agent="other", include_running=True, authorized=True)

    def test_running_stop_needs_both_flags_and_records_reason_and_actor(self):
        for status in ("starting", "working"):
            build = self.start()
            self.builds._set(build["id"], status=status)
            for options in ({"include_running": True}, {"authorized": True},
                            {"include_running": True, "authorized": "true"},
                            {"include_running": 1, "authorized": True}):
                with self.assertRaises(ToolError):
                    self.call(build["id"], **options)
                self.assertEqual(self.builds._row(build["id"])["status"], status)
            result = self.call(build["id"], "Worker wedged", "Codex worker", include_running=True, authorized=True)
            self.assertEqual(result["status"], "stopped")
            row = self.builds._row(build["id"])
            self.assertEqual((row["stop_source"], row["stopped_by"]), ("studio_stop_build", "Codex worker"))
            self.assertIn("Worker wedged", self.chats.messages(build["chat_id"])[-1]["text"])

    def test_pipeline_status_is_read_only_scoped_and_redacts_failure_details(self):
        tool = self.tools.tools["studio_pipeline_status"]
        self.assertTrue(tool.schema()["annotations"]["readOnlyHint"])
        queued, starting, working, failed, other = [self.start()["id"] for _ in range(5)]
        for number, status in ((queued, "queued"), (starting, "starting"), (working, "working")):
            self.builds._set(number, status=status)
        self.go_quiet(working)
        self.go_quiet(queued)
        self.builds._set(failed, status="failed", runner_model="test-model", failure_reason="nonzero_exit",
                         failure_evidence_excerpt="error token=private-value", failure_exception_type="bad name")
        self.builds._set(other, user_id=2, status="failed")
        with mock.patch.object(connector, "_duet_builds", return_value=self.builds), \
                mock.patch.object(self.builds, "drain") as drain:
            result = tool.handler({})
        drain.assert_not_called()
        self.assertEqual({b["build_id"]: b["stale"] for b in result["active_builds"]},
                         {queued: False, starting: False, working: True})
        self.assertEqual([f["build_id"] for f in result["recent_failures"]], [failed])
        failure = result["recent_failures"][0]
        self.assertEqual((failure["runner_model"], failure["failure_reason"]), ("test-model", "nonzero_exit"))
        self.assertEqual(failure["failure_evidence_excerpt"], "error [redacted]")
        self.assertEqual(failure["failure_exception_type"], "")
        self.assertEqual(set(result["pauses"]), {"claude", "codex", "antigravity", "deepseek"})
        self.assertEqual(result["machines"], self.builds.codex_slots(1))
        self.assertEqual(result["stuck_titles"], self.builds.stuck(1))

    def test_studio_514_turn_reasons_reach_pipeline_and_timeline(self):
        expected = {}
        for reason in ("turn_failed", "turn_interrupted", "no_reply"):
            failed = self.start()["id"]
            self.builds._set(failed, status="failed")
            self.builds.finalize_failure(failed, {"reason": reason, "phase": "agent",
                                                  "stderr_excerpt": "Codex turn ended without a reply"})
            expected[failed] = reason
        with mock.patch.object(connector, "_duet_builds", return_value=self.builds):
            result = self.tools.tools["studio_pipeline_status"].handler({})
        for rows in (result["recent_failures"], self.builds.timeline(1)["builds"]):
            self.assertCountEqual([row["failure_reason"] for row in rows], expected.values())
            for row in rows:
                self.assertEqual(row["failure_evidence_excerpt"], "Codex turn ended without a reply")

    def test_studio_514_worker_exception_reaches_pipeline_and_timeline(self):
        failed = self.start()["id"]
        self.builds._set(failed, status="failed")
        self.builds.finalize_failure(failed, {"reason": "worker_exception", "phase": "agent",
                                              "exception_type": "RuntimeError",
                                              "stderr_excerpt": "Codex App Server went away token=private-value"})
        with mock.patch.object(connector, "_duet_builds", return_value=self.builds):
            result = self.tools.tools["studio_pipeline_status"].handler({})
        for row in (self.builds._row(failed), result["recent_failures"][0], self.builds.timeline(1)["builds"][0]):
            self.assertEqual(row["failure_reason"], "worker_exception")
            self.assertEqual(row["failure_exception_type"], "RuntimeError")
            self.assertEqual(row["failure_evidence_excerpt"], "Codex App Server went away [redacted]")
