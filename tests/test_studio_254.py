"""Deadlock recovery for stale Codex builds and independent reviews (Studio #254)."""

import json
import time
from unittest import mock

from core.chat import builds as builds_module
from core.chat import routes as chat_routes
from core.coordination.pr_reviews import OVERDUE, PRReviews
from core.coordination.store import CoordinationStore
from core.notify.store import NotifyStore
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

    def test_studio_254_owned_worker_updates_renew_the_lease(self):
        self.assertIsNone(self.work("pc")["build"])
        build = self.start()
        claimed = self.work("pc")
        before = self.builds._row(build["id"])["lease_until"]

        with mock.patch("core.chat.builds.time.time", return_value=before - 10):
            self.assertIsNotNone(self.builds.update(build["id"], status="working", worker_id="pc",
                                                    attempt=claimed["attempt"]))
        self.assertGreater(self.builds._row(build["id"])["lease_until"], before)

    def test_studio_254_merged_review_rows_are_not_claimed(self):
        self.builds._conn()
        reviews = PRReviews(self.db)
        now = time.time()
        for pr, state in ((585, "merged"), (590, "open")):
            chat_id = self.chats.create(f"Review {pr}")["id"]
            self.db.connect().execute(
                "INSERT INTO dieter_chat_builds (chat_id,user_id,request,status,pull_request,github_pr,"
                "github_pr_state,builder_lane,model,report_id,created_at,updated_at) "
                "VALUES (?,1,'review','replied',?,?,?,'claude','claude',?,?,?)",
                (chat_id, pr, pr, state, self.report(), now, now))
            reviews.check(pr, format(pr, "040x"), "high", ["build system"])
        self.assertEqual([590], [item["pr"] for item in reviews.queue()])

    def test_studio_254_report_order_blocks_laptop_claim_and_sharing(self):
        first, later = self.report(), self.report()
        self.studio._conn()
        self.db.connect().execute(
            "INSERT INTO studio_report_order (report_id,after_json) VALUES (?,?)", (later, f"[{first}]"))
        self.db._commit()
        self.assertIsNone(self.work("pc")["build"])
        build = self.builds.start(self.chats.create("Ordered")["id"], "work", report_id=later)
        row = self.builds._row(build["id"])
        self.assertFalse(self.builds.codex_may_take(row, 1, {"dieter_repo": True}))
        self.assertIn(f"waits for report #{first}", self.builds.codex_blocker_reason(row, {"dieter_repo": True}))
        self.assertIsNone(self.builds.share_backlog(1))

    def test_studio_254_overdue_review_escalates_without_curtis_notification(self):
        self.db.connect().execute(
            "INSERT INTO users (email,display_name,password_hash,role) VALUES ('admin@example.test','Admin','x','admin')")
        CoordinationStore(self.db)._conn()
        self.db._commit()
        old_setup = chat_routes._setup
        chat_routes._setup = {"db": self.db}
        try:
            with mock.patch("core.notify.routes.store", return_value=NotifyStore(self.db)) as notifications:
                chat_routes._review_overdue({"pr": 700, "head_sha": "a" * 40,
                                             "reasons": ["build system"], "report_id": None})
            self.assertFalse(notifications.called)
            row = self.db.connect().execute(
                "SELECT kind FROM coord_messages WHERE dedup_key=?", (f"pr-review-overdue:700:{'a' * 40}",)
            ).fetchone()
            self.assertEqual("escalation", row["kind"])
        finally:
            chat_routes._setup = old_setup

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
        self.assertEqual(reviews.drop_closed(reviews.queue(), lambda pr: None)[0]["pr"], 579)

    def test_studio_254_overdue_review_escalates_without_a_push(self):
        from core.chat import routes
        posted, pushed = [], []

        class Coord:
            def __init__(self, db):
                pass

            def post(self, *args, **kwargs):
                posted.append(kwargs)

        with mock.patch.dict(routes._setup, {"db": self.db}), \
                mock.patch("core.coordination.store.CoordinationStore", Coord), \
                mock.patch("core.notify.store.NotifyStore.post", lambda *a, **k: pushed.append(k), create=True):
            self.db.connect().execute("INSERT OR REPLACE INTO users (id, email, display_name, password_hash, role, status) "
                "VALUES (1, 'a@example.com', 'A', 'x', 'admin', 'active')")
            self.db._commit()
            routes._review_overdue({"pr": 5, "head_sha": "c" * 40, "reasons": ["x"], "report_id": None})
        self.assertTrue(posted)
        self.assertEqual(pushed, [])

    def test_studio_254_report_after_unfinished_report_is_not_claimed(self):
        self.assertIsNone(self.work("pc")["build"])
        first, second = self.start(), self.start()
        conn = self.db.connect()
        conn.execute("CREATE TABLE IF NOT EXISTS studio_report_order (report_id INTEGER PRIMARY KEY, after_json TEXT)")
        conn.execute("INSERT INTO studio_report_order VALUES (?,?)",
                     (self.builds._row(first["id"])["report_id"], json.dumps([self.builds._row(second["id"])["report_id"]])))
        self.db._commit()
        self.assertEqual(self.work("pc")["build"], second["id"])
