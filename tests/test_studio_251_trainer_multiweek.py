import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from datetime import date
from pathlib import Path

from apps.trainer import multiweek, plan
from database import Database, reset_current_user_id, set_current_user_id


class FakeDB:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

    def connect(self):
        return self.conn

    def _commit(self):
        self.conn.commit()


class FakePlanStore:
    def __init__(self, occupied=()):
        self.occupied = set(occupied)

    def sessions(self, start):
        return [{"title": "Coach workout"}] if str(start) in self.occupied else []


class Studio251MultiweekPlanTest(unittest.TestCase):
    def test_studio_251_progression_is_capped_and_requires_acceptance(self):
        draft = multiweek.draft(start=date(2027, 1, 4), goal="Spring 10K", baseline_miles=40,
                                available_days=multiweek.plan.DAYS, minutes_per_day=90)
        targets = [w["target_miles"] for w in draft["weeks"]]
        self.assertEqual(targets, [40, 42, 44, 44])
        self.assertTrue(draft["requires_approval"])
        self.assertTrue(draft["can_accept"])

    def test_studio_251_missing_history_and_health_constraint_do_not_progress(self):
        missing = multiweek.draft(start="2027-01-04", goal="Return consistently", baseline_miles=0,
                                  available_days=("mon", "wed", "fri"), constraints="return after injury")
        self.assertEqual(len({w["target_miles"] for w in missing["weeks"]}), 1)
        self.assertTrue(any("professional review" in note for note in missing["notes"]))

    def test_studio_251_coach_plan_cannot_be_accepted_or_silently_overridden(self):
        draft = multiweek.draft(start="2027-01-04", goal="Threshold block", baseline_miles=30,
                                available_days=multiweek.plan.DAYS, mode="coached")
        self.assertFalse(draft["can_accept"])
        self.assertTrue(any("coach's plan" in note for note in draft["notes"]))

    def test_studio_251_availability_and_time_constrain_every_session(self):
        draft = multiweek.draft(start="2027-01-04", goal="Base", baseline_miles=50,
                                available_days=("mon", "wed", "sat"), minutes_per_day=40)
        for week in draft["weeks"]:
            self.assertTrue(all(multiweek.plan.DAYS[date.fromisoformat(s["day"]).weekday()] in ("mon", "wed", "sat") for s in week["sessions"]))
            self.assertTrue(all(not s.get("miles") or s["miles"] <= 4 for s in week["sessions"]))

    def test_studio_251_serialized_draft_is_versioned(self):
        draft = multiweek.draft(start="2027-01-04", goal="Base", baseline_miles=20,
                                available_days=("mon", "wed", "sat"))
        self.assertEqual(multiweek.deserialize(multiweek.serialize(draft))["version"], multiweek.VERSION)
        with self.assertRaises(multiweek.Invalid):
            multiweek.deserialize('{"version":"old"}')

    def test_studio_251_coached_decisions_are_audited_without_changing_plan(self):
        draft = multiweek.draft(start="2027-01-04", goal="Threshold", baseline_miles=30,
                                available_days=multiweek.plan.DAYS, mode="coached")
        store = FakePlanStore(("2027-01-04",))
        db = FakeDB()
        accepted = multiweek.record_decision(db, 7, draft, "athlete", "accept", store)
        declined = multiweek.record_decision(db, 7, draft, "coach", "decline", store)
        history = multiweek.decision_history(db, 7, draft)
        self.assertEqual([item["outcome"] for item in history], ["accept", "decline"])
        self.assertEqual(accepted["conflicts"], [{"start": "2027-01-04", "sessions": 1}])
        self.assertEqual(declined["actor"], "coach")
        self.assertEqual(store.sessions("2027-01-04"), [{"title": "Coach workout"}])

    def test_studio_251_weekly_adaptation_is_capped_and_requires_approval(self):
        suggestion = multiweek.weekly_adaptation(completed_miles=38, planned_miles=40,
                                                  current_target=40, key_completed=True)
        self.assertEqual(suggestion["decision"], "progress")
        self.assertEqual(suggestion["suggested_target"], 42)
        self.assertTrue(suggestion["requires_approval"])

    def test_studio_251_weekly_adaptation_reduces_for_recovery_or_missed_work(self):
        sore = multiweek.weekly_adaptation(completed_miles=40, planned_miles=40, current_target=40,
                                           review="Sore after the long run", key_completed=True)
        missed = multiweek.weekly_adaptation(completed_miles=20, planned_miles=40, current_target=40,
                                             key_completed=False)
        incomplete = multiweek.weekly_adaptation(completed_miles=38, planned_miles=40, current_target=40,
                                                 key_completed=False)
        self.assertEqual((sore["decision"], sore["suggested_target"]), ("reduce", 36))
        self.assertEqual((missed["decision"], missed["suggested_target"]), ("reduce", 36))
        self.assertEqual((incomplete["decision"], incomplete["suggested_target"]), ("maintain", 40))

    def test_studio_251_canonical_workout_is_in_sessions_saved_to_calendar(self):
        draft = multiweek.draft(start="2027-01-04", goal="Spring 10K", baseline_miles=40,
                                trailing_4=34, trailing_12=40, available_days=multiweek.plan.DAYS,
                                profile="5k_10k", threshold_minutes=60, threshold_pace="6:20/mi")
        sessions = draft["weeks"][0]["sessions"]
        key = next(s for s in sessions if s["kind"] == "workout")
        self.assertEqual(key["title"], "Controlled aerobic power")
        self.assertIn("3 x", key["details"])
        self.assertIn("6:20/mi", key["details"])
        self.assertIn("Warm up", key["details"])
        self.assertIn("Cool down", key["details"])
        self.assertIn("Planned total", key["details"])

    def test_studio_251_profiles_and_recovery_change_prescription_safely(self):
        common = dict(start="2027-01-04", goal="Race", baseline_miles=40, trailing_4=34,
                      trailing_12=40, available_days=multiweek.plan.DAYS, threshold_minutes=60,
                      speed_points=12, safe_speed_limit=12, near_sprint_limit=400,
                      threshold_pace="6:20/mi")
        middle = multiweek.draft(profile="800_mile", **common)
        marathon = multiweek.draft(profile="marathon", **common)
        middle_key = next(s for s in middle["weeks"][0]["sessions"] if s["kind"] == "workout")
        marathon_key = next(s for s in marathon["weeks"][0]["sessions"] if s["kind"] == "workout")
        self.assertNotEqual(middle_key["title"], marathon_key["title"])
        held = multiweek.draft(profile="5k_10k", injury_trend="worsening", **common)
        self.assertEqual(len({w["target_miles"] for w in held["weeks"]}), 1)
        self.assertTrue(all("progress only after symptoms improve" in w["load_reason"] for w in held["weeks"]))
        self.assertTrue(all(not any(s["kind"] == "workout" and s["title"] == "Hard workout"
                                    for s in w["sessions"]) for w in held["weeks"]))

    def test_studio_251_acceptance_calendar_readback_keeps_prescription(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = Database(str(Path(tmp) / "trainer.db")); db.init()
            user = db.create_user("synthetic@example.com", "Synthetic", "x", "member")
            token = set_current_user_id(user)
            try:
                store = plan.PlanStore(db)
                draft = multiweek.draft(start="2027-01-04", goal="Synthetic race", baseline_miles=36,
                                        trailing_4=32, trailing_12=38, available_days=plan.DAYS,
                                        profile="5k_10k", threshold_minutes=45, threshold_pace="6:30/mi",
                                        speed_points=10, safe_speed_limit=10, near_sprint_limit=300)
                multiweek.accept(draft, store)
                saved = store.week_view("2027-01-04", today=date(2027, 1, 4))
                key = next(s for d in saved["days"] for s in d["sessions"] if s["kind"] == "workout")
                sessions = [s for d in saved["days"] for s in d["sessions"]]
                self.assertEqual(key["title"], "Controlled aerobic power")
                self.assertIn("6:30/mi", key["details"])
                self.assertNotIn("Hard workout", key["title"])
                self.assertTrue(any("neuromuscular maintenance" in s["title"].lower() for s in sessions))
            finally:
                reset_current_user_id(token)
                if db.conn is not None:
                    db.conn.close()

    def test_studio_251_automatic_intent_changes_with_race_timing_and_keeps_mixed_stimuli(self):
        common = dict(start="2027-01-04", goal="Spring 5K", baseline_miles=36,
                      available_days=plan.DAYS, profile="5k_10k", threshold_minutes=60,
                      speed_points=12, safe_speed_limit=12, near_sprint_limit=400)
        no_race = multiweek.draft(**common)
        near_race = multiweek.draft(race_date="2027-02-01", **common)
        self.assertEqual(no_race["block"], "automatic")
        self.assertEqual(no_race["weeks"][0]["phase"], "rebuild_base")
        self.assertEqual(near_race["weeks"][0]["phase"], "race_specific")
        self.assertGreater(no_race["weeks"][0]["threshold_minutes"], 0)
        self.assertGreater(no_race["weeks"][0]["speed_points"], 0)
        self.assertGreater(near_race["weeks"][0]["speed_points"], no_race["weeks"][0]["speed_points"])
        self.assertIn("race timing", near_race["weeks"][0]["training_intent"]["explanation"])

    def test_studio_251_profile_override_and_recovery_change_balance_without_forcing_type(self):
        common = dict(start="2027-01-04", goal="Race", baseline_miles=36, available_days=plan.DAYS,
                      threshold_minutes=60, speed_points=12, safe_speed_limit=12, near_sprint_limit=400)
        middle = multiweek.draft(profile="800_mile", **common)
        marathon = multiweek.draft(profile="marathon", **common)
        self.assertGreater(middle["weeks"][0]["speed_points"], marathon["weeks"][0]["speed_points"])
        override = multiweek.draft(profile="800_mile", block="threshold", **common)
        self.assertGreater(override["weeks"][0]["threshold_minutes"], 0)
        self.assertGreater(override["weeks"][0]["speed_points"], 0)
        self.assertIn("complementary speed", override["weeks"][0]["training_intent"]["label"])
        constrained = multiweek.draft(profile="800_mile", injury_trend="worsening", **common)
        self.assertEqual(constrained["weeks"][0]["threshold_minutes"], 0)
        self.assertEqual(constrained["weeks"][0]["speed_points"], 0)

    def test_macrocycle_14_week_5k_build_with_deloads_dual_quality_and_taper(self):
        base_args = dict(
            start="2026-12-28", goal="Spring 5K + speed reserve", race_date="2027-04-03",
            baseline_miles=35, trailing_4=35, trailing_12=34, available_days=plan.DAYS,
            minutes_per_day=60, long_run_minutes=120, profile="5k_10k", weeks="to_race",
            threshold_minutes=120, speed_points=14, safe_speed_limit=14, near_sprint_limit=450,
            threshold_pace="6:15/mi", ride_aerobic_minutes=240,
        )
        standard = multiweek.draft(preserve_speed_reserve=False, **base_args)
        draft = multiweek.draft(preserve_speed_reserve=True, **base_args)
        self.assertEqual(len(draft["weeks"]), 14)
        self.assertEqual(len(draft["macrocycle"]), 14)
        # Preserve speed reserve lifts speed emphasis during base/threshold.
        self.assertGreater(draft["weeks"][0]["speed_points"], standard["weeks"][0]["speed_points"])
        # Cycling aerobic load is surfaced as a note without inflating run mileage.
        self.assertTrue(any("aerobic ride min/week" in n for n in draft["notes"]))
        # Phases progress through base -> sub_threshold -> race_specific -> 2-week taper.
        self.assertEqual(draft["weeks"][0]["phase"], "rebuild_base")
        self.assertEqual(draft["weeks"][4]["phase"], "sub_threshold")
        self.assertEqual(draft["weeks"][8]["phase"], "race_specific")
        self.assertEqual(draft["weeks"][12]["phase"], "taper")
        self.assertEqual(draft["weeks"][13]["phase"], "taper")
        # 3:1 deloads occur on weeks 4 and 8, but NOT week 12 immediately before taper.
        self.assertTrue(draft["weeks"][3]["is_deload"])
        self.assertTrue(draft["weeks"][7]["is_deload"])
        self.assertFalse(draft["weeks"][11]["is_deload"])
        self.assertLess(draft["weeks"][3]["target_miles"], draft["weeks"][2]["target_miles"])
        # Taper reduces monotonically from peak -> pre-taper -> race week.
        self.assertGreater(draft["weeks"][11]["target_miles"], draft["weeks"][12]["target_miles"])
        self.assertGreater(draft["weeks"][12]["target_miles"], draft["weeks"][13]["target_miles"])
        # Long run is NOT truncated to 6.0 mi by weekday minutes_per_day=60 when long_run_minutes=120.
        self.assertGreater(draft["weeks"][6]["long_run_miles"], 10.0)
        # Threshold volume progresses across build weeks (fixing clamping bug).
        self.assertGreater(draft["weeks"][5]["threshold_minutes"], draft["weeks"][0]["threshold_minutes"])
        # Race-specific week schedules BOTH race-specific speed AND threshold maintenance on calendar.
        rs_workouts = [s for s in draft["weeks"][8]["sessions"] if s["kind"] == "workout"]
        self.assertEqual(len(rs_workouts), 2)
        rs_titles = {s["title"] for s in rs_workouts}
        self.assertIn("Race-specific progression", rs_titles)
        self.assertIn("Controlled aerobic power", rs_titles)
        # Goal race and pre-race shakeout are placed on the exact race weekend.
        race_week_sessions = {s["day"]: s for s in draft["weeks"][13]["sessions"] if s["kind"] in ("race", "easy")}
        self.assertEqual(race_week_sessions["2027-04-03"]["kind"], "race")
        self.assertEqual(race_week_sessions["2027-04-02"]["title"], "Pre-race shakeout")

    def test_marathon_three_week_taper_tuneups_and_planned_down_weeks(self):
        draft = multiweek.draft(
            start="2027-01-04", goal="Spring Marathon", race_date="2027-04-25",
            baseline_miles=45, trailing_4=45, trailing_12=42, available_days=plan.DAYS,
            minutes_per_day=80, long_run_minutes=180, profile="marathon", weeks="to_race",
            tuneup_races="2027-03-07", down_weeks="6",
            threshold_minutes=180, speed_points=10, safe_speed_limit=10, near_sprint_limit=300,
        )
        self.assertEqual(len(draft["weeks"]), 16)
        # Marathon gets a 3-week progressive taper (weeks 14, 15, 16).
        self.assertEqual([w["phase"] for w in draft["weeks"][-3:]], ["taper", "taper", "taper"])
        taper_miles = [w["target_miles"] for w in draft["weeks"][-3:]]
        self.assertGreater(taper_miles[0], taper_miles[1])
        self.assertGreater(taper_miles[1], taper_miles[2])
        # Planned down week #6 is marked deload.
        self.assertTrue(draft["weeks"][5]["is_deload"])
        # Tune-up B-race on 2027-03-07 is placed as a race session.
        tuneup_week = next(w for w in draft["weeks"] if any(s["day"] == "2027-03-07" for s in w["sessions"]))
        self.assertEqual(tuneup_week["week_type"], "tuneup")
        self.assertTrue(any(s["day"] == "2027-03-07" and s["kind"] == "race" for s in tuneup_week["sessions"]))

    def test_rolling_acceptance_with_weeks_limit_and_skip_existing(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = Database(str(Path(tmp) / "trainer.db")); db.init()
            user = db.create_user("macro@example.com", "Macro", "x", "member")
            token = set_current_user_id(user)
            try:
                store = plan.PlanStore(db)
                draft = multiweek.draft(
                    start="2027-01-04", goal="Spring 5K", race_date="2027-04-03",
                    baseline_miles=36, available_days=plan.DAYS, profile="5k_10k",
                    weeks="to_race", threshold_minutes=90, speed_points=10, safe_speed_limit=10,
                )
                wrote_first = multiweek.accept(draft, store, weeks_limit=4)
                self.assertEqual(wrote_first, 4)
                self.assertTrue(store.sessions(draft["weeks"][3]["start"]))
                self.assertEqual(store.sessions(draft["weeks"][4]["start"]), [])
                # Without skip_existing, overlapping weeks raise Conflict.
                with self.assertRaises(multiweek.Conflict):
                    multiweek.accept(draft, store, weeks_limit=6)
                # With skip_existing=True, weeks 1-4 are untouched and weeks 5-6 are written.
                wrote_next = multiweek.accept(draft, store, weeks_limit=6, skip_existing=True)
                self.assertEqual(wrote_next, 2)
                self.assertTrue(store.sessions(draft["weeks"][5]["start"]))
            finally:
                reset_current_user_id(token)
                if db.conn is not None:
                    db.conn.close()

    def test_auto_weeks_symptom_status_baseline_override_and_replace_existing(self):
        # weeks="auto" spans full block to race date when race_date is set, else 4 weeks.
        auto_full = multiweek.draft(
            start="2026-12-28", goal="April 5K", race_date="2027-04-03",
            baseline_miles=19, trailing_4=19, trailing_12=28, baseline_override=26,
            available_days=plan.DAYS, profile="5k_10k", weeks="auto",
            injury_trend="new", symptom_status="mild_manageable",
            threshold_minutes=90, speed_points=12, safe_speed_limit=12,
        )
        auto_no_race = multiweek.draft(
            start="2026-12-28", goal="Base", baseline_miles=20, available_days=plan.DAYS, weeks="auto",
        )
        self.assertEqual(len(auto_full["weeks"]), 14)
        self.assertEqual(len(auto_no_race["weeks"]), 4)
        # Explicit starting mileage override within 12-week history is honored, and mild niggle builds gently (+3%).
        self.assertEqual(auto_full["weeks"][0]["target_miles"], 26.0)
        self.assertGreater(auto_full["weeks"][2]["target_miles"], 26.0)
        self.assertGreater(auto_full["weeks"][0]["threshold_minutes"], 0)
        # replace_existing replaces only 'planned' sessions and preserves 'done' sessions.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = Database(str(Path(tmp) / "trainer.db")); db.init()
            user = db.create_user("replace@example.com", "Replace", "x", "member")
            token = set_current_user_id(user)
            try:
                store = plan.PlanStore(db)
                old_planned = store.add_session("2026-12-28", "workout", "Old generic workout", 4.0)
                completed = store.add_session("2026-12-29", "easy", "Completed run", 5.0)
                store.update_session(completed["id"], status="done")
                with patch.object(plan.clock, "today", return_value=date(2026, 12, 28)):
                    wrote = multiweek.accept(auto_full, store, weeks_limit=4, replace_existing=True)
                self.assertEqual(wrote, 4)
                week_sessions = store.sessions("2026-12-28")
                titles = [s["title"] for s in week_sessions]
                self.assertNotIn("Old generic workout", titles)
                self.assertIn("Completed run", titles)
                self.assertTrue(any(s["title"] == "Controlled aerobic power" for s in week_sessions))
            finally:
                reset_current_user_id(token)
                if db.conn is not None:
                    db.conn.close()
