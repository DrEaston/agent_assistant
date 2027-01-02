"""Calendar ownership, history-based drafting, and accepted block navigation."""
import re
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from apps.trainer import injuries, multiweek, plan, routes
from database import Database, reset_current_user_id, set_current_user_id


MONDAY = date(2031, 3, 3)


def block(**options):
    args = dict(start=MONDAY, goal="Track season", baseline_miles=24, available_days=plan.DAYS,
                long_run_minutes=120, profile="5k_10k")
    return multiweek.draft(**dict(args, **options))


class PlannerTest(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.db.init()
        self.addCleanup(self.db.connect().close)
        self.user = self.db.create_user("runner@example.com", "Runner", "x", "member")
        self.addCleanup(reset_current_user_id, set_current_user_id(self.user))
        self.store = plan.PlanStore(self.db)
        self.enterContext(patch.object(plan.clock, "today", return_value=MONDAY))
        self.enterContext(patch.dict(routes._state, db=self.db))

    def run_log(self, day, miles, source="coros", time="08:00", title="Run"):
        conn = self.db.connect()
        conn.execute("INSERT INTO trainer_imported_workouts "
                     "(external_id,user_id,source,started_at,distance_meters,workout_category,activity_type,"
                     "elapsed_time_seconds,title) VALUES (?,?,?,?,?,'run','Run',1200,?)",
                     (str(conn.total_changes), self.user, source, f"{day}T{time}", miles * plan.METERS_PER_MILE, title))
        self.db._commit()

    def test_shape_and_form_use_permitted_outings_and_active_weeks(self):
        for n in (1, 3, 4):
            start = MONDAY - timedelta(weeks=n)
            for i, miles in enumerate((4, 4, 6, 10)):
                self.run_log(start + timedelta(days=i), miles, "fit")
            day = start + timedelta(days=5)
            self.run_log(day, 1)
            self.run_log(day, 3, time="09:00")
            self.run_log(day, 1, "dieter", time="09:45")
            self.run_log(day, 20, "strava", time="10:00")
            self.run_log(day + timedelta(days=1), 22, "zepp")
        anchors = multiweek.history_anchors(self.db, self.user, MONDAY)
        self.assertEqual(anchors["typical_run_days"], 5)
        self.assertEqual(anchors["typical_easy_miles"], 4.5)
        self.assertEqual(anchors["min_run_miles"], 4)
        self.assertEqual(anchors["typical_long_miles"], 10)
        form = routes.multiweek_page().body.decode()
        self.assertEqual(len(re.findall('name="available_days"[^>]* checked', form)), 5)
        self.assertIn("4.0 mi minimum", form)
        self.store.save_week(MONDAY, miles_target=19)
        calendar = self.store.fill_week(MONDAY)
        self.assertTrue(any(s["kind"] == "rest" for s in calendar))
        self.assertTrue(all(s["miles"] >= 4 for s in calendar if s["is_run"]))

    def test_smaller_runner_and_race_fragments(self):
        for n in (1, 2, 3):
            start = MONDAY - timedelta(weeks=n)
            for i, miles in enumerate((2.5, 3, 5)):
                self.run_log(start + timedelta(days=i), miles)
            day = start + timedelta(days=4)
            self.run_log(day, 1)
            self.run_log(day, 8, time="08:45", title="Race")
            self.run_log(day, 1, time="09:30")
        anchors = multiweek.history_anchors(self.db, self.user, MONDAY)
        self.assertEqual(anchors["min_run_miles"], 2.5)
        self.assertEqual(anchors["typical_long_miles"], 5)
        self.assertEqual(anchors["typical_run_days"], 4)

    def test_floor_rest_long_run_time_cap_and_shakeout(self):
        shape = dict(min_run_miles=4, typical_long_miles=11, typical_run_days=5)
        for target in (19, 22, 28, 30):
            week = block(baseline_miles=target, **shape)["weeks"][0]
            runs = [s for s in week["sessions"] if s["kind"] in plan.RUN_KINDS]
            self.assertTrue(all(s["miles"] >= 4 for s in runs))
            self.assertLessEqual(len(runs), 5)
            self.assertTrue(any(s["kind"] == "rest" for s in week["sessions"]))
            self.assertLessEqual(week["target_miles"], target)
            if target >= 22:
                self.assertGreaterEqual(week["long_run_miles"], 8)
        self.assertEqual(block(long_run_minutes=70, **shape)["weeks"][0]["long_run_miles"], 7)
        race = block(race_date="2031-03-09", **shape)["weeks"][0]
        shake = next(s for s in race["sessions"] if s["title"] == "Pre-race shakeout")
        self.assertEqual((shake["miles"], shake["strides"]), (3, 4))

    def test_rounding_never_borrows_from_short_runs(self):
        for target in (19.8, 20.1, 22.3, 24.3, 30.1):
            for floor in (2.5, 4, 4.5, 5):
                runs = plan.draft_week(dict(miles=target, typical_run_days=5, min_run_miles=floor,
                                            typical_long_miles=2.5 * floor, daily_cap=6, long_cap=12), MONDAY)
                values = [s["miles"] for s in runs if s["kind"] in plan.RUN_KINDS]
                self.assertGreaterEqual(min(values), floor)
                self.assertLessEqual(round(sum(values), 1), target)

    def test_flare_recent_increase_and_stale_observations(self):
        def note(rating, **extra):
            return dict(dict(body_location="shin", severity=rating, trend="new", reported_at=str(MONDAY)), **extra)
        for last in (note(2), note(1, original_text="Pain flared again")):
            signal, _ = multiweek.injury_signal([note(3), note(1), last], MONDAY)
            self.assertEqual(signal, "worsening")
        signal, _ = multiweek.injury_signal([note(5, reported_at="2030-12-01"), note(2)], MONDAY)
        self.assertEqual(signal, "new")

    def test_declining_ratings_override_new_tag_but_not_other_active_pain(self):
        for i, (area, rating) in enumerate(zip(("left arch", "foot arch", "arch"), (3, 2, 1))):
            day = (MONDAY - timedelta(days=2-i)).isoformat()
            injuries.record(self.db, self.user, f"Note {i}", "manual", reported_at=day, observed_start=day,
                            body_location=area, trend="new", severity=rating)
        injuries.record(self.db, self.user, "Knee pain resolved", "manual", reported_at=str(MONDAY))
        anchors = multiweek.history_anchors(self.db, self.user, MONDAY)
        self.assertEqual(anchors["injury_trend"], "improving")
        self.assertIn("3/10 → 2/10 → 1/10", anchors["injury_summary"])
        self.assertIn('value="mild_manageable" selected', routes.multiweek_page().body.decode())
        anchors.update(trailing_4=24, trailing_12=32, proven_peak=38)
        draft = block(symptom_status="mild_manageable", **anchors)
        self.assertGreater(draft["weeks"][2]["target_miles"], 24 * 1.06)
        self.assertIn("back off", " ".join(draft["notes"]))
        for trend, rating in (("worsening", 2), ("improving", 4), ("new", 5)):
            rows = injuries.history(self.db, self.user)["observations"]
            signal, _ = multiweek.injury_signal([dict(body_location="calf", trend=trend, severity=rating,
                                                       reported_at=str(MONDAY)), *rows], MONDAY)
            held = block(injury_trend=signal, symptom_status="mild_manageable", speed_points=12)
            self.assertTrue(all(w["target_miles"] <= 24 and not w["speed_points"] for w in held["weeks"]))

    def test_legacy_overview_and_calendar_links(self):
        self.store.save_week(MONDAY, miles_target=16)
        self.store.add_session("2031-03-10", "long", "Park loop", 8)
        self.run_log(MONDAY, 3)
        form = routes.multiweek_page().body.decode()
        self.assertIn("3.0 / 16.0", form)
        self.assertIn('href="/apps/trainer/week?week=2031-03-10"', form)
        with patch.object(routes, "catch_up"):
            page = routes.this_week(None, str(MONDAY)).body.decode()
        for day in ("2031-02-24", "2031-03-10"):
            self.assertIn(f'href="/apps/trainer/week?week={day}"', page)
        self.assertIn('value="2031-03-10"', page)
        self.assertIn('href="/apps/trainer/plan">Current block', page)

    def test_shorter_replacement_owns_only_its_trailing_plans(self):
        multiweek.accept(block(weeks=8), self.store, weeks_limit=4)
        self.assertEqual(len(self.store.active_block()["weeks"]), 4)
        tail = self.store.sessions("2031-03-17")
        self.store.update_session(tail[0]["id"], status="done")
        independent = self.store.add_session("2031-03-19", "ride", "Cycle", 9)
        multiweek.accept(block(weeks=2, goal="Build", race_date="2031-03-16"), self.store, replace_existing=True)
        self.assertEqual({s["id"] for s in self.store.sessions("2031-03-17")}, {tail[0]["id"], independent["id"]})
        self.assertFalse(self.store.sessions("2031-03-24"))
        self.assertNotIn("2031-03-24", self.store.upcoming_weeks())
        self.assertEqual(self.db.connect().execute("SELECT count(*) FROM tr_blocks WHERE archived_at IS NOT NULL")
                         .fetchone()[0], 1)
        self.run_log(MONDAY, 4.5)
        overview = self.store.block_overview()
        self.assertEqual((overview["goal"], overview["profile"], overview["race_date"]),
                         ("Build", "5k_10k", "2031-03-16"))
        self.assertEqual(overview["weeks"][0]["actual"], 4.5)
        self.assertEqual(overview["weeks"][1]["week_type"], "race")
        self.assertIn("Revise / draft", routes.multiweek_page().body.decode())
        other = set_current_user_id(self.user + 1)
        try:
            self.assertIsNone(self.store.block_overview())
        finally:
            reset_current_user_id(other)

    def test_midweek_replacement_keeps_past_days_and_rolls_back_on_failure(self):
        multiweek.accept(block(), self.store)
        before = self.store.sessions(MONDAY)
        old = self.store.active_block()
        with patch.object(self.store, "add_session", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            multiweek.accept(block(goal="Replacement"), self.store, replace_existing=True)
        self.assertEqual(self.store.sessions(MONDAY), before)
        self.assertEqual(self.store.active_block(), old)
        with patch.object(plan.clock, "today", return_value=date(2031, 3, 6)):
            multiweek.accept(block(goal="Replacement"), self.store, replace_existing=True)
        after = self.store.sessions(MONDAY)
        self.assertEqual([s for s in after if s["day"] < "2031-03-06"],
                         [s for s in before if s["day"] < "2031-03-06"])
        self.assertFalse({s["id"] for s in before} & {s["id"] for s in after if s["day"] >= "2031-03-06"})
