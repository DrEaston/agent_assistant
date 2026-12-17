import sqlite3
import unittest
from datetime import date

from apps.trainer import multiweek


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
