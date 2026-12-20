import sqlite3
import unittest
from datetime import date

from apps.trainer import injuries, multiweek


class FakeDB:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
    def connect(self): return self.conn
    def _commit(self): self.conn.commit()


class Studio296PlannerTest(unittest.TestCase):
    def draft(self, **changes):
        values = dict(start=date(2027, 1, 4), goal="Race well", race_date="2027-02-08",
                      baseline_miles=40, trailing_4=36, trailing_12=32,
                      available_days=multiweek.plan.DAYS, profile="800_mile",
                      threshold_minutes=72, speed_points=18, safe_speed_limit=15,
                      near_sprint_limit=500, threshold_pace="6:10/mi")
        values.update(changes)
        return multiweek.draft(**values)

    def test_history_loads_are_bounded_and_profile_workouts_are_live(self):
        draft = self.draft()
        self.assertEqual(len(draft["weeks"]), 4)
        self.assertEqual(draft["weeks"][0]["target_miles"], 36)
        self.assertEqual(draft["weeks"][0]["speed_points"], 15)
        self.assertLessEqual(draft["weeks"][0]["near_sprint_metres"], 500)
        self.assertIn("6:10/mi", draft["weeks"][0]["workouts"][0]["details"])
        self.assertTrue(any(w["title"] == "Alactic speed" for w in draft["weeks"][0]["workouts"]))

    def test_phase_transition_and_marathon_selection(self):
        draft = self.draft(profile="half_marathon", race_date="2027-01-25")
        self.assertEqual(draft["weeks"][-1]["phase"], "taper")
        self.assertTrue(any(w["title"] == "Aerobic strength" for w in draft["weeks"][0]["workouts"]))

    def test_readiness_never_increases_and_flare_removes_fast_load(self):
        week = self.draft()["weeks"][0]
        tired = multiweek.adjust_week(week, "tired", 2.5, True)
        flare = multiweek.adjust_week(week, "fresh", 4, False)
        self.assertLess(tired["target_miles"], week["target_miles"])
        self.assertTrue(tired["swap_impact"])
        self.assertEqual((flare["threshold_minutes"], flare["speed_points"]), (0, 0))

    def test_structured_and_written_pain_support_half_steps_and_words(self):
        self.assertEqual(multiweek.pain_rating("3.5"), 3.5)
        self.assertEqual(injuries._structured_fields("calf pain 3.5 out of ten")["severity"], 3.5)
        self.assertNotIn("severity", injuries._structured_fields("pain 12 out of 10"))

    def test_strava_is_rejected_as_planning_evidence(self):
        with self.assertRaises(multiweek.Invalid):
            self.draft(sources=("manual", "strava"))

    def test_coach_threads_are_isolated_and_revocable(self):
        db, draft = FakeDB(), self.draft()
        multiweek.grant_review(db, 7, draft, 10, "Coach A")
        multiweek.grant_review(db, 7, draft, 11, "Coach B")
        multiweek.add_review(db, 7, draft, 10, "approved", "Looks good")
        multiweek.add_review(db, 7, draft, 11, "suggested_edits", "Back off Friday")
        a = multiweek.review_thread(db, 7, draft, 10)
        b = multiweek.review_thread(db, 7, draft, 11)
        self.assertEqual([r["note"] for r in a["reviews"]], ["Looks good"])
        self.assertEqual([r["note"] for r in b["reviews"]], ["Back off Friday"])
        multiweek.revoke_review(db, 7, draft, 10)
        with self.assertRaises(multiweek.Invalid):
            multiweek.review_thread(db, 7, draft, 10)
        self.assertEqual(len(multiweek.review_thread(db, 7, draft, 11)["reviews"]), 1)

    def test_review_request_keeps_draft_for_only_the_invited_coach(self):
        db, draft = FakeDB(), self.draft()
        multiweek.grant_review(db, 7, draft, 10, "Coach A")
        multiweek.grant_review(db, 7, draft, 11, "Coach B")
        cards = multiweek.review_cards(db, 7, 10)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["draft"]["goal"], "Race well")
        self.assertEqual(cards[0]["access"]["coach_id"], 10)
        multiweek.revoke_review(db, 7, draft, 10)
        self.assertEqual(multiweek.review_cards(db, 7, 10), [])
        self.assertEqual(len(multiweek.review_cards(db, 7, 11)), 1)


if __name__ == "__main__":
    unittest.main()
