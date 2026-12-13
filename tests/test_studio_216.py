"""Studio #216: allowance and provider records, and the silent-meter alert."""

import tempfile
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from database import Database
from core.usage_monitor import UsageMonitor, UsageRecords
from core.usage_monitor.capabilities import CAPABILITIES
from core.usage_monitor.records import SILENT_AFTER, freshness_for

ZONE = ZoneInfo("America/Phoenix")
NOW = datetime(2026, 12, 13, 14, 0, tzinfo=ZONE).timestamp()  # a Sunday afternoon


class FakeNotifier:
    def __init__(self):
        self.posts, self.done_keys = [], []

    def post(self, user_id, app, key, title, **kw):
        self.posts.append({"user_id": user_id, "key": key, "title": title, **kw})
        return len(self.posts)

    def done(self, user_id, key):
        self.done_keys.append(key)


class FakeBuilds:
    def __init__(self, **values):
        self.values = values

    def __getattr__(self, name):
        if name in self.values:
            return lambda user_id: self.values[name]
        raise AttributeError(name)


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.temp.close()
        self.db = Database(self.temp.name)
        self.now = NOW
        self.records = UsageRecords(self.db, clock=lambda: self.now)

    def tearDown(self):
        self.db.connect().close()

    def claude_reading(self, observed_at):
        return {"provider": "anthropic", "source_kind": "claude_oauth_usage", "product": "claude_code",
                "product_pool": "Claude plan", "period_kind": "weekly", "remaining_percent": 40,
                "reset_at": self.now + 2 * 86400, "observed_at": observed_at}


class Studio216RecordTests(Base):
    def test_studio_216_seeds_allowances_and_providers_once(self):
        allowances = self.records.allowances(1)
        self.assertEqual(["claude_duet_credit", "claude_plan", "chatgpt_pool"], [a["key"] for a in allowances])
        self.assertEqual(["claude", "codex", "claude_duet"], [p["key"] for p in self.records.providers(1)])
        self.records.allowances(1)  # a second read does not add rows
        count = self.db.connect().execute("SELECT count(*) FROM usage_allowances WHERE user_id=1").fetchone()[0]
        self.assertEqual(3, count)
        duet = self.records.providers(1)[2]
        self.assertEqual(["claude_duet_credit"], duet["draws_on"])

    def test_studio_216_duet_ends_jan_9_with_tuesday_reset_and_codex_tier_change(self):
        view = self.records.view(1)
        by = {a["key"]: a for a in view["allowances"]}
        duet = by["claude_duet_credit"]
        self.assertEqual("Jan 9, 2027", duet["ends_label"])
        self.assertEqual("ends", duet["ends_kind"])
        weekly = duet["resets"][0]
        moment = datetime.fromtimestamp(weekly["at"], ZONE)
        self.assertEqual((1, 13, 0), (moment.weekday(), moment.hour, moment.minute))  # Tuesday 1:00 PM
        self.assertEqual("Tue Dec 15, 1:00 PM", weekly["label"])
        codex = by["chatgpt_pool"]
        self.assertEqual(("tier_change", True, "Jan 9, 2027"),
                         (codex["ends_kind"], codex["ends_approximate"], codex["ends_label"]))
        self.assertEqual(10, by["claude_plan"]["reserve"]["value"])

    def test_studio_216_view_shows_todays_settings(self):
        builds = FakeBuilds(claude_minimum_reserve=20, codex_minimum_reserve=15, codex_slots_setting=2,
                            paused_until=NOW + 3600, codex_paused_until=0, codex_alive=True,
                            duet_available=False, claude_capacity={"typical_build": 3.5})
        view = self.records.view(1, builds=builds)
        allow = {a["key"]: a for a in view["allowances"]}
        prov = {p["key"]: p for p in view["providers"]}
        self.assertEqual(20, allow["claude_plan"]["reserve"]["value"])
        self.assertEqual(3.5, allow["claude_plan"]["typical_cost"])
        self.assertEqual("paused", prov["claude"]["switch"])
        self.assertEqual("on", prov["codex"]["switch"])
        self.assertEqual(2, prov["codex"]["slots"])
        self.assertEqual("paused", prov["claude_duet"]["switch"])
        self.assertEqual("checks every 1 hour", prov["claude_duet"]["wake_label"])

    def test_studio_216_a_reading_reset_time_wins_over_the_seeded_weekday(self):
        monitor = UsageMonitor(self.db, clock=lambda: self.now)
        monitor.record_snapshot(1, {"provider": "openai", "source_kind": "codex_session_log",
                                    "product_pool": "Shared agent pool", "period_kind": "weekly",
                                    "remaining_percent": 70, "reset_at": NOW + 5 * 86400,
                                    "observed_at": NOW - 60})
        codex = {a["key"]: a for a in self.records.view(1, monitor=monitor)["allowances"]}["chatgpt_pool"]
        weekly = [r for r in codex["resets"] if r["period"] == "weekly"][0]
        self.assertEqual(NOW + 5 * 86400, weekly["at"])

    def test_studio_216_freshness_limits_come_from_the_records(self):
        self.assertEqual(freshness_for("openai"), CAPABILITIES["openai"]["freshness"])
        self.assertEqual(freshness_for("anthropic"), CAPABILITIES["anthropic"]["freshness"])
        self.assertEqual({"rolling": 6 * 3600, "weekly": 86400, "credits": 86400}, freshness_for("openai"))
        self.assertEqual(2 * 3600, freshness_for("anthropic")["weekly"])
        self.assertEqual(86400, freshness_for("anthropic")["credits"])


class Studio216SilentMeterTests(Base):
    def test_studio_216_quiet_meter_posts_one_push_and_a_reading_clears_it(self):
        notifier = FakeNotifier()
        monitor = UsageMonitor(self.db, clock=lambda: self.now, notifier=notifier)
        monitor.record_snapshot(1, self.claude_reading(NOW - 60))
        self.assertEqual([], self.records.check_silent_meters(1, notifier)["posted"])

        self.now = NOW + SILENT_AFTER
        first = self.records.check_silent_meters(1, notifier)
        self.assertEqual(1, len(first["posted"]))
        self.assertEqual(1, len(notifier.posts))
        post = notifier.posts[0]
        self.assertTrue(post["push"])
        self.assertEqual("usage_silent", post["kind"])
        self.assertIn("Claude plan", post["title"])
        self.assertEqual(1, len(self.records.open_alerts(1)))
        self.assertEqual(1, len(self.records.view(1)["silent"]))

        self.now += 3600  # still quiet an hour later: no second push
        self.assertEqual([], self.records.check_silent_meters(1, notifier)["posted"])
        self.assertEqual(1, len(notifier.posts))

        monitor.record_snapshot(1, self.claude_reading(self.now - 30))
        self.assertEqual([post["key"]], notifier.done_keys)
        self.assertEqual([], self.records.open_alerts(1))

    def test_studio_216_hourly_check_clears_a_meter_that_reported_again(self):
        notifier = FakeNotifier()
        monitor = UsageMonitor(self.db, clock=lambda: self.now)  # no notifier: the hourly check must clear it
        monitor.record_snapshot(1, self.claude_reading(NOW - 60))
        self.now = NOW + SILENT_AFTER + 60
        self.records.check_silent_meters(1, notifier)
        # the reading's own clear runs without a notifier, so the hourly check still finds an alert to close
        self.db.connect().execute("UPDATE usage_meter_alerts SET cleared_at=NULL")
        self.db._commit()
        self.db.connect().execute("UPDATE usage_sources SET last_success=?", [self.now - 10])
        self.db._commit()
        result = self.records.check_silent_meters(1, notifier)
        self.assertEqual(1, len(result["cleared"]))
        self.assertEqual(result["cleared"], notifier.done_keys)

    def test_studio_216_failed_attempts_do_not_count_as_a_reading(self):
        notifier = FakeNotifier()
        monitor = UsageMonitor(self.db, clock=lambda: self.now)
        monitor.record_snapshot(1, self.claude_reading(NOW - 60))
        self.now = NOW + SILENT_AFTER
        monitor.record_refresh_failure(1, "anthropic", "claude_oauth_usage", "sign-in expired")
        result = self.records.check_silent_meters(1, notifier)
        self.assertEqual(1, len(result["posted"]))
        self.assertIn("sign-in expired", notifier.posts[0]["body"])

    def test_studio_216_meter_that_never_reported_is_not_watched(self):
        notifier = FakeNotifier()
        self.assertEqual({"posted": [], "cleared": []}, self.records.check_silent_meters(1, notifier))
        self.assertEqual([], notifier.posts)


class Studio216PageTests(Base):
    def test_studio_216_records_macro_renders_allowances_runners_and_quiet_meters(self):
        from jinja2 import Environment, FileSystemLoader

        monitor = UsageMonitor(self.db, clock=lambda: self.now)
        monitor.record_snapshot(1, self.claude_reading(NOW - 60))
        self.now = NOW + SILENT_AFTER
        self.records.check_silent_meters(1, FakeNotifier())
        env = Environment(loader=FileSystemLoader("core/ui"))
        html = env.from_string('{% import "components.html" as ui %}{{ ui.usage_records(r) }}').render(
            r=self.records.view(1))
        for text in ("Claude Duet credit", "ends Jan 9, 2027", "tier change about Jan 9, 2027",
                     "Codex on the PC", "Claude Code", "Claude plan meter has gone quiet"):
            self.assertIn(text, html)


if __name__ == "__main__":
    unittest.main()
