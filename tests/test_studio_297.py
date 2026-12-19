"""Studio #297: generic pull-lane work remains unassigned until a runner claims it."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from apps.issues.store import StudioStore
from core.chat import lanes
from core.chat.builds import Builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class GenericRunnerClaimTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.path = Path(self.tmp.name) / "claims.db"
        self.db = Database(str(self.path))
        self.db.init()
        self.user = set_current_user_id(1)
        self.builds = Builds(self.db, ChatStore(self.db), dispatch=lambda *_: None)
        self.studio = StudioStore(self.db)
        self.studio._conn()

    def tearDown(self):
        reset_current_user_id(self.user)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report(self, requirements=()):
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title, raw_feedback, user_id, status) "
            "VALUES ('Synthetic', 'Test', 1, 'open')")
        self.db._commit()
        if requirements:
            self.studio.set_execution_requirements(cur.lastrowid, requirements)
        return cur.lastrowid

    def queued_report(self, requirements=()):
        report = self.report(requirements)
        chat = self.builds.chats.create("runner claim")
        self.builds.set_setting(1, "paused_until", str(10**12))
        with mock.patch("core.chat.builds.ready", return_value=[]), \
                mock.patch.object(self.builds, "codex_alive", return_value=True), \
                mock.patch.object(self.builds, "preferred_provider", return_value=lanes.CODEX):
            return self.builds.start(chat["id"], "work", report_id=report, area="builds", studio_start=True)

    def test_generic_queue_is_unassigned_and_antigravity_claim_records_the_winner(self):
        build = self.queued_report()
        self.assertEqual((build["status"], build["model"], build["builder_lane"]),
                         ("queued", lanes.CODEX, ""))

        claimed = self.builds.runner_claim(lanes.ANTIGRAVITY, "antigravity/slot-1", "gemini-test")

        self.assertEqual(claimed["id"], build["id"])
        self.assertEqual((claimed["builder_lane"], claimed["runner_model"]),
                         (lanes.ANTIGRAVITY, "gemini-test"))

    def test_codex_can_claim_the_same_unassigned_generic_queue(self):
        build = self.queued_report()

        claimed = self.builds.runner_claim(
            lanes.CODEX, "codex/slot-1", "gpt-test", {"dieter_repo": True, "slots": 1})

        self.assertEqual(claimed["id"], build["id"])
        self.assertEqual(claimed["builder_lane"], lanes.CODEX)

    def test_antigravity_without_pc_capability_cannot_claim_pc_only_work(self):
        build = self.queued_report(["pc_repo"])
        self.assertEqual(build["builder_lane"], "")

        claimed = self.builds.runner_claim(
            lanes.ANTIGRAVITY, "antigravity/slot-1", "gemini-test", {"dieter_repo": True})

        self.assertIsNone(claimed)
        self.assertEqual(self.builds._row(build["id"])["status"], "queued")

    def test_pc_capable_antigravity_can_claim_pc_work_via_runner_work(self):
        build = self.queued_report(["pc_repo"])

        got = self.builds.runner_work(
            lanes.ANTIGRAVITY,
            {"worker_id": "laptop/antigravity-1", "model": "claude-sonnet-5-5-high",
             "dieter_repo": True, "on_pc": True, "attempts": True},
        )

        self.assertEqual(got["build"], build["id"])
        self.assertTrue(got["attempt"])
        row = self.builds._row(build["id"])
        self.assertEqual((row["status"], row["model"], row["builder_lane"], row["runner_model"]),
                         ("working", lanes.ANTIGRAVITY, lanes.ANTIGRAVITY, "claude-sonnet-5-5-high"))

    def test_auto_assigned_report_lane_does_not_pin_generic_pull_work(self):
        report = self.report()
        self.builds._lanes_table().execute(
            "INSERT OR REPLACE INTO studio_report_lanes (report_id, lane, source) VALUES (?, ?, ?)",
            (report, lanes.CODEX, "auto"),
        )
        self.db._commit()
        chat = self.builds.chats.create("auto lane")
        self.builds.set_setting(1, "paused_until", str(10**12))
        with mock.patch("core.chat.builds.ready", return_value=[]), \
                mock.patch.object(self.builds, "codex_alive", return_value=True), \
                mock.patch.object(self.builds, "preferred_provider", return_value=lanes.CODEX):
            build = self.builds.start(chat["id"], "work", report_id=report, area="builds", studio_start=True)

        self.assertEqual(build["builder_lane"], "")
        claimed = self.builds.runner_claim(lanes.ANTIGRAVITY, "antigravity/slot-1", "claude-sonnet-5-5-high")
        self.assertEqual(claimed["id"], build["id"])
        self.assertEqual(claimed["builder_lane"], lanes.ANTIGRAVITY)

    def test_explicitly_pinned_report_lane_stays_exclusive(self):
        report = self.report()
        self.builds._lanes_table().execute(
            "INSERT OR REPLACE INTO studio_report_lanes (report_id, lane, source) VALUES (?, ?, ?)",
            (report, lanes.CODEX, "curtis"),
        )
        self.db._commit()
        chat = self.builds.chats.create("pinned lane")
        self.builds.set_setting(1, "paused_until", str(10**12))
        with mock.patch("core.chat.builds.ready", return_value=[]), \
                mock.patch.object(self.builds, "codex_alive", return_value=True), \
                mock.patch.object(self.builds, "preferred_provider", return_value=lanes.CODEX):
            build = self.builds.start(chat["id"], "work", report_id=report, area="builds", studio_start=True)

        self.assertEqual(build["builder_lane"], lanes.CODEX)
        self.assertIsNone(self.builds.runner_claim(lanes.ANTIGRAVITY, "antigravity/slot-1", "gemini-test"))

    def test_antigravity_heartbeat_fence_and_plan_limit_handoff(self):
        build = self.queued_report()
        claimed = self.builds.runner_work(
            lanes.ANTIGRAVITY,
            {"worker_id": "laptop/antigravity-1", "model": "claude-sonnet-5-5-high",
             "dieter_repo": True, "on_pc": True, "attempts": True},
        )
        attempt = claimed["attempt"]

        # Heartbeat from owning worker/attempt succeeds; wrong attempt is fenced.
        self.assertIsNone(self.builds.fence(build["id"], "laptop/antigravity-1", attempt))
        self.assertIsNotNone(self.builds.fence(build["id"], "laptop/antigravity-1", "wrong-token"))
        updated = self.builds.update(build["id"], status="working", worker_id="laptop/antigravity-1", attempt=attempt)
        self.assertIsNotNone(updated)

        # Quota failure pauses only Antigravity and re-queues unassigned so Codex can take over.
        before_claude_pause = self.builds.paused_until(1)
        self.builds.update(
            build["id"], status="failed", reply="quota hit", plan_limit=True,
            worker_id="laptop/antigravity-1", attempt=attempt,
        )
        row = self.builds._row(build["id"])
        self.assertEqual((row["status"], row["builder_lane"], row["claimed_by_worker"]), ("queued", "", ""))
        self.assertGreater(self.builds.antigravity_paused_until(1), 0)
        self.assertEqual(self.builds.paused_until(1), before_claude_pause)
        self.assertEqual(self.builds.codex_paused_until(1), 0)

        # Codex reclaims the build; Studio Now timeline keeps attempt 1 in Antigravity and attempt 2 in Codex.
        reclaimed = self.builds.runner_claim(lanes.CODEX, "laptop/slot-1", "gpt-test", {"dieter_repo": True, "slots": 1})
        self.assertIsNotNone(reclaimed)
        self.builds.update(build["id"], status="working", worker_id="laptop/slot-1", attempt=reclaimed["lease_token"])
        bars = [item for item in self.builds.timeline(1)["builds"] if item["build_id"] == build["id"]]
        self.assertEqual([bar["builder"] for bar in bars], [lanes.ANTIGRAVITY, lanes.CODEX])

    def test_two_pull_lanes_racing_have_exactly_one_winner(self):
        build = self.queued_report()
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def claim(provider):
            database = Database(str(self.path))
            database.init()
            token = set_current_user_id(1)
            runner = Builds(database, ChatStore(database), dispatch=lambda *_: None)
            try:
                barrier.wait()
                results.append(runner.runner_claim(provider, provider + "/slot-1",
                                                   capabilities={"dieter_repo": True}))
            except Exception as exc:  # surfaced below after both threads have joined
                errors.append(exc)
            finally:
                reset_current_user_id(token)
                if database.conn:
                    database.conn.close()

        threads = [threading.Thread(target=claim, args=(provider,))
                   for provider in (lanes.CODEX, lanes.ANTIGRAVITY)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        winners = [row for row in results if row and row["id"] == build["id"]]
        self.assertEqual(len(winners), 1)
        self.assertIn(winners[0]["builder_lane"], (lanes.CODEX, lanes.ANTIGRAVITY))


if __name__ == "__main__":
    unittest.main()
