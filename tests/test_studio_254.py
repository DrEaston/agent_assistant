"""Deadlock recovery for stale Codex builds and independent reviews (Studio #254)."""

import time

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
            # The PC is still checking in (updated_at is fresh), but the build has made no actual progress.
            self.db.connect().execute(
                "UPDATE dieter_chat_builds SET updated_at=?,progress_at=?,lease_until=? WHERE id=?",
                (now, stale, now + 600, build["id"]))
        self.db._commit()
        self.assertEqual(self.builds.revoke_stale_codex(1, now), [item["id"] for item in builds])
        self.assertTrue(all(self.builds._row(item["id"])["status"] == "stopped" for item in builds))
        self.assertTrue(all("no progress for 20 minutes" in self.chats.messages(item["chat_id"])[-1]["text"]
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

