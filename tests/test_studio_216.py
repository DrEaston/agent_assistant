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


class Studio216AuditTests(Base):
    """The live audit checklist Curtis added on Dec 13 ("Yes, add both")."""

    def setUp(self):
        super().setUp()
        import os
        from unittest import mock

        from core.chat import builds as chat_builds
        from core.chat.store import ChatStore
        from database import reset_current_user_id, set_current_user_id

        self.db.init()
        token = set_current_user_id(1)
        self.addCleanup(reset_current_user_id, token)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.builds = chat_builds.Builds(self.db, ChatStore(self.db), dispatch=lambda *a: None,
                                         pr_state=lambda w: "merged")
        self.builds._conn()

    def add_build(self, ago, status="replied", report_id=216, lane="codex", pull_request=None, model="codex"):
        conn = self.builds._conn()
        conn.execute("INSERT INTO dieter_chat_builds (chat_id,user_id,status,pull_request,created_at,updated_at,"
                     "report_id,builder_lane,model) VALUES (1,1,?,?,?,?,?,?,?)",
                     (status, pull_request, NOW - ago, NOW - ago, report_id, lane, model))
        self.db._commit()

    def test_studio_216_audit_repeat_builds_on_any_lane(self):
        from apps.issues import audit

        for minutes in (10, 40, 70, 100):
            self.add_build(minutes * 60, lane="claude_duet" if minutes > 50 else "codex")
        found = audit.repeat_builds(self.db, 1, NOW)
        self.assertEqual(1, len(found))
        self.assertIn("Report #216 started 4 times", found[0]["text"])
        self.assertIn("claude_duet, codex", found[0]["text"])

    def test_studio_216_audit_builds_that_each_made_a_pull_request_are_not_a_loop(self):
        from apps.issues import audit

        for n, minutes in enumerate((10, 40, 70, 100)):
            self.add_build(minutes * 60, pull_request=600 + n)
        self.assertEqual([], audit.repeat_builds(self.db, 1, NOW))

    def test_studio_216_audit_idle_runner_while_work_waits(self):
        from apps.issues import audit

        self.add_build(45 * 60, status="queued", report_id=217)
        self.db.connect().execute("CREATE TABLE IF NOT EXISTS dieter_codex_workers (worker_id TEXT, seen_at REAL)")
        self.db.connect().execute("INSERT INTO dieter_codex_workers (worker_id, seen_at) VALUES ('pc-1', ?)",
                                  (NOW - 60,))
        self.db._commit()
        found = audit.idle_runners(self.db, 1, NOW)
        self.assertEqual(["1 build queued over 30 min while Codex is idle."], [f["text"] for f in found])
        self.add_build(5 * 60, status="working", report_id=218)
        self.assertEqual([], audit.idle_runners(self.db, 1, NOW))

    def test_studio_216_audit_old_escalation_shows(self):
        from apps.issues import audit
        from core.coordination.store import CoordinationStore

        store = CoordinationStore(self.db)
        store._conn()
        self.db.connect().execute(
            "INSERT INTO coord_messages (user_id,sender_role,recipient_role,kind,severity,title,dedup_key,status,"
            "owner_role,created_at,updated_at) VALUES (1,'codex','claude','escalation','high','Lane stalled','x',"
            "'acknowledged','duet',?,?)", (NOW - 6 * 3600, NOW - 5 * 3600))
        self.db._commit()
        found = audit.old_escalations(self.db, 1, NOW)
        self.assertEqual(1, len(found))
        self.assertIn("unchanged for 5 hours: Lane stalled", found[0]["text"])

    def test_studio_216_audit_spend_pace_flags_running_out_before_reset(self):
        from apps.issues import audit

        monitor = UsageMonitor(self.db, clock=lambda: self.now)
        base = {"provider": "anthropic", "source_kind": "claude_oauth_usage", "product": "claude_code",
                "product_pool": "Claude plan", "period_kind": "weekly", "reset_at": NOW + 2 * 86400}
        monitor.record_snapshot(1, dict(base, remaining_percent=60, observed_at=NOW - 3600))
        monitor.record_snapshot(1, dict(base, remaining_percent=40, observed_at=NOW - 60))
        found = audit.spend_pace(self.db, 1, NOW, monitor=monitor, records=self.records)
        self.assertEqual(1, len(found))
        self.assertTrue(found[0]["text"].startswith("Claude plan weekly: on pace to run out"))

    def test_studio_216_audit_run_is_stored_and_quiet_meters_show(self):
        from apps.issues import audit

        monitor = UsageMonitor(self.db, clock=lambda: self.now)
        monitor.record_snapshot(1, self.claude_reading(NOW - 60))
        self.now = NOW + SILENT_AFTER
        self.records.check_silent_meters(1, FakeNotifier())
        result = audit.run(self.db, 1, now=self.now)
        latest = audit.latest(self.db, 1)
        self.assertEqual(result["findings"], latest["findings"])
        self.assertIn("quiet_meter", [f["check"] for f in latest["findings"]])
        self.assertEqual(5, len(latest["checks"]))


if __name__ == "__main__":
    unittest.main()
