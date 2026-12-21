import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import ai, ai_usage
from core.invitations import Invitations
from core.notify import routes as notify_routes
from database import Database, reset_current_user_id, set_current_user_id


class BillingError(Exception):
    status_code = 400
    body = {"error": {"type": "billing_error", "message": "Credit balance is too low"}}


class ProviderCreditIncidentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "credits.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        self.cook = self.db.create_user("cook@example.test", "Cook", "x")
        invitation = Invitations(self.db).create("kitchen", "cook@example.test", "Cook", self.owner)
        Invitations(self.db).accept(invitation["token"], "cook@example.test", self.cook)
        ai_usage.configure(self.db)
        notify_routes.configure(self.db)
        notify_routes.store().after_post = None
        self.env = mock.patch.dict("os.environ", {ai_usage.GLOBAL_LIMIT_ENV: "100"})
        self.env.start()

    def tearDown(self):
        ai_usage.configure(None)
        self.env.stop()
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def _as_cook(self, callback):
        token = set_current_user_id(self.cook)
        try:
            return callback()
        finally:
            reset_current_user_id(token)

    def _failed_call(self):
        ai_usage.check()
        ai_usage.provider_rejected("anthropic", BillingError())

    def test_first_failure_refunds_cook_and_posts_one_safe_owner_alert(self):
        with self.assertRaisesRegex(ai_usage.ProviderUnavailable, "create, edit, and share manually"):
            self._as_cook(self._failed_call)
        with self.assertRaises(ai_usage.ProviderUnavailable):
            self._as_cook(self._failed_call)

        usage = self.db.connect().execute(
            "SELECT calls FROM ai_daily_usage WHERE user_id=?", (self.cook,)).fetchone()
        self.assertEqual(0, usage[0])
        alerts = [item for item in notify_routes.store().posted(self.owner)
                  if item["kind"] == "provider_credits"]
        self.assertEqual(1, len(alerts))
        self.assertEqual("/admin/members", alerts[0]["url"])
        self.assertNotIn("Credit balance", alerts[0]["body"])

    def test_success_closes_incident_and_a_later_failure_starts_a_new_one(self):
        with self.assertRaises(ai_usage.ProviderUnavailable):
            self._as_cook(self._failed_call)
        first = next(item for item in notify_routes.store().posted(self.owner)
                     if item["kind"] == "provider_credits")

        self._as_cook(lambda: (ai_usage.check(), ai_usage.record("anthropic", "test", 1, 1)))
        self.assertNotIn(first["key"], [item["key"] for item in notify_routes.store().posted(self.owner)])
        with self.assertRaises(ai_usage.ProviderUnavailable):
            self._as_cook(self._failed_call)
        alerts = [item for item in notify_routes.store().posted(self.owner)
                  if item["kind"] == "provider_credits"]
        self.assertEqual(1, len(alerts))
        self.assertNotEqual(first["key"], alerts[0]["key"])

    def test_rate_limit_and_auth_errors_are_not_misclassified_or_refunded(self):
        for code in ("rate_limit_error", "authentication_error"):
            error = SimpleNamespace(status_code=429 if code == "rate_limit_error" else 401,
                                    type=code, code=code)
            self.assertFalse(ai_usage.is_provider_credit_error(error))

    def test_shared_provider_edge_translates_mocked_billing_rejection(self):
        client = mock.Mock()
        client.messages.create.side_effect = BillingError()
        with mock.patch("core.connector.agent._anthropic", return_value=client):
            with self.assertRaises(ai_usage.ProviderUnavailable):
                self._as_cook(lambda: ai.AnthropicProvider("test").structured(
                    "system", "message", {"type": "object"}))


if __name__ == "__main__":
    unittest.main()
