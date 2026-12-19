import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core import ai_usage
from core.invitations import Invitations
from database import Database, reset_current_user_id, set_current_user_id


class Studio292KitchenQuotaTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {ai_usage.GLOBAL_LIMIT_ENV: "1000"})
        self.env.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "test.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        self.invitee = self.db.create_user("invitee@example.test", "Invitee", "x")
        self.outsider = self.db.create_user("outsider@example.test", "Outsider", "x")
        invite = Invitations(self.db).create("kitchen", "invitee@example.test", "Invitee", self.owner)
        Invitations(self.db).accept(invite["token"], "invitee@example.test", self.invitee)
        ai_usage.configure(self.db)

    def tearDown(self):
        ai_usage.configure(None)
        self.env.stop()
        if self.db.conn:
            self.db.conn.close()
            self.db.conn = None
        self.tmp.cleanup()

    def _as(self, user_id, callback):
        token = set_current_user_id(user_id)
        try:
            return callback()
        finally:
            reset_current_user_id(token)

    def test_default_custom_boundary_reset_and_kitchen_membership(self):
        self._as(self.invitee, ai_usage.check)
        summary = ai_usage.admin_summary()[self.invitee]
        self.assertEqual(ai_usage.DEFAULT_DAILY_LIMIT, summary["daily_limit"])

        ai_usage.set_limit(self.invitee, 1)
        with self.assertRaisesRegex(ai_usage.DailyAILimitReached, "tomorrow"):
            self._as(self.invitee, ai_usage.check)
        with patch.object(ai_usage, "_today", return_value="2099-01-02"):
            self._as(self.invitee, ai_usage.check)

        self._as(self.owner, ai_usage.check)
        self._as(self.outsider, ai_usage.check)
        rows = self.db.connect().execute(
            "SELECT user_id, calls FROM ai_daily_usage ORDER BY user_id"
        ).fetchall()
        self.assertEqual([(self.invitee, 1), (self.invitee, 1)], [(r[0], r[1]) for r in rows])

    def test_concurrent_requests_reserve_only_the_last_available_call(self):
        ai_usage.set_limit(self.invitee, 1)
        barrier = threading.Barrier(3)
        outcomes = []

        def attempt():
            token = set_current_user_id(self.invitee)
            try:
                barrier.wait()
                ai_usage.check()
                outcomes.append("admitted")
            except ai_usage.DailyAILimitReached:
                outcomes.append("denied")
            finally:
                reset_current_user_id(token)

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join()

        self.assertCountEqual(outcomes, ["admitted", "denied"])
        usage = self.db.connect().execute(
            "SELECT calls FROM ai_daily_usage WHERE user_id=?", (self.invitee,)
        ).fetchone()[0]
        denial = self.db.connect().execute(
            "SELECT reason FROM ai_daily_denials WHERE user_id=?", (self.invitee,)
        ).fetchone()[0]
        self.assertEqual(1, usage)
        self.assertEqual("user_limit", denial)

    def test_recipe_scan_returns_friendly_cap_without_calling_provider(self):
        import api

        ai_usage.configure(self.db)
        ai_usage.set_limit(self.invitee, 0)
        downstream_provider = Mock()
        service = Mock()

        def scan(_group):
            ai_usage.check()
            return downstream_provider()

        service.extract_group.side_effect = scan
        group = {"id": 77}
        with patch.object(api, "db", self.db), patch.object(api, "recipe_ocr_service", service):
            result = self._as(self.invitee, lambda: api.run_recipe_group_extraction(group))

        # The route-level helper translates the shared exception into the same
        # friendly response used by Ask Dieter, and no provider work follows it.
        self.assertEqual("error", result["status"])
        self.assertIn("tomorrow", result["error"])
        downstream_provider.assert_not_called()
        denial = self.db.connect().execute(
            "SELECT reason FROM ai_daily_denials WHERE user_id=?", (self.invitee,)
        ).fetchone()[0]
        self.assertEqual("user_limit", denial)


if __name__ == "__main__":
    unittest.main()
