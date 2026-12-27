import sqlite3
import tempfile
import unittest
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
