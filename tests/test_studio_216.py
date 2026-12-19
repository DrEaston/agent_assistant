"""Studio #216: allowance and provider records, and the silent-meter alert."""

import json
import os
import tempfile
import time
import unittest
from unittest import mock
from datetime import datetime
from zoneinfo import ZoneInfo

from database import Database, reset_current_user_id, set_current_user_id
from core.chat.builds import Builds, slot_identity as chat_slot_identity
from core.chat.store import ChatStore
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
        self.assertEqual(25, duet["reserve"]["value"])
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

    def test_studio_216_retires_legacy_claude_pool_labels_but_keeps_both_windows(self):
        monitor = UsageMonitor(self.db, clock=lambda: self.now)
        rolling = dict(self.claude_reading(NOW - 60), period_kind="rolling",
                       product_pool="Claude chat", reset_at=NOW + 3600)
        weekly = dict(self.claude_reading(NOW - 30), product_pool="Claude Code")
        self.assertEqual("Claude plan", monitor.record_snapshot(1, rolling)["product_pool"])
        self.assertEqual("Claude plan", monitor.record_snapshot(1, weekly)["product_pool"])
        current = monitor.current(1, "anthropic")
        self.assertEqual({"rolling", "weekly"}, {row["period_kind"] for row in current})
        self.assertEqual({"Claude plan"}, {row["product_pool"] for row in current})
        self.assertEqual("Claude plan", CAPABILITIES["anthropic"]["products"]["claude_chat"]["label"])
        self.assertEqual("Claude plan", CAPABILITIES["anthropic"]["products"]["claude_code"]["label"])

    def test_studio_216_old_saved_claude_pool_label_is_presented_as_the_shared_plan(self):
        monitor = UsageMonitor(self.db, clock=lambda: self.now)
        saved = monitor.record_snapshot(1, self.claude_reading(NOW - 60))
        self.db.connect().execute("UPDATE usage_snapshots SET product_pool='Claude Code' WHERE id=?",
                                  [saved["id"]])
        self.assertEqual("Claude plan", monitor.current(1, "anthropic")[0]["product_pool"])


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
        from core.notify.store import NotifyStore

        notices = NotifyStore(self.db)
        monitor = UsageMonitor(self.db, clock=lambda: self.now)
        monitor.record_snapshot(1, self.claude_reading(NOW - 60))
        self.now = NOW + SILENT_AFTER + 60
        self.records.check_silent_meters(1, notices)
        # A reading that arrives some other way than the monitor (a collector writing its source) is cleared hourly.
        self.db.connect().execute("UPDATE usage_sources SET last_success=?", [self.now - 10])
        self.db._commit()
        result = self.records.check_silent_meters(1, notices)
        self.assertEqual(1, len(result["cleared"]))
        self.assertEqual([], self.open_notices(result["cleared"][0]))

    def test_studio_216_a_reading_without_a_notifier_clears_the_quiet_notification(self):
        """ChatGPT's review of PR #526: the connector records readings with no notifier, so the alert row cleared
        and the "meter has gone quiet" item stayed on his list."""
        from core.notify.store import NotifyStore

        monitor = UsageMonitor(self.db, clock=lambda: self.now)  # how apps/assistant/connector.py records one
        monitor.record_snapshot(1, self.claude_reading(NOW - 60))
        self.now = NOW + SILENT_AFTER + 60
        key = self.records.check_silent_meters(1, NotifyStore(self.db))["posted"][0]
        self.assertEqual(1, len(self.open_notices(key)))

        monitor.record_snapshot(1, self.claude_reading(self.now - 30))
        self.assertEqual([], self.records.open_alerts(1))
        self.assertEqual([], self.open_notices(key))
        self.assertEqual({"posted": [], "cleared": []}, self.records.check_silent_meters(1, NotifyStore(self.db)))

    def test_studio_216_hourly_check_without_a_notifier_still_posts_the_item(self):
        monitor = UsageMonitor(self.db, clock=lambda: self.now)
        monitor.record_snapshot(1, self.claude_reading(NOW - 60))
        self.now = NOW + SILENT_AFTER + 60
        key = self.records.check_silent_meters(1)["posted"][0]
        self.assertEqual(1, len(self.open_notices(key)))

    def open_notices(self, key):
        return self.db.connect().execute("SELECT id FROM dieter_notifications WHERE user_id=1 AND key=? "
                                         "AND done_at IS NULL AND dismissed_at IS NULL", (key,)).fetchall()

    def test_studio_216_failed_attempts_do_not_count_as_a_reading(self):
        notifier = FakeNotifier()
        monitor = UsageMonitor(self.db, clock=lambda: self.now)
        monitor.record_snapshot(1, self.claude_reading(NOW - 60))
        self.now = NOW + SILENT_AFTER
        monitor.record_refresh_failure(1, "anthropic", "claude_oauth_usage", "sign-in expired")
        result = self.records.check_silent_meters(1, notifier)
        self.assertEqual(1, len(result["posted"]))
        self.assertIn("sign-in expired", notifier.posts[0]["body"])

    def test_studio_216_meter_that_never_attempted_is_not_watched(self):
        notifier = FakeNotifier()
        self.assertEqual({"posted": [], "cleared": []}, self.records.check_silent_meters(1, notifier))
        self.assertEqual([], notifier.posts)

    def test_studio_216_meter_with_attempts_but_no_first_reading_alerts_after_grace(self):
        notifier = FakeNotifier()
        self.records.allowances(1)
        monitor = UsageMonitor(self.db, clock=lambda: self.now)
        monitor.record_refresh_failure(1, "anthropic", "claude_oauth_usage", "reader stopped")
        self.now += SILENT_AFTER - 1
        self.assertEqual([], self.records.check_silent_meters(1, notifier)["posted"])
        self.now += 2
        result = self.records.check_silent_meters(1, notifier)
        self.assertEqual(1, len(result["posted"]))
        self.assertIn("has not sent its first reading", notifier.posts[0]["body"])
        self.assertIn("reader stopped", notifier.posts[0]["body"])


class Studio216ReleasedBuildTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.temp.close()
        self.db = Database(self.temp.name)
        self.db.init()
        self.token = set_current_user_id(1)
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=lambda build_id: None)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        os.unlink(self.temp.name)

    def test_studio_216_intentional_duet_releases_do_not_trip_failed_twice(self):
        for reason in ("nothing to build while review waits", "prerequisite goes first"):
            build = self.builds.start(self.chats.create("Studio 216")["id"], "work", report_id=216)
            self.builds._set(build["id"], status="working", builder_lane="claude_duet",
                             claimed_by_worker="duet", lease_token="lease", lease_until=time.time() + 60)
            self.assertTrue(self.builds.duet_release(build["id"], "lease", "duet", reason))
        self.assertFalse(self.builds.failed_twice(report_id=216))

        for _ in range(2):
            build = self.builds.start(self.chats.create("Studio 216")["id"], "work", report_id=216)
            self.builds._set(build["id"], status="failed")
        self.assertTrue(self.builds.failed_twice(report_id=216))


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

    def test_studio_216_allowance_efficiency_shows_outcomes_and_uncertainty(self):
        class Builds:
            def timeline(inner, user_id, since, now):
                return {"builds": [
                    {"builder": "codex", "outcome": "shipped", "report_id": 216, "project_id": None,
                     "chat_id": 1, "pull_request": 545},
                    {"builder": "codex", "outcome": "failed", "report_id": 216, "project_id": None,
                     "chat_id": 1, "pull_request": None},
                    {"builder": "claude_code", "outcome": "checked", "report_id": 215, "project_id": None,
                     "chat_id": 2, "pull_request": None},
                ]}

            def codex_free_slots(inner, user_id):
                return [("pc", "pc/slot-2", {})]

        self.db.connect().executescript(
            "CREATE TABLE dieter_pr_reviews (pr INTEGER, created_at REAL);"
            f"INSERT INTO dieter_pr_reviews VALUES (545, {NOW});")
        self.db._commit()
        view = self.records.view(1, builds=Builds())
        codex = next(a for a in view["efficiency"]["allowances"] if a["key"] == "chatgpt_pool")
        self.assertEqual((2, 1, 1, 1, 1, 1),
                         (codex["runs"], codex["productive"], codex["failures"], codex["retries"],
                          codex["reviews"], codex["idle_slots"]))
        from jinja2 import Environment, FileSystemLoader
        html = Environment(loader=FileSystemLoader("core/ui")).from_string(
            '{% import "components.html" as ui %}{{ ui.usage_records(r) }}').render(r=view)
        for text in ("Allowance efficiency", "1 productive outcome from 2 runs", "1 failure", "1 retry",
                     "1 merge-gate review", "1 eligible slot free now", "Medium confidence"):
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

    def add_build(self, ago, status="replied", report_id=216, lane="codex", pull_request=None, model="codex",
                  chat_id=1):
        conn = self.builds._conn()
        conn.execute("INSERT INTO dieter_chat_builds (chat_id,user_id,status,pull_request,created_at,updated_at,"
                     "report_id,builder_lane,model) VALUES (?,1,?,?,?,?,?,?,?)",
                     (chat_id, status, pull_request, NOW - ago, NOW - ago, report_id, lane, model))
        self.db._commit()

    def worker(self, worker_id, slots=1, **capabilities):
        machine, slot = chat_slot_identity(worker_id)
        caps = dict({"dieter_repo": True, "dieter_connector": False, "gpu": False, "local_repos": [],
                     "on_pc": True}, **capabilities)
        self.db.connect().execute(
            "INSERT OR REPLACE INTO dieter_codex_workers (worker_id, seen_at, capabilities_json, machine_id, slot, "
            "slots) VALUES (?,?,?,?,?,?)", (worker_id, time.time(), json.dumps(caps), machine, slot, slots))
        self.db._commit()

    def codex_running(self, worker_id, chat_id):
        self.db.connect().execute(
            "INSERT INTO dieter_chat_builds (chat_id,user_id,status,created_at,updated_at,report_id,builder_lane,"
            "model,claimed_by_worker) VALUES (?,1,'working',?,?,NULL,'codex','codex',?)",
            (chat_id, time.time(), time.time(), worker_id))
        self.db._commit()

    def set_requirements(self, report_id, requirements):
        conn = self.db.connect()
        conn.execute("CREATE TABLE IF NOT EXISTS studio_execution_requirements (report_id INTEGER PRIMARY KEY, "
                     "requirements_json TEXT)")
        conn.execute("INSERT OR REPLACE INTO studio_execution_requirements VALUES (?,?)",
                     (report_id, json.dumps(requirements)))
        self.db._commit()

    def test_studio_216_idle_slot_names_missing_capability_and_build(self):
        self.worker("pc")
        self.add_build(45 * 60, status="queued", report_id=219, chat_id=4)
        self.set_requirements(219, ["dieter_connector"])
        slot = self.builds.codex_slots(1)[0]["slots"][0]
        self.assertEqual("nothing queued is eligible: build #1 for report #219 needs the Dieter connector",
                         slot["idle_reason"])

    def test_studio_216_idle_slot_names_overlapping_build(self):
        self.worker("pc")
        self.add_build(45 * 60, status="queued", report_id=219, chat_id=4)
        self.codex_running("other-pc", chat_id=4)
        slot = self.builds.codex_slots(1)[0]["slots"][0]
        self.assertEqual("nothing queued is eligible: build #1 for report #219 overlaps build #2 in the same conversation",
                         slot["idle_reason"])

    def test_studio_216_idle_slot_ignores_finished_report_dependencies(self):
        self.worker("pc")
        self.add_build(45 * 60, status="queued", report_id=219, chat_id=4)
        self.set_requirements(219, ["dieter_connector"])
        conn = self.builds._conn()
        conn.execute("INSERT INTO app_feedback_reports (id, title, raw_feedback, status) "
                     "VALUES (218, 'Finished prerequisite', 'Test report', 'done')")
        conn.execute("CREATE TABLE studio_report_order (report_id INTEGER PRIMARY KEY, after_json TEXT)")
        conn.execute("INSERT INTO studio_report_order (report_id, after_json) VALUES (219, '[218]')")
        self.db._commit()
        slot = self.builds.codex_slots(1)[0]["slots"][0]
        self.assertEqual("nothing queued is eligible: build #1 for report #219 needs the Dieter connector",
                         slot["idle_reason"])


if __name__ == "__main__":
    unittest.main()
