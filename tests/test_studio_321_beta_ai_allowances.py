import os
import asyncio
import io
import tempfile
import threading
import unittest
import secrets
import sys
from types import SimpleNamespace
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile

from core import ai_usage
from apps.kitchen import pages as kitchen_pages
from core.invitations import Invitations
from database import Database, reset_current_user_id, set_current_user_id


class Studio321BetaAIAllowanceTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            ai_usage.GLOBAL_LIMIT_ENV: "1000",
            ai_usage.BETA_BUDGET_ENV: "10",
            ai_usage.RESERVATION_ENV: "1",
        })
        self.env.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "test.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        self.tester = self.db.create_user("tester@example.test", "Tester", "x")
        invite = Invitations(self.db).create("kitchen", "tester@example.test", "Tester", self.owner)
        Invitations(self.db).accept(invite["token"], "tester@example.test", self.tester)
        ai_usage.configure(self.db)

    def tearDown(self):
        ai_usage.configure(None)
        self.env.stop()
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def _as_tester(self, callback):
        token = set_current_user_id(self.tester)
        try:
            return callback()
        finally:
            reset_current_user_id(token)

    def test_defaults_status_monthly_cap_and_enabled_state(self):
        initial = ai_usage.status(self.tester)
        self.assertEqual((ai_usage.DEFAULT_DAILY_LIMIT, ai_usage.DEFAULT_MONTHLY_LIMIT),
                         (initial["daily"]["limit"], initial["monthly"]["limit"]))
        self.assertEqual((40, 400), (initial["daily"]["limit"], initial["monthly"]["limit"]))
        ai_usage.set_limit(self.tester, 5, monthly_limit=1, enabled=True)
        self._as_tester(lambda: ai_usage.check("first"))
        with self.assertRaisesRegex(ai_usage.DailyAILimitReached, "month"):
            self._as_tester(lambda: ai_usage.check("second"))
        ai_usage.set_limit(self.tester, 5, monthly_limit=2, enabled=False)
        with self.assertRaisesRegex(ai_usage.DailyAILimitReached, "not enabled"):
            self._as_tester(lambda: ai_usage.check("third"))

    def test_budget_reservations_are_atomic_idempotent_and_fail_closed(self):
        ai_usage.set_limit(self.tester, 20, monthly_limit=20)
        with patch.dict(os.environ, {ai_usage.BETA_BUDGET_ENV: "1", ai_usage.RESERVATION_ENV: "1"}):
            barrier = threading.Barrier(3)
            outcomes = []

            def attempt(key):
                token = set_current_user_id(self.tester)
                try:
                    barrier.wait()
                    ai_usage.check(key)
                    outcomes.append("admitted")
                except ai_usage.DailyAILimitReached:
                    outcomes.append("denied")
                finally:
                    reset_current_user_id(token)

            threads = [threading.Thread(target=attempt, args=(key,)) for key in ("a", "b")]
            for thread in threads:
                thread.start()
            barrier.wait()
            for thread in threads:
                thread.join()
            self.assertCountEqual(["admitted", "denied"], outcomes)

            # Replaying the admitted logical request creates no second charge or call.
            admitted_key = self.db.connect().execute(
                "SELECT request_key FROM ai_usage_reservations WHERE state='reserved'"
            ).fetchone()[0]
            self._as_tester(lambda: ai_usage.check(admitted_key))
            self.assertEqual(1, self.db.connect().execute(
                "SELECT COUNT(*) FROM ai_usage_reservations").fetchone()[0])

    def test_settlement_release_grants_and_period_reset(self):
        ai_usage.set_limit(self.tester, 1, monthly_limit=1)
        self._as_tester(lambda: ai_usage.check("released"))
        self.assertTrue(self._as_tester(ai_usage.release))
        self._as_tester(lambda: ai_usage.check("settled"))
        self._as_tester(lambda: ai_usage.record("anthropic", "claude-sonnet-5-5", 100, 10))
        reservation = self.db.connect().execute(
            "SELECT state,settled_microdollars FROM ai_usage_reservations WHERE request_key='settled'"
        ).fetchone()
        self.assertEqual("settled", reservation[0])
        self.assertGreater(reservation[1], 0)

        self.assertEqual(1, ai_usage.grant(self.tester, "day", 1, "grant-1", self.owner))
        self.assertEqual(1, ai_usage.grant(self.tester, "day", 99, "grant-1", self.owner))
        self.assertEqual(1, ai_usage.status(self.tester)["daily"]["remaining"])

        with patch.object(ai_usage, "_today", return_value="2099-02-01"):
            reset = ai_usage.status(self.tester)
            self.assertEqual(0, reset["daily"]["used"])
            self.assertEqual(0, reset["monthly"]["used"])

    def test_unknown_model_cost_keeps_the_conservative_reservation(self):
        self._as_tester(lambda: ai_usage.check("unknown-price", feature_key="voice_transcription"))
        self._as_tester(lambda: ai_usage.record("openai", "audio-model-with-duration-pricing"))
        row = self.db.connect().execute(
            "SELECT reserved_microdollars,settled_microdollars,state,feature_key "
            "FROM ai_usage_reservations WHERE request_key='unknown-price'"
        ).fetchone()
        self.assertEqual((1000000, 1000000, "settled", "voice_transcription"), tuple(row))

    def test_voice_transcription_uses_the_shared_beta_meter(self):
        import api

        class FakeTranscriptions:
            def create(self, **kwargs):
                return SimpleNamespace(text="add eggs")

        fake_openai = SimpleNamespace(OpenAI=lambda **kwargs: SimpleNamespace(
            audio=SimpleNamespace(transcriptions=FakeTranscriptions())))
        upload = UploadFile(io.BytesIO(b"audio"), filename="voice.webm")
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), \
                patch.dict(sys.modules, {"openai": fake_openai}):
            response = self._as_tester(lambda: asyncio.run(api.transcribe_upload(upload, "prompt")))
        self.assertEqual("add eggs", response["text"])
        reservation = self.db.connect().execute(
            "SELECT state,feature_key,settled_microdollars FROM ai_usage_reservations"
        ).fetchone()
        self.assertEqual(("settled", "voice_transcription", 3000), tuple(reservation))

    def test_owner_and_non_member_remain_outside_beta_budget(self):
        outsider = self.db.create_user("outside@example.test", "Outside", "x")
        for user_id in (self.owner, outsider):
            token = set_current_user_id(user_id)
            try:
                ai_usage.check(f"outside-{user_id}")
            finally:
                reset_current_user_id(token)
        self.assertEqual(0, self.db.connect().execute(
            "SELECT COUNT(*) FROM ai_usage_reservations").fetchone()[0])
        self.assertEqual({}, ai_usage.status(self.owner))
        self.assertEqual({}, ai_usage.status(outsider))

    def test_tester_allowance_view_covers_available_disabled_and_exhausted_states(self):
        available = kitchen_pages.allowance_view(ai_usage.status(self.tester))
        self.assertTrue(available["available"])
        self.assertIn("40 of 40 left today", available["message"])
        self.assertIn("400 of 400 left this month", available["message"])

        ai_usage.set_limit(self.tester, 5, monthly_limit=50, enabled=False)
        disabled = kitchen_pages.allowance_view(ai_usage.status(self.tester))
        self.assertFalse(disabled["available"])
        self.assertIn("not enabled", disabled["message"])
        self.assertIn("Manual Kitchen tools still work", disabled["message"])

        ai_usage.set_limit(self.tester, 1, monthly_limit=50, enabled=True)
        self._as_tester(lambda: ai_usage.check("visible-limit"))
        exhausted = kitchen_pages.allowance_view(ai_usage.status(self.tester))
        self.assertFalse(exhausted["available"])
        self.assertIn("Daily AI credits are used", exhausted["message"])
        self.assertIn("reset", exhausted["message"])

    def test_shared_budget_state_is_visible_without_exposing_cost_details(self):
        with patch.dict(os.environ, {ai_usage.BETA_BUDGET_ENV: "0", ai_usage.RESERVATION_ENV: "1"}):
            status = ai_usage.status(self.tester)
            self.assertEqual("shared", status["binding"])
            view = kitchen_pages.allowance_view(status)
            self.assertFalse(view["available"])
            self.assertIn("shared beta AI allowance", view["message"])
            self.assertNotIn("$", view["message"])

    def test_admin_grant_notifies_neutrally_audits_and_is_idempotent(self):
        result = ai_usage.grant_and_notify(self.tester, "day", 10, "one-tap", self.owner)
        retry = ai_usage.grant_and_notify(self.tester, "day", 10, "one-tap", self.owner)
        self.assertEqual(10, result["amount"])
        self.assertEqual(result, retry)
        grants = ai_usage.grant_history(self.tester)
        self.assertEqual(1, len(grants))
        self.assertEqual("Owner", grants[0]["granted_by_name"])
        notices = self.db.connect().execute(
            "SELECT title,body FROM dieter_notifications WHERE user_id=? AND kind='beta_ai_grant'",
            (self.tester,),
        ).fetchall()
        self.assertEqual(1, len(notices))
        self.assertEqual("Your AI credits have been refreshed", notices[0][0])
        self.assertIn("10 additional AI credits are available", notices[0][1])
        self.assertNotIn("Owner", notices[0][1])

    def test_members_grant_route_is_admin_only_and_rejects_cross_site_posts(self):
        import api
        old_db = api.db
        api.db = self.db
        ai_usage.configure(self.db)
        session = secrets.token_urlsafe(16)
        self.db.create_session(self.owner, api.hash_session_token(session),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        client = TestClient(api.app)
        client.cookies.set(api.SESSION_COOKIE_NAME, session)
        try:
            page = client.get("/admin/members")
            self.assertIn("Add 10 credits", page.text)
            denied = client.post(f"/admin/members/{self.tester}/ai-grant", data={
                "period_kind": "day", "amount": "10", "idempotency_key": "route-grant",
            }, headers={"Origin": "https://cross-site.example"})
            self.assertEqual(403, denied.status_code)
            accepted = client.post(f"/admin/members/{self.tester}/ai-grant", data={
                "period_kind": "day", "amount": "10", "idempotency_key": "route-grant",
            }, follow_redirects=False)
            self.assertEqual(303, accepted.status_code)
        finally:
            api.db = old_db

    def test_exhaustion_alert_is_private_deduplicated_and_content_free(self):
        ai_usage.set_limit(self.tester, 1, monthly_limit=50)
        self._as_tester(lambda: ai_usage.check("recipe-1", feature_key="recipe_import"))
        for key in ("recipe-2", "recipe-3"):
            with self.assertRaisesRegex(ai_usage.DailyAILimitReached, "manually"):
                self._as_tester(lambda key=key: ai_usage.check(key, feature_key="recipe_import"))

        rows = self.db.connect().execute(
            "SELECT user_id,key,title,body,url,owner FROM dieter_notifications WHERE kind='beta_ai_quota'"
        ).fetchall()
        self.assertEqual(1, len(rows))
        alert = rows[0]
        self.assertEqual(self.owner, alert[0])
        self.assertIn(f":{self.tester}:user_limit:", alert[1])
        self.assertIn("recipe_import: 1", alert[3])
        self.assertIn("estimated monthly cost", alert[3])
        self.assertNotIn("recipe-", alert[3])
        self.assertEqual(f"/admin/members?member={self.tester}", alert[4])
        self.assertEqual("curtis", alert[5])
        self.assertEqual([], self.db.connect().execute(
            "SELECT id FROM dieter_notifications WHERE user_id=?", (self.tester,)).fetchall())

    def test_monthly_alert_uses_a_distinct_period_key(self):
        ai_usage.set_limit(self.tester, 5, monthly_limit=1)
        self._as_tester(lambda: ai_usage.check("month-1", feature_key="recipe_assist"))
        with self.assertRaisesRegex(ai_usage.DailyAILimitReached, "month"):
            self._as_tester(lambda: ai_usage.check("month-2", feature_key="recipe_assist"))
        key = self.db.connect().execute(
            "SELECT key FROM dieter_notifications WHERE kind='beta_ai_quota'"
        ).fetchone()[0]
        self.assertIn(":monthly_limit:", key)


if __name__ == "__main__":
    unittest.main()
