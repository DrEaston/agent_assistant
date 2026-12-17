"""Deadlock recovery for stale Codex builds and independent reviews (Studio #254)."""

import time
from pathlib import Path
from unittest import mock

from core.chat import builds as builds_module
from core.coordination.pr_reviews import OVERDUE, PRReviews
from tests.test_studio_180 import _Setup


class Studio254DeadlockTests(_Setup):
    def test_studio_254_two_live_but_stale_slots_release_and_four_reviews_run(self):
        """Reproduce Dec. 15: laptop heartbeats cannot hide silent builds, and reviews use their reserved worker."""
        self.two_slots()
        self.assertIsNone(self.work("pc/slot-1", slots=2)["build"])
        self.assertIsNone(self.work("pc/slot-2", slots=2)["build"])
        builds = [self.start(), self.start()]
        leases = [self.work(f"pc/slot-{slot}", slots=2) for slot in (1, 2)]
        self.assertEqual([item["build"] for item in leases], [item["id"] for item in builds])

        now = time.time()
        stale = now - builds_module.PROGRESS_STALE_SECONDS - 1
        for build in builds:
            # The PC stopped reporting work: no heartbeat or progress for over 20 minutes.
            self.db.connect().execute(
                "UPDATE dieter_chat_builds SET updated_at=?,progress_at=?,lease_until=? WHERE id=?",
                (now, stale, now + 600, build["id"]))
        self.db._commit()
        self.assertEqual(self.builds.revoke_stale_codex(1, now), [item["id"] for item in builds])
        self.assertTrue(all(self.builds._row(item["id"])["status"] == "stopped" for item in builds))
        self.assertTrue(all("no worker heartbeat for 20 minutes" in self.chats.messages(item["chat_id"])[-1]["text"]
                            for item in builds))

        reviews = PRReviews(self.db)
        allowance = {"availability": "current", "remaining_percent": 90, "reserve_percent": 20,
                     "review_used_percent": 0, "observed_at": now}
        claimed = []
        for offset in range(4):
            pr, sha = 800 + offset, format(offset + 1, "040x")
            chat_id = self.chats.create(f"Review {offset}")["id"]
            self.db.connect().execute(
                "INSERT INTO dieter_chat_builds (chat_id,user_id,request,status,pull_request,builder_lane,model," 
                "report_id,created_at,updated_at) VALUES (?,1,'review','replied',?,'claude','claude',?,?,?)",
                (chat_id, pr, self.report(), now, now))
            self.db._commit()
            reviews.check(pr, sha, "high", ["build system"])
        for offset in range(4):
            task = reviews.claim("codex", "pc/review", allowance)["task"]
            self.assertIsNotNone(task)
            claimed.append(task["pr"])
            reviews.submit(task["pr"], task["head_sha"], "codex", "pass", ["diff and tests"],
                           "The exact head is safe.", reviewer_id="pc/review")
        self.assertEqual(claimed, [800, 801, 802, 803])

    def test_studio_254_expired_lease_releases_even_after_recent_progress(self):
        self.assertIsNone(self.work("pc")["build"])
        build = self.start()
        claimed = self.work("pc")
        self.builds.add_progress(build["id"], "Tests are running")
        now = time.time()
        self.db.connect().execute("UPDATE dieter_chat_builds SET lease_until=? WHERE id=?", (now - 1, build["id"]))
        self.db._commit()

        self.assertEqual(self.builds.revoke_stale_codex(1, now), [build["id"]])
        self.assertIn("lease expired", self.chats.messages(build["chat_id"])[-1]["text"])
        self.assertIsNotNone(self.builds.fence(build["id"], "pc", claimed["attempt"]))

    def test_studio_254_alerts_after_thirty_minutes(self):
        self.assertEqual(OVERDUE, 30 * 60)

    def test_studio_254_heartbeat_renews_the_lease_so_a_working_build_is_kept(self):
        self.assertIsNone(self.work("pc")["build"])
        build = self.start()
        claimed = self.work("pc")
        now = time.time()
        self.db.connect().execute("UPDATE dieter_chat_builds SET lease_until=? WHERE id=?", (now + 5, build["id"]))
        self.db._commit()
        self.builds.update(build["id"], status="working", worker_id="pc", attempt=claimed["attempt"])
        self.assertGreater(self.builds._row(build["id"])["lease_until"], now + 600)
        self.assertEqual(self.builds.revoke_stale_codex(1, now + 60), [])

    def test_studio_254_g_heartbeats_keep_the_slot_until_the_narration_ceiling(self):
        self.assertIsNone(self.work("pc")["build"])
        build = self.start()
        claimed = self.work("pc")
        start = time.time()
        self.db.connect().execute(
            "UPDATE dieter_chat_builds SET progress_at=?,narration_at=? WHERE id=?",
            (start, start, build["id"]))
        self.db._commit()

        after_25_minutes = start + 25 * 60
        with mock.patch("time.time", return_value=after_25_minutes - 60):
            self.builds.update(build["id"], status="working", worker_id="pc", attempt=claimed["attempt"])
        self.assertEqual(self.builds.revoke_stale_codex(1, after_25_minutes), [])

        after_90_minutes = start + builds_module.NARRATION_STALE_SECONDS + 1
        with mock.patch("time.time", return_value=after_90_minutes - 60):
            self.builds.update(build["id"], status="working", worker_id="pc", attempt=claimed["attempt"])
        self.assertEqual(self.builds.revoke_stale_codex(1, after_90_minutes), [build["id"]])
        self.assertIn("no progress update for 90 minutes", self.chats.messages(build["chat_id"])[-1]["text"])

    def test_studio_254_closed_pull_request_leaves_the_review_line(self):
        reviews = PRReviews(self.db)
        reviews.check(585, "a" * 40, "high", ["x"])
        reviews.check(579, "b" * 40, "high", ["x"])
        self.db.connect().execute("UPDATE dieter_pr_risk SET builder_lane='claude'")
        self.db._commit()
        allowance = {"availability": "current", "remaining_percent": 90, "reserve_percent": 20,
                     "review_used_percent": 0, "observed_at": time.time()}
        task = reviews.claim("codex", "pc/review", allowance, is_open=lambda pr: pr != 585)["task"]
        self.assertEqual(task["pr"], 579)
        self.assertEqual([i["pr"] for i in reviews.queue()], [579])

    def test_studio_254_overdue_review_escalates_without_a_push(self):
        from core.chat import routes
        posted = []

        class Coord:
            def __init__(self, db):
                pass
            def post(self, *args, **kwargs):
                posted.append(kwargs)

        with mock.patch.dict(routes._setup, {"db": self.db}), \
                mock.patch("core.coordination.store.CoordinationStore", Coord), \
                mock.patch("core.notify.store.NotifyStore.post") as pushed:
            self.db.connect().execute("INSERT OR REPLACE INTO users (id,email,display_name,password_hash,role,status) "
                                      "VALUES (1,'a@example.com','A','x','admin','active')")
            self.db._commit()
            routes._review_overdue({"pr": 5, "head_sha": "c" * 40, "reasons": ["x"], "report_id": None})
        self.assertTrue(posted)
        pushed.assert_not_called()

    def test_studio_254_idle_reason_summarizes_every_ineligible_build(self):
        self.two_slots()
        self.assertIsNone(self.work("pc/slot-1", slots=2)["build"])
        first, second = self.report(), self.report()
        self.studio._conn()
        self.db.connect().execute("INSERT INTO studio_report_order (report_id,after_json) VALUES (?,?)",
                                  (second, f"[{first}]"))
        self.db._commit()
        build = self.builds.start(self.chats.create("Ordered")["id"], "work", report_id=second)
        self.builds._set(build["id"], model="codex")
        summary = self.builds.codex_slots(1)
        idle = summary[0]["slots"][0]["idle_reason"]
        self.assertTrue(idle.startswith("nothing queued is eligible:"))
        self.assertIn(f"build #{build['id']} for report #{second} waits for report #{first}", idle)

    def test_studio_254_report_page_offers_stop_for_a_queued_build(self):
        template = (Path(__file__).resolve().parents[1] / "apps/issues/templates/studio_report.html").read_text()
        self.assertIn('claude.build.status == "queued"', template)
        self.assertIn('action="/apps/issues/{{ report.id }}/stop-build"', template)

