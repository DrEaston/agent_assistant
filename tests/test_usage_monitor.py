import tempfile
import unittest

from database import Database
from core.usage_monitor import InvalidSnapshot, UsageMonitor


NOW = 2_000_000_000.0


class UsageMonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.temp.close()
        self.db = Database(self.temp.name)
        self.monitor = UsageMonitor(self.db, clock=lambda: NOW)

    def tearDown(self):
        self.db.connect().close()

    def reading(self, **changes):
        value = {"provider": "openai", "source_kind": "manual_web", "product_pool": "Codex shared pool",
                 "period_kind": "rolling", "remaining_percent": 80, "reset_at": NOW + 3600,
                 "observed_at": NOW - 120}
        value.update(changes)
        return value

    def test_keeps_unknown_unavailable_value_and_reason(self):
        result = self.monitor.record_snapshot(1, self.reading(
            availability="unavailable", remaining_percent=None, unavailable_reason="Usage screen did not load"))
        self.assertIsNone(result["remaining_percent"])
        self.assertEqual("unavailable", result["freshness"])
        self.assertEqual("Usage screen did not load", result["unavailable_reason"])

    def test_separates_windows_and_shared_pool_labels(self):
        self.monitor.record_snapshot(1, self.reading(period_kind="rolling", product_pool="Shared agent pool"))
        self.monitor.record_snapshot(1, self.reading(period_kind="weekly", product_pool="Shared agent pool",
                                                     reset_at=NOW + 500000))
        current = self.monitor.current(1, "openai")
        self.assertEqual({"rolling", "weekly"}, {row["period_kind"] for row in current})
        self.assertTrue(all(row["product_pool"] == "Shared agent pool" for row in current))

    def test_detects_reset_and_does_not_compare_across_it(self):
        self.monitor.record_snapshot(1, self.reading(observed_at=NOW - 300, remaining_percent=10))
        self.monitor.record_snapshot(1, self.reading(observed_at=NOW - 100, remaining_percent=100,
                                                     reset_at=NOW + 7200))
        latest = self.monitor.current(1, "openai")[0]
        self.assertTrue(latest["reset_detected"])
        self.assertIsNone(latest["change"])
        self.assertIsNone(latest["projection"])

    def test_marks_short_and_weekly_readings_stale_at_different_ages(self):
        self.monitor.record_snapshot(1, self.reading(observed_at=NOW - 7 * 3600))
        self.monitor.record_snapshot(1, self.reading(period_kind="weekly", observed_at=NOW - 7 * 3600,
                                                     reset_at=NOW + 500000))
        by_period = {row["period_kind"]: row for row in self.monitor.current(1, "openai")}
        self.assertEqual("stale", by_period["rolling"]["freshness"])
        self.assertEqual("current", by_period["weekly"]["freshness"])

    def test_studio_155_expired_allowance_windows_are_stale(self):
        self.monitor.record_snapshot(1, self.reading(reset_at=NOW - 1, observed_at=NOW - 60))
        self.assertEqual("stale", self.monitor.current(1, "openai")[0]["freshness"])

    def test_studio_155_current_windows_show_pacing_and_worker_samples_are_deduplicated(self):
        self.monitor.record_snapshot(1, self.reading(source_kind="manual_quick", observed_at=NOW - 120,
                                                     remaining_percent=70,
                                                     reset_at=NOW + 3.5 * 24 * 3600,
                                                     period_kind="weekly"))
        self.monitor.record_snapshot(1, self.reading(source_kind="codex_session_log", observed_at=NOW - 60,
                                                     remaining_percent=60,
                                                     reset_at=NOW + 3.5 * 24 * 3600,
                                                     period_kind="weekly"))
        current = self.monitor.current(1, "openai")
        self.assertEqual(1, len(current))
        self.assertEqual(60, current[0]["remaining_percent"])
        self.assertAlmostEqual(40, current[0]["pace"]["consumed_percent"])
        self.assertAlmostEqual(50, current[0]["pace"]["elapsed_percent"], places=1)

    def test_projects_only_comparable_declining_current_values(self):
        self.monitor.record_snapshot(1, self.reading(observed_at=NOW - 3600, remaining_percent=80))
        self.monitor.record_snapshot(1, self.reading(observed_at=NOW - 60, remaining_percent=60))
        latest = self.monitor.current(1, "openai")[0]
        self.assertEqual(-20, latest["change"])
        self.assertEqual("estimate", latest["projection"]["kind"])
        self.assertLess(latest["projection"]["earliest_at"], latest["projection"]["exhaustion_at"])
        self.assertLess(latest["projection"]["exhaustion_at"], latest["projection"]["latest_at"])

        self.monitor.record_snapshot(1, self.reading(observed_at=NOW - 30, remaining_percent=70))
        self.assertIsNone(self.monitor.current(1, "openai")[0]["projection"])

    def test_credits_are_typed_and_cannot_mix_with_allowance(self):
        credit = self.monitor.record_snapshot(1, self.reading(
            period_kind="credits", remaining_percent=None, reset_at=None, credit_balance=12.5,
            credit_unit="USD credits"))
        self.assertEqual(12.5, credit["credit_balance"])
        with self.assertRaises(InvalidSnapshot):
            self.monitor.record_snapshot(1, self.reading(credit_balance=2, credit_unit="credits"))

    def test_studio_158_duet_credit_spend_stays_separate_from_claude_plan(self):
        self.monitor.record_snapshot(1, self.reading(
            provider="anthropic", source_kind="connector_agent", product="claude_chat",
            product_pool="Claude plan", period_kind="weekly", remaining_percent=50,
            reset_at=NOW + 4 * 24 * 3600))
        credit = self.monitor.record_snapshot(1, self.reading(
            provider="anthropic", source_kind="connector_agent", product="claude_duet",
            usage_kind="credit_spend", product_pool="Claude Duet credit", period_kind="credits",
            remaining_percent=None, spend_amount=2, currency="usd", reset_at=NOW + 29 * 24 * 3600))
        rows = self.monitor.current(1, "anthropic")
        self.assertEqual({"claude_chat", "claude_duet"}, {row["product"] for row in rows})
        self.assertEqual((2, "USD"), (credit["spend_amount"], credit["currency"]))
        self.assertEqual(NOW + 29 * 24 * 3600, credit["reset_at"])

    def test_studio_105_keeps_products_and_api_spending_separate(self):
        self.monitor.record_snapshot(1, self.reading(product="chatgpt", product_pool="ChatGPT",
                                                     remaining_percent=40))
        spend = self.monitor.record_snapshot(1, self.reading(
            product="api", usage_kind="api_spend", product_pool="OpenAI API",
            period_kind="monthly", remaining_percent=None, reset_at=None,
            spend_amount=12.34, currency="usd"))
        rows = self.monitor.current(1, "openai")
        self.assertEqual({"chatgpt", "api"}, {row["product"] for row in rows})
        self.assertEqual("USD", spend["currency"])
        self.assertIsNone(spend["remaining_percent"])
        self.assertEqual("chatgpt", self.monitor.provider_summary(1, "openai")["tightest_allowance"]["product"])

    def test_old_openai_rows_receive_compatibility_defaults(self):
        self.monitor.store._conn()
        conn = self.db.connect()
        conn.execute("ALTER TABLE usage_snapshots RENAME TO usage_snapshots_new")
        # The additive migration defaults are also the contract for pre-existing rows.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(usage_snapshots_new)")}
        self.assertIn("product", columns)
        self.assertIn("usage_kind", columns)
        self.assertEqual("shared_agent_pool", conn.execute(
            "SELECT dflt_value FROM pragma_table_info('usage_snapshots_new') WHERE name='product'").fetchone()[0].strip("'"))

    def test_capabilities_mark_unsupported_values_explicitly(self):
        claude = self.monitor.capabilities("anthropic")
        self.assertEqual({"allowance"}, claude["products"]["claude_code"]["usage_kinds"])
        self.assertIn("purchased_credits", claude["unsupported"])
        self.assertEqual("Not connected.", self.monitor.capabilities("google")["unsupported"]["connection"])

    def test_rejects_future_and_out_of_range_values(self):
        with self.assertRaises(InvalidSnapshot):
            self.monitor.record_snapshot(1, self.reading(remaining_percent=101))
        with self.assertRaises(InvalidSnapshot):
            self.monitor.record_snapshot(1, self.reading(observed_at=NOW + 301))

    def test_warning_settings_are_provider_and_period_scoped(self):
        saved = self.monitor.configure_warnings(1, "OpenAI", "rolling", {50: True, 25: False, 10: True})
        self.assertEqual({50: True, 25: False, 10: True}, saved)
        weekly = self.monitor.configure_warnings(1, "openai", "weekly", {50: False})
        self.assertEqual({50: False}, weekly)
        with self.assertRaises(InvalidSnapshot):
            self.monitor.configure_warnings(1, "openai", "rolling", {0: True})

    def test_studio_104_posts_skipped_thresholds_once_per_window(self):
        class Notifications:
            def __init__(self):
                self.items = {}

            def post(self, user_id, app, key, title, **values):
                if key in self.items:
                    return None
                self.items[key] = dict(user_id=user_id, app=app, title=title, **values)
                return len(self.items)

        notifications = Notifications()
        monitor = UsageMonitor(self.db, clock=lambda: NOW, notifier=notifications)
        monitor.record_snapshot(1, self.reading(observed_at=NOW - 300, remaining_percent=80))
        monitor.record_snapshot(1, self.reading(observed_at=NOW - 200, remaining_percent=20))
        self.assertEqual(2, len(notifications.items))
        self.assertTrue(all(item["push"] for item in notifications.items.values()))

        monitor.record_snapshot(1, self.reading(observed_at=NOW - 100, remaining_percent=15))
        self.assertEqual(2, len(notifications.items))

    def test_warnings_respect_settings_staleness_and_resets(self):
        class Notifications:
            def __init__(self):
                self.keys = []

            def post(self, user_id, app, key, title, **values):
                self.keys.append(key)
                return len(self.keys)

        notifications = Notifications()
        monitor = UsageMonitor(self.db, clock=lambda: NOW, notifier=notifications)
        monitor.configure_warnings(1, "openai", "rolling", {50: False, 25: True, 10: True})
        monitor.record_snapshot(1, self.reading(observed_at=NOW - 8 * 3600, remaining_percent=80))
        monitor.record_snapshot(1, self.reading(observed_at=NOW - 7 * 3600, remaining_percent=20))
        self.assertEqual([], notifications.keys)

        monitor.record_snapshot(1, self.reading(observed_at=NOW - 300, remaining_percent=80,
                                                reset_at=NOW + 7200))
        monitor.record_snapshot(1, self.reading(observed_at=NOW - 200, remaining_percent=20,
                                                reset_at=NOW + 7200))
        self.assertEqual(1, len(notifications.keys))

        monitor.record_snapshot(1, self.reading(observed_at=NOW - 100, remaining_percent=100,
                                                reset_at=NOW + 10800))
        monitor.record_snapshot(1, self.reading(observed_at=NOW - 50, remaining_percent=20,
                                                reset_at=NOW + 10800))
        self.assertEqual(2, len(notifications.keys))

    def test_unavailable_and_credits_do_not_warn(self):
        class Notifications:
            def post(self, *args, **kwargs):
                raise AssertionError("no warning expected")

        monitor = UsageMonitor(self.db, clock=lambda: NOW, notifier=Notifications())
        monitor.record_snapshot(1, self.reading(observed_at=NOW - 300, remaining_percent=80))
        monitor.record_snapshot(1, self.reading(observed_at=NOW - 200, remaining_percent=None,
                                                availability="unavailable", unavailable_reason="Not shown"))
        monitor.record_snapshot(1, self.reading(period_kind="credits", observed_at=NOW - 100,
                                                remaining_percent=None, reset_at=None, credit_balance=8,
                                                credit_unit="credits"))

    def test_studio_136_build_tokens_are_attributed_and_retries_replace_cumulative_values(self):
        reading = {"provider": "openai", "runner": "codex_local", "session_id": "thread-1",
                   "model": "codex", "source_kind": "codex_app_server", "input_tokens": 10,
                   "cached_input_tokens": 4, "output_tokens": 2, "reasoning_tokens": 1}
        first = self.monitor.record_build_usage(7, 1360, reading)
        reading.update(input_tokens=18, output_tokens=5)
        second = self.monitor.record_build_usage(7, 1360, reading)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual((18, 5), (second["input_tokens"], second["output_tokens"]))
        self.monitor.record_build_usage(7, 1360, dict(reading, session_id="thread-2", input_tokens=3))
        self.assertEqual(2, len(self.monitor.build_usage(7, 1360)))
        self.assertEqual([], self.monitor.build_usage(8, 1360))

    def test_build_tokens_keep_missing_values_unknown_and_reject_private_shapes(self):
        saved = self.monitor.record_build_usage(1, 2, {
            "provider": "anthropic", "runner": "claude_cloud", "source_kind": "runner_unavailable",
            "availability": "unavailable", "unavailable_reason": "Runner exposes no counters"})
        self.assertIsNone(saved["input_tokens"])
        self.assertEqual("", saved["session_id"])
        for bad in ({"prompt": "private"}, {"input_tokens": -1}, {"input_tokens": 1.5}):
            payload = {"provider": "openai", "runner": "codex_local", "session_id": "s",
                       "source_kind": "codex_app_server", **bad}
            with self.assertRaises(InvalidSnapshot):
                self.monitor.record_build_usage(1, 2, payload)


if __name__ == "__main__":
    unittest.main()
