"""Studio #217 (Curtis, Dec 15 8:04 PM: "There was no button to assign you. Fix it so you get work").

When the laptop has more queued builds than free slots, an idle lane takes the next one it can do: Claude Duet through
its claim, Claude Code through Always on. A queued Duet build that can't start yet no longer blocks Duet, each lane's
reserve still holds, and Curtis's own lane pick on a report's page is the only pin. The Builder picker sits at the top
of a report's page, where he can find it."""

import time
import unittest
from pathlib import Path
from unittest import mock

from core.chat import lanes
from core.usage_monitor import UsageMonitor
from tests.test_studio_163 import Studio163AutomaticDuetTests as _Base


class Studio217ShareTests(unittest.TestCase):
    setUp, tearDown = _Base.setUp, _Base.tearDown
    report = _Base.report

    def credit(self, spent=2):
        now = time.time()
        UsageMonitor(self.db).record_snapshot(1, {
            "provider": "anthropic", "source_kind": "connector_agent", "product": "claude_duet",
            "usage_kind": "credit_spend", "product_pool": "Claude Duet credit", "period_kind": "credits",
            "spend_amount": spent, "currency": "USD", "availability": "current", "observed_at": now,
            "reset_at": now + 86400})

    def busy_laptop(self):
        """A live laptop with one slot, already working on a build."""
        self.builds.codex_checkin({"worker_id": "pc", "dieter_repo": True})
        report = self.report("Already on the laptop", area="Kitchen")
        build = self.builds.start(self.chats.create("busy")["id"], "work", report_id=report["id"], area="Kitchen")
        self.builds._set(build["id"], status="working", model=lanes.CODEX, builder_lane=lanes.CODEX,
                         claimed_by_worker="pc", lease_until=time.time() + 3600)
        self.assertTrue(self.builds._codex_cannot_start(1))
        self.sent.clear()

    def waiting(self, title, area="Music", requirements=()):
        report = self.report(title, area, requirements)
        build = self.builds.start(self.chats.create(title)["id"], "work", report_id=report["id"], area=area)
        self.builds._set(build["id"], status="queued", model=lanes.CODEX, builder_lane=lanes.CODEX,
                         claimed_by_worker="")
        self.sent.clear()
        return report, self.builds._row(build["id"])

    def stuck_duet_build(self):
        """A Duet build that can't start yet (here: its report isn't in Duet's lane), like #253's chained check."""
        report = self.report("Waiting for its turn", area="Trainer")
        build = self.builds.start(self.chats.create("stuck")["id"], "work", report_id=report["id"], area="Trainer")
        self.builds._set(build["id"], status="queued", model=lanes.CLAUDE_DUET, builder_lane=lanes.CLAUDE_DUET)
        return self.builds._row(build["id"])

    def test_studio_217_queued_duet_build_that_cannot_start_does_not_block_the_backlog(self):
        self.credit()
        self.busy_laptop()
        stuck = self.stuck_duet_build()
        _, waiting = self.waiting("Behind a full laptop")
        row = self.builds.duet_claim("duet-worker-1")
        self.assertEqual(row["id"], waiting["id"])
        self.assertEqual(row["builder_lane"], lanes.CLAUDE_DUET)
        self.assertEqual(self.builds._row(stuck["id"])["status"], "queued")

    def test_studio_217_duet_keeps_its_reserve_when_taking_the_backlog(self):
        self.credit(spent=480)  # $20 left of $500, under the $25 reserve
        self.busy_laptop()
        _, waiting = self.waiting("Behind a full laptop")
        self.assertIsNone(self.builds.duet_claim("duet-worker-1"))
        self.assertEqual(self.builds._row(waiting["id"])["builder_lane"], lanes.CODEX)

    def test_studio_217_claude_code_takes_the_next_build_from_a_full_laptop(self):
        self.busy_laptop()
        _, waiting = self.waiting("Behind a full laptop")
        self.assertEqual(self.builds.share_backlog(1), waiting["id"])
        row = self.builds._row(waiting["id"])
        self.assertEqual((row["status"], row["builder_lane"], row["model"]), ("starting", "claude", "claude"))
        self.assertEqual(self.sent, [waiting["id"]])
        self.assertIsNone(self.builds.share_backlog(1))  # one Claude Code build at a time

    def test_studio_217_two_sweeps_at_once_start_only_one_claude_code_build(self):
        self.busy_laptop()
        _, first = self.waiting("First behind a full laptop")
        _, second = self.waiting("Second behind a full laptop")
        real_running = self.builds.running
        snapshot = real_running(1)  # both sweeps looked before either started anything
        # Both sweeps checked the limits and each build's gates before either started anything.
        with mock.patch.object(self.builds, "running", return_value=snapshot), \
                mock.patch.object(self.builds, "_may_take_backlog", return_value=True):
            self.assertEqual(self.builds.share_backlog(1), first["id"])
            self.builds._claude_lane_full = lambda user_id: False  # the second sweep's stale view
            self.assertIsNone(self.builds.share_backlog(1))
        self.assertEqual(self.builds._row(second["id"])["builder_lane"], lanes.CODEX)
        self.assertEqual(self.builds._row(second["id"])["status"], "queued")
        self.assertEqual(self.sent, [first["id"]])

    def test_studio_217_laptop_claim_during_the_move_is_seen_before_moving(self):
        self.busy_laptop()
        _, candidate = self.waiting("Behind a full laptop")
        _, rival = self.waiting("Same area, claimed meanwhile")

        def laptop_claims_meanwhile(build, provider_key, user_id):
            # The laptop takes a build in the same area after share_backlog has listed its candidates.
            self.builds._set(rival["id"], status="working", claimed_by_worker="pc", lease_until=time.time() + 3600)
            return True

        with mock.patch.object(self.builds, "_may_take_backlog", side_effect=laptop_claims_meanwhile):
            self.assertIsNone(self.builds.share_backlog(1))
        row = self.builds._row(candidate["id"])
        self.assertEqual((row["status"], row["builder_lane"]), ("queued", lanes.CODEX))
        self.assertEqual(self.sent, [])

    def test_studio_217_build_started_during_duets_move_is_seen_before_moving(self):
        self.credit()
        self.busy_laptop()
        _, candidate = self.waiting("Behind a full laptop")
        _, rival = self.waiting("Same area, started meanwhile")

        def claude_code_starts_meanwhile(build, provider_key, user_id):
            # Claude Code takes a build in the same area after Duet has listed its candidates (ChatGPT's review 68).
            if build["id"] == candidate["id"]:
                self.builds._set(rival["id"], status="starting", model=lanes.CLAUDE, builder_lane=lanes.CLAUDE)
            return True

        with mock.patch.object(self.builds, "_may_take_backlog", side_effect=claude_code_starts_meanwhile):
            self.assertIsNone(self.builds.duet_claim("duet-worker-1"))
        row = self.builds._row(candidate["id"])
        self.assertEqual((row["status"], row["builder_lane"]), ("queued", lanes.CODEX))

    def test_studio_217_duet_claim_shares_the_reservation_lock(self):
        self.credit()
        self.busy_laptop()
        self.waiting("Behind a full laptop")
        held = []
        real = self.builds._duet_spill_candidates

        def spill(*args):
            # A non-blocking try from another thread fails while Duet is choosing: the lock is held.
            import threading
            result = []

            def try_lock():
                got = self.builds._reservation_lock.acquire(blocking=False)
                if got:
                    self.builds._reservation_lock.release()
                result.append(got)

            thread = threading.Thread(target=try_lock)
            thread.start()
            thread.join()
            held.append(not result[0])
            return real(*args)

        with mock.patch.object(self.builds, "_duet_spill_candidates", side_effect=spill):
            self.assertIsNotNone(self.builds.duet_claim("duet-worker-1"))
        self.assertEqual(held, [True])

    def test_studio_217_claude_code_leaves_work_the_laptop_can_start_now(self):
        self.builds.codex_checkin({"worker_id": "pc", "dieter_repo": True})  # a free slot (Studio #213 holds)
        _, waiting = self.waiting("The laptop has room")
        self.assertIsNone(self.builds.share_backlog(1))
        self.assertEqual(self.builds._row(waiting["id"])["builder_lane"], lanes.CODEX)
        self.assertEqual(self.sent, [])

    def test_studio_217_curtis_lane_pick_and_build_needs_still_decide(self):
        self.credit()
        self.busy_laptop()
        pinned, kept = self.waiting("He chose Codex")
        self.studio.set_builder_lane(pinned["id"], lanes.CODEX)
        _, connector = self.waiting("Needs live data", area="Assistant", requirements=("dieter_connector",))
        self.assertIsNone(self.builds.share_backlog(1))  # Claude Code can't reach live data; the pin holds
        row = self.builds.duet_claim("duet-worker-1")  # Duet has the connector
        self.assertEqual(row["id"], connector["id"])
        self.assertEqual(self.builds._row(kept["id"])["builder_lane"], lanes.CODEX)

    def test_studio_217_builder_picker_is_at_the_top_of_the_report_page(self):
        page = (Path(__file__).resolve().parents[1] / "apps/issues/templates/studio_report.html").read_text()
        builder = page.index('ui.section("Builder")')
        self.assertLess(builder, page.index('ui.section("What was said")'))
        self.assertLess(builder, page.index('ui.section("Questions for you")'))
        self.assertIn('value="claude_duet"', page[builder:page.index('ui.section("What was said")')])


class Studio217WaitingOnReviewTests(unittest.TestCase):
    """Dec 16: every Claude Duet check started #217 again while its PR #590 waited on review, and each run had
    nothing to build. A report whose last build's pull request waits on an independent review isn't ready."""
    setUp, tearDown = _Base.setUp, _Base.tearDown

    def test_studio_217_report_waiting_on_review_is_not_started_again(self):
        from apps.issues import routes

        reports = [{"id": 217, "status": "in_progress", "blocked_by": [], "priority": "normal"},
                   {"id": 218, "status": "in_progress", "blocked_by": [], "priority": "normal"},
                   {"id": 219, "status": "in_progress", "blocked_by": [], "priority": "normal"}]
        builds = {217: {"status": "replied", "running": False, "pull_request": 590},  # waits on review
                  218: {"status": "replied", "running": False, "pull_request": 591},  # review failed: fix it
                  219: {"status": "replied", "running": False, "pull_request": None}}
        fake = mock.Mock()
        fake.reports.return_value = reports
        with mock.patch.object(routes, "store", return_value=fake), \
                mock.patch.object(routes, "claude_state",
                                  side_effect=lambda r: {"pending_approval": False, "build": builds[r["id"]]}), \
                mock.patch.object(routes, "_prs_waiting_on_review", return_value={590}):
            self.assertEqual([r["id"] for r in routes.ready_reports()], [218, 219])

    def test_studio_217_duet_claim_starts_only_a_report_the_picker_would_start(self):
        from apps.issues import connector, routes

        eligible = {217: False, 218: True}  # 217: its pull request waits to be decided
        builds = mock.Mock()
        builds.duet_claim.return_value = None
        builds.report_eligible.side_effect = lambda report_id: eligible[report_id]
        started = []
        with mock.patch.object(connector, "_admin"), \
                mock.patch.object(connector, "_duet_builds", return_value=builds), \
                mock.patch.object(routes, "ready_reports",
                                  return_value=[{"id": 217, "builder_lane": "claude_duet"},
                                                {"id": 218, "builder_lane": "claude_duet"}]), \
                mock.patch.object(routes, "start_report", side_effect=lambda n: started.append(n) or {}):
            connector.duet_claim({"worker_id": "duet-worker-1"})
        self.assertEqual(started, [218])

    def test_studio_217_waiting_list_is_the_unreviewed_high_risk_heads(self):
        from apps.issues import routes
        from core.chat import routes as chat_routes
        from core.coordination.pr_reviews import PRReviews

        with mock.patch.dict(chat_routes._setup, {"db": self.db}):
            reviews = PRReviews(self.db)
            reviews.record_risk(590, "a" * 40, "high")
            reviews.record_risk(592, "b" * 40, "normal")
            self.assertEqual(routes._prs_waiting_on_review(), {590})
            self.db.connect().execute(
                "INSERT INTO dieter_pr_reviews (pr, head_sha, reviewer_role, verdict, created_at) "
                "VALUES (590, ?, 'chatgpt', 'fail', ?)", ("a" * 40, time.time()))
            self.db._commit()
            self.assertEqual(routes._prs_waiting_on_review(), set())  # a failed review lets the fix start


if __name__ == "__main__":
    unittest.main()
