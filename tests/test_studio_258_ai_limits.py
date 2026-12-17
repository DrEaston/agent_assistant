import tempfile
import unittest
from datetime import date as real_date
from pathlib import Path
from unittest.mock import patch

from core import ai_usage
from core.invitations import Invitations
from database import Database, reset_current_user_id, set_current_user_id


class Studio258AILimitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "test.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        self.tester = self.db.create_user("tester@example.test", "Tester", "x")
        invites = Invitations(self.db)
        made = invites.create("kitchen", "tester@example.test", "Tester", self.owner)
        invites.accept(made["token"], "tester@example.test", self.tester)
        ai_usage.configure(self.db)

    def tearDown(self):
        ai_usage.configure(None)
        if self.db.conn:
            self.db.conn.close()
            self.db.conn = None
        self.tmp.cleanup()

    def test_studio_258_tester_is_stopped_at_limit_and_resets_next_day(self):
        token = set_current_user_id(self.tester)
        try:
            ai_usage.set_limit(self.tester, 2)
            for _ in range(2):
                ai_usage.check()
                ai_usage.record("anthropic", "claude-sonnet-5-5", 100, 10)
            with self.assertRaisesRegex(ai_usage.DailyAILimitReached, "tomorrow"):
                ai_usage.check()

            class Tomorrow(real_date):
                @classmethod
                def today(cls):
                    return real_date(2099, 1, 2)
            with patch.object(ai_usage, "date", Tomorrow):
                ai_usage.check()
        finally:
            reset_current_user_id(token)

    def test_studio_258_admin_is_unlimited_and_tester_usage_has_tokens_and_cost(self):
        token = set_current_user_id(self.owner)
        try:
            ai_usage.set_limit(self.owner, 0)
            ai_usage.check()
            ai_usage.record("anthropic", "claude-sonnet-5-5", 100, 10)
            self.assertEqual([], ai_usage.admin_summary()[self.owner]["days"])
        finally:
            reset_current_user_id(token)

        token = set_current_user_id(self.tester)
        try:
            ai_usage.record("anthropic", "claude-sonnet-5-5", 1000, 100)
        finally:
            reset_current_user_id(token)
        day = ai_usage.admin_summary()[self.tester]["days"][0]
        self.assertEqual((1, 1000, 100), (day["calls"], day["input_tokens"], day["output_tokens"]))
        self.assertGreater(day["estimated_cost_usd"], 0)

    def test_studio_258_members_page_exposes_editable_limit_and_daily_usage(self):
        template = (Path(__file__).parents[1] / "templates" / "admin_members.html").read_text(encoding="utf-8")
        self.assertIn('name="daily_limit"', template)
        self.assertIn("day.estimated_cost_usd", template)


if __name__ == "__main__":
    unittest.main()
