"""Studio #218: one provider-keyed claim, renew, finish path for every runner (including Antigravity)."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from apps.issues import connector
from core.chat import lanes
from core.chat import routes as chat_routes
from core.chat.builds import Builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class Studio218RunnerPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "runner.db"))
        self.db.init()
        self.user = set_current_user_id(1)
        self.builds = Builds(self.db, ChatStore(self.db), dispatch=lambda *_: None)
        self.saved_routes_state = dict(chat_routes._setup)
        chat_routes._setup["db"] = self.db
        chat_routes._setup["dispatch"] = lambda *_: None

    def tearDown(self):
        chat_routes._setup.clear()
        chat_routes._setup.update(self.saved_routes_state)
        reset_current_user_id(self.user)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def queued(self, lane=lanes.ANTIGRAVITY):
        build = self.builds.start(self.builds.chats.create("runner test")["id"], "work")
        self.builds._set(build["id"], status="queued", builder_lane=lane)
        return self.builds._row(build["id"])

    def test_studio_218_any_configured_provider_claims_renews_and_is_fenced(self):
        build = self.queued()
        claimed = self.builds.runner_claim(lanes.ANTIGRAVITY, "worker-1", "gemini")
        self.assertEqual(claimed["id"], build["id"])
        self.assertTrue(self.builds.runner_renew(lanes.ANTIGRAVITY, build["id"], claimed["lease_token"], "worker-1"))
        self.assertFalse(self.builds.runner_renew(lanes.ANTIGRAVITY, build["id"], "wrong", "worker-1"))
        self.assertFalse(self.builds.runner_renew(lanes.ANTIGRAVITY, build["id"], claimed["lease_token"], "worker-2"))

    def test_antigravity_claims_unassigned_queue_items_and_respects_pause(self):
        build = self.queued(lane="")
        self.builds.change_runner_pause(1, lanes.ANTIGRAVITY, "set", "manual", "curtis", "pause", "web",
                                        expires_at=time.time() + 3600)
        self.assertIsNone(self.builds.runner_claim(lanes.ANTIGRAVITY, "ag-1"))
        # Clearing wakes the queue immediately. Keep Claude from taking this unassigned job first.
        self.builds.set_setting(1, "paused_until", time.time() + 3600)
        self.builds.change_runner_pause(1, lanes.ANTIGRAVITY, "clear", "manual", "curtis", "resume", "web")
        claimed = self.builds.runner_claim(lanes.ANTIGRAVITY, "ag-1", "antigravity")
        self.assertEqual(claimed["id"], build["id"])
        self.assertEqual(claimed["builder_lane"], lanes.ANTIGRAVITY)

    def report_model(self, claim, requested, actual, company, **changes):
        from tests.test_antigravity_worker import worker

        data = worker.token_usage_payload({"model_id": actual}, requested, "completed", 1)
        self.assertEqual(data["provider"], company)
        data.update(changes)
        with mock.patch.object(chat_routes, "builds", return_value=self.builds), \
                mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "token"}):
            return chat_routes.build_token_usage(claim["id"], data, "token", claim["claimed_by_worker"],
                                                 claim["lease_token"])

    def test_antigravity_identity_follows_the_attempt_even_across_retries(self):
        build = self.queued()
        first = self.builds.runner_claim("antigravity", "one", "gemini-test (configured)")
        self.assertTrue(self.report_model(first, "gemini-test", "claude-test", "anthropic")["saved"])
        self.assertFalse(self.report_model(first, "gemini-test", "claude-test", "anthropic")["saved"])
        self.assertTrue(self.builds.runner_release("antigravity", build["id"], first["lease_token"], "one"))
        second = self.builds.runner_claim("antigravity", "two", "claude-test (configured)")
        self.assertEqual(self.report_model(first, "gemini-test", "gemini-test", "google").status_code, 409)
        self.assertTrue(self.report_model(second, "claude-test", "gpt-test", "openai")["saved"])
        self.assertEqual(self.builds._row(build["id"])["runner_model"], "gpt-test")
        self.builds.record_runner(build["id"], "antigravity", "reply-guess")
        bars = self.builds.timeline(1)["builds"]
        self.assertCountEqual([(b["builder"], b["requested_model"], b["runner_model"]) for b in bars],
                              [("antigravity", "gemini-test", "claude-test"),
                               ("antigravity", "claude-test", "gpt-test")])
        self.assertNotIn(first["lease_token"], str(bars))

    def test_antigravity_rejects_mismatched_stale_and_ambiguous_evidence(self):
        build = self.queued()
        claim = self.builds.runner_claim("antigravity", "one", "gemini-test (configured)")
        args = ("gemini-test", "claude-test", "anthropic")
        self.assertEqual(self.report_model(dict(claim, claimed_by_worker="two"), *args).status_code, 409)
        for override in ({"source_kind": "response"}, {"requested_model": "gemini-other"},
                         {"runner": "other"}):
            self.assertFalse(self.report_model(claim, *args, **override)["saved"])
        self.builds._set(build["id"], lease_until=time.time() - 5)
        self.assertFalse(self.report_model(claim, *args)["saved"])
        self.builds._set(build["id"], lease_until=time.time() + 60)
        self.assertTrue(self.report_model(claim, *args)["saved"])
        self.report_model(claim, "gemini-test", "gpt-test", "openai")
        self.assertFalse(self.report_model(claim, *args)["saved"])
        self.builds._finish_execution(build["id"], "completed")
        self.assertFalse(self.report_model(claim, *args)["saved"])
        self.assertEqual(self.builds.timeline(1)["builds"][0]["runner_model"], "not reported")

    def test_independent_review_excludes_every_actual_builder_on_the_same_pull(self):
        build = self.queued()
        self.builds._set(build["id"], pull_request=49, github_pr=50)
        for actual, company in (("claude-test", "anthropic"), ("gpt-test", "openai")):
            claim = self.builds.runner_claim("antigravity", "one", "gemini-test (configured)")
            self.assertTrue(self.report_model(claim, "gemini-test", actual, company)["saved"])
            self.builds.runner_release("antigravity", build["id"], claim["lease_token"], "one")
        self.builds._set(build["id"], status="replied")
        other = self.queued()
        self.builds._set(other["id"], pull_request=50, repo="example/other", status="replied")
        followup = self.builds.start(build["chat_id"], "review")
        packet = self.builds.for_run(followup["id"])
        self.assertEqual(packet["independent_review_limits"], [{
            "pull_request": 50, "excluded_lanes": ["antigravity", "claude", "claude_duet", "codex"],
            "excluded_companies": ["anthropic", "openai"], "identity_unknown": False}])
        self.assertNotIn(claim["lease_token"], str(packet))
        self.assertIn("exact current commit", packet["instructions"])
        self.assertEqual(self.builds._antigravity_reviews({"user_id": 2, "id": 500}, {50}), [])
        # A pre-PR attempt can have only a work reference. It still counts on a later push.
        self.builds._set(other["id"], pull_request=None, repo="")
        with mock.patch.object(self.builds, "_refresh"):
            self.builds._save_work(other, "test-branch", 50, "")
        self.assertTrue(self.builds.for_run(followup["id"])["independent_review_limits"][0]["identity_unknown"])

    def test_unverified_attempt_blocks_review_even_with_a_configured_or_reply_model(self):
        build = self.queued()
        self.builds.runner_claim("antigravity", "one", "gemini-test (configured)")
        self.builds._set(build["id"], pull_request=51, runner_model="claude-test")
        limit, = self.builds._antigravity_reviews({"id": 500, "user_id": 1}, {51})
        self.assertTrue(limit["identity_unknown"])
        self.assertEqual(limit["excluded_lanes"], ["antigravity"])
        self.assertEqual(limit["excluded_companies"], [])
        mixed = lanes.antigravity_review_limits(52, [("antigravity", "gemini-test"), ("codex", None),
                                                     ("antigravity", "claude-test (configured)")])
        self.assertEqual(mixed["excluded_companies"], ["google", "openai"])
        self.assertTrue(mixed["identity_unknown"])

    def test_studio_218_provider_slot_limit_is_rechecked_for_each_claim(self):
        first = self.queued()
        second = self.queued()
        third = self.queued()
        self.assertEqual(self.builds.runner_claim(lanes.ANTIGRAVITY, "worker-1")["id"], first["id"])
        self.assertEqual(self.builds.runner_claim(lanes.ANTIGRAVITY, "worker-2")["id"], second["id"])
        self.assertIsNone(self.builds.runner_claim(lanes.ANTIGRAVITY, "worker-3"))
        self.assertEqual(self.builds._row(third["id"])["status"], "queued")

    def test_studio_218_collision_gate_blocks_overlapping_claim(self):
        first = self.queued()
        second = self.queued()
        self.builds._conn().execute("UPDATE dieter_chat_builds SET chat_id=? WHERE id=?",
                                    (first["chat_id"], second["id"]))
        self.builds._set(first["id"], status="working", claimed_by_worker="other",
                         lease_token="other-attempt", lease_until=10**12)
        self.assertIsNone(self.builds.runner_claim(lanes.ANTIGRAVITY, "worker-2"))
        self.assertEqual(self.builds._row(second["id"])["status"], "queued")

    def test_studio_218_codex_attempt_renews_and_finishes_with_authentic_identity(self):
        build = self.queued(lane=lanes.CODEX)
        self.builds._set(build["id"], builder_lane="codex", model="codex", status="working",
                         claimed_by_worker="slot-1", lease_token="attempt-1", lease_until=10**12)
        with mock.patch.object(connector, "_admin"), mock.patch.object(connector, "_duet_builds",
                                                                      return_value=self.builds), \
                mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "token"}), \
                mock.patch("core.chat.builds.token_ok", return_value=True):
            renewed = connector.runner_renew({"provider": "codex", "build_id": build["id"],
                                              "lease_token": "attempt-1", "worker_id": "slot-1"})
            self.assertEqual(renewed["build_id"], build["id"])
            finished = connector.runner_finish({"provider": "codex", "build_id": build["id"],
                                                "lease_token": "attempt-1", "worker_id": "slot-1",
                                                "result": {"reply": "done", "title": "Done", "what": "Done"}})
        self.assertTrue(finished["completed"])
        self.assertEqual(finished["status"], "replied")

    def test_studio_218_expired_attempt_cannot_renew_or_finish(self):
        build = self.queued()
        self.builds._set(build["id"], status="working", claimed_by_worker="worker-1",
                         lease_token="expired", lease_until=1)
        self.assertFalse(self.builds.runner_renew(lanes.ANTIGRAVITY, build["id"], "expired", "worker-1"))
        with mock.patch.object(connector, "_admin"), mock.patch.object(connector, "_duet_builds",
                                                                      return_value=self.builds):
            with self.assertRaises(connector.ToolError):
                connector.runner_finish({"provider": lanes.ANTIGRAVITY, "build_id": build["id"],
                                         "lease_token": "expired", "worker_id": "worker-1", "result": {}})

    def test_studio_218_dispatched_provider_cannot_claim(self):
        build = self.queued(lane="claude")
        self.assertIsNone(self.builds.runner_claim("claude", "worker-1"))
        self.assertEqual(self.builds._row(build["id"])["status"], "queued")

    def test_studio_218_capability_release_is_not_offered_to_same_provider(self):
        build = self.queued()
        claimed = self.builds.runner_claim(lanes.ANTIGRAVITY, "worker-1")
        self.assertTrue(self.builds.runner_release(lanes.ANTIGRAVITY, build["id"], claimed["lease_token"], "worker-1",
                                                   "needs the laptop", capability=True))
        self.assertIsNone(self.builds.runner_claim(lanes.ANTIGRAVITY, "worker-2"))

    def test_studio_218_duet_tools_remain_aliases_to_shared_lease(self):
        with mock.patch.object(connector, "_admin"), mock.patch.object(connector, "_duet_builds",
                                                                      return_value=self.builds):
            self.assertFalse(connector.runner_claim({"provider": "missing", "worker_id": "w"})["claimed"])
        source = (Path(__file__).parents[1] / "apps" / "issues" / "connector.py").read_text(encoding="utf-8")
        for name in ("studio_duet_claim", "studio_duet_progress", "studio_duet_complete", "studio_duet_release"):
            self.assertIn(name, source)

    def test_studio_218_worker_and_cloud_workflow_use_provider_path(self):
        root = Path(__file__).parents[1]
        worker = (root / "scripts" / "codex_build_worker.py").read_text(encoding="utf-8")
        workflow = (root / ".github" / "workflows" / "claude-chat.yml").read_text(encoding="utf-8")
        reply = (root / ".github" / "scripts" / "dieter_chat.py").read_text(encoding="utf-8")
        self.assertIn("/chat/api/runners/codex/claim", worker)
        self.assertIn("DIETER_RUNNER_PROVIDER: claude", workflow)
        self.assertIn('"/finish"', reply)


if __name__ == "__main__":
    unittest.main()
