"""Studio #297: generic pull-lane work remains unassigned until a runner claims it."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from apps.issues.store import StudioStore
from core.chat import build_caps, lanes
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
                         (lanes.ANTIGRAVITY, "gemini-test (configured)"))
        # A claim happens before the CLI runs, even for legacy workers sending a bare model ID.
        attempt = self.builds._conn().execute(
            "SELECT requested_model,observed_model FROM dieter_build_executions WHERE build_id=?",
            (build["id"],)).fetchone()
        self.assertEqual(tuple(attempt), ("gemini-test", None))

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

    def test_unverified_antigravity_flags_cannot_authorize_pc_work(self):
        b = self.builds
        build = self.queued_report(["pc_repo"])
        caps = {"worker_id": "desktop/antigravity-1", "machine": "desktop", "attempts": True,
                "on_pc": True, "gpu": True, "dieter_repo": True, "dieter_connector": True,
                "local_repos": ["dieter-research"]}
        for requirement in ("pc_repo", "needs_gpu", "dieter_connector"):
            with self.subTest(requirement=requirement):
                self.studio.set_execution_requirements(build["report_id"], [requirement])
                self.assertFalse(b.runner_may_claim(build, lanes.ANTIGRAVITY, caps))
                self.assertIsNone(b.runner_work(lanes.ANTIGRAVITY, caps)["build"])
                self.assertEqual(b._row(build["id"])["status"], "queued")
        self.assertEqual(b._conn().execute("SELECT count(*) FROM dieter_daily_starts").fetchone()[0], 0)
        self.assertTrue(b.antigravity_alive(1))
        self.studio.set_execution_requirements(build["report_id"], ["pc_repo"])
        self.assertFalse(b.can_run(build, lanes.ANTIGRAVITY))
        self.assertEqual(b.runner_claim(lanes.CODEX, "desktop/slot-1")["id"], build["id"])

    def test_new_local_requirement_blocks_repeat_poll_for_existing_lease(self):
        b = self.builds
        build = self.queued_report()
        caps = {"worker_id": "desktop/antigravity-1", "on_pc": True, "local_repos": ["dieter-research"]}
        claimed = b.runner_work(lanes.ANTIGRAVITY, caps)
        self.assertEqual(claimed["build"], build["id"])
        self.assertTrue(claimed["attempt"])
        # A project can move after admission. Never return its slug or lease on a repeat poll.
        b._conn().execute("CREATE TABLE IF NOT EXISTS assistant_project_home "
                          "(user_id INTEGER, project_id INTEGER, lives_in TEXT)")
        b._conn().execute("INSERT INTO assistant_project_home (user_id,project_id,lives_in) "
                          "VALUES (1, 42, 'local:dieter-research')")
        b._set(build["id"], project_id=42)
        self.assertEqual(b.runner_work(lanes.ANTIGRAVITY, caps), {"build": None, "repo": ""})
        self.assertFalse(b.runner_may_claim(b._row(build["id"]), lanes.ANTIGRAVITY, caps))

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

    def test_daily_caps_schedule_edits_and_manual_starts(self):
        b = self.builds
        limits = dict(build_caps.DEFAULTS, codex=0, antigravity=0)
        build_caps.save(b, 1, "scheduled", limits)
        with mock.patch.object(b, "_local_day", return_value="2027-01-08"):
            self.assertFalse(build_caps.policy(b, 1)["active"])
        with mock.patch.object(b, "_local_day", return_value="2027-01-09"):
            row = self.queued_report()
            self.assertIsNone(b.runner_claim(lanes.CODEX, "desktop"))
            self.assertIsNone(b.runner_claim(lanes.ANTIGRAVITY, "other"))
            b._set(row["id"], manual_start=1)
            claimed = b.runner_claim(lanes.CODEX, "desktop")
            self.assertEqual(claimed["queued_at"], row["created_at"])
            self.assertEqual(b._conn().execute("SELECT manual FROM dieter_daily_starts").fetchone()[0], 1)
            build_caps.save(b, 1, "off", limits)
            self.assertTrue(build_caps.room(b, row, lanes.CODEX))
            with self.assertRaises(ValueError):
                build_caps.save(b, 1, "on", dict(limits, codex=-1))

    def test_capped_codex_shares_and_repeated_poll_counts_once(self):
        b = self.builds
        row = self.queued_report()
        b._set(row["id"], builder_lane=lanes.CODEX)
        build_caps.save(b, 1, "on", dict(build_caps.DEFAULTS, codex=0, antigravity=1))
        self.assertIsNone(b.runner_claim(lanes.CODEX, "desktop"))
        for _ in range(2):
            self.assertEqual(b.runner_claim(lanes.ANTIGRAVITY, "other")["id"], row["id"])
        self.assertFalse(build_caps.room(b, row, lanes.ANTIGRAVITY))
        self.assertEqual(b._conn().execute("SELECT count(*) FROM dieter_daily_starts").fetchone()[0], 1)
        with mock.patch.object(b, "_local_day", return_value="2099-01-01"):
            self.assertTrue(build_caps.room(b, row, lanes.ANTIGRAVITY))

    def test_failed_dispatch_returns_the_last_slot(self):
        b = self.builds
        build_caps.save(b, 1, "on", dict(build_caps.DEFAULTS, claude=1))
        row = self.queued_report()
        b.dispatch = mock.Mock(side_effect=RuntimeError("dispatch unavailable"))
        with self.assertRaises(RuntimeError):
            b._send(row["id"])
        self.assertTrue(build_caps.room(b, row, lanes.CLAUDE))

    def test_only_one_dispatch_can_take_the_last_daily_start(self):
        b = self.builds
        build_caps.save(b, 1, "on", dict(build_caps.DEFAULTS, claude=1))
        rows = [self.queued_report(), self.queued_report()]
        barrier = threading.Barrier(2)
        results = []

        def dispatch(row):
            barrier.wait()
            results.append(b._send(row["id"]))

        threads = [threading.Thread(target=dispatch, args=(row,)) for row in rows]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertCountEqual(results, [False, True])

    def interrupted(self, requirements=()):
        build = self.queued_report(requirements)
        claimed = self.builds.runner_claim(lanes.CODEX, "desktop/slot-1")
        self.assertEqual(claimed["id"], build["id"])
        self.builds.update(build["id"], status="failed", reply="Limit", plan_limit=True,
                           worker_id="desktop/slot-1", attempt=claimed["lease_token"])
        return claimed

    def test_limit_waits_silently_then_resumes_without_a_second_move(self):
        b = self.builds
        b.pause_antigravity(1)
        original = self.interrupted()
        number = original["id"]
        self.assertEqual(b._row(number)["status"], "queued")
        self.assertFalse(b._row(number)["failure_reason"])
        self.assertIsNone(b.update(number, reply="late", worker_id="desktop/slot-1",
                                   attempt=original["lease_token"]))
        self.assertIsNone(b.runner_claim(lanes.ANTIGRAVITY, "other"))
        b.set_setting(1, "antigravity_paused_until", 0)
        second = b.runner_claim(lanes.ANTIGRAVITY, "other")
        self.assertEqual(second["id"], number)
        self.assertEqual(second["transfer_day"], b._local_day())
        b.set_setting(1, "codex_paused_until", 0)
        b.update(number, status="failed", plan_limit=True, worker_id="other", attempt=second["lease_token"])
        self.assertIsNone(b.runner_claim(lanes.CODEX, "desktop/slot-1"))
        self.assertEqual(b._row(number)["builder_lane"], lanes.ANTIGRAVITY)
        with mock.patch.object(b, "_local_day", return_value="2099-01-02"):
            self.assertEqual(b.runner_claim(lanes.CODEX, "desktop/slot-1")["id"], number)

    def test_pc_overflow_waits_for_codex_even_with_pc_capable_alternative(self):
        b = self.builds
        original = self.interrupted(["pc_repo"])
        b.set_setting(1, "paused_until", 0)
        self.assertIsNone(b.share_backlog(1))
        self.assertIsNone(b.runner_claim(lanes.ANTIGRAVITY, "other", capabilities={"on_pc": True}))
        b.set_setting(1, "codex_paused_until", 0)
        self.assertEqual(b.runner_claim(lanes.CODEX, "desktop/slot-1")["id"], original["id"])

    def test_claude_claim_excludes_another_runner_and_preserves_work(self):
        b = self.builds
        original = self.interrupted()
        b.set_setting(1, "paused_until", 0)
        self.assertEqual(b.share_backlog(1), original["id"])
        self.assertIsNone(b.runner_claim(lanes.ANTIGRAVITY, "other"))
        self.assertEqual(b._row(original["id"])["builder_lane"], lanes.CLAUDE)
        self.assertIsNone(b.update(original["id"], reply="late", worker_id="desktop/slot-1",
                                   attempt=original["lease_token"]))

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
