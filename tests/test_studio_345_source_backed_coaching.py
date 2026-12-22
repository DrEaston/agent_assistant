import unittest
from datetime import date

from apps.trainer import coaching, guidance, multiweek


def inputs(**changes):
    value = {"recovery": "good", "tolerance": "as_intended", "comparable_exposures": 3,
             "evidence": [{"source": "coros", "measure": "duration", "date": "2026-12-20"}],
             "missing": [], "symptoms": []}
    value.update(changes)
    return value


class Studio345DecisionRulesTest(unittest.TestCase):
    def test_gate_precedence_defeats_nominal_progression(self):
        self.assertEqual(coaching.decide(inputs(symptoms=["new pain"]))["rule_id"], "safety.symptom")
        self.assertEqual(coaching.decide(inputs(coach_conflict=True))["rule_id"], "authority.coach_conflict")
        self.assertEqual(coaching.decide(inputs(missing=["recovery_note"]))["rule_id"], "evidence.missing")
        self.assertEqual(coaching.decide(inputs(tolerance="poor"))["rule_id"], "response.poor_tolerance")

    def test_logistical_miss_differs_from_poor_tolerance_without_catch_up(self):
        logistical = coaching.decide(inputs(missed_reason="logistical"))
        poor = coaching.decide(inputs(tolerance="poor"))
        self.assertEqual((logistical["decision"], poor["decision"]), ("maintain", "modify"))
        self.assertIn("Drop the missed session", logistical["alternatives"])
        self.assertIn("not repaid", poor["reason"])

    def test_restricted_evidence_holds_familiar_work(self):
        result = coaching.decide(inputs(evidence=[{"source": "strava", "measure": "effort"}]))
        self.assertEqual((result["decision"], result["confidence"]), ("maintain", "low"))
        self.assertEqual(result["evidence"], [])
        self.assertEqual(result["restricted_evidence"][0]["source"], "strava")

    def test_one_lever_progression_and_provisional_constants(self):
        original = {"volume": 6, "pace": "controlled", "recovery": 120}
        progressed = coaching.progress_one_lever(original, "volume", 7)
        self.assertEqual(progressed["pace"], original["pace"])
        self.assertEqual(progressed["recovery"], original["recovery"])
        self.assertEqual(progressed["progressed_lever"], "volume")
        self.assertTrue(all(x["class"] == "provisional_policy"
                            for x in coaching.decide(inputs())["provisional_constants"].values()))

    def test_conversation_preserves_decision_and_supplied_sources(self):
        result = coaching.decide(inputs())
        rendered = coaching.explain(result)
        self.assertEqual((rendered["decision_id"], rendered["decision"]),
                         (result["decision_id"], result["decision"]))
        self.assertEqual(rendered["references"], result["references"])
        self.assertFalse(rendered["automatic_plan_change"])

    def test_existing_guidance_exposes_the_same_bounded_conversation_contract(self):
        result = guidance.recommend(inputs(planned_load=10, completed_load=10, prior_week_load=10,
                                           consistent_weeks=3))
        self.assertEqual(result["conversation"]["decision_id"], result["decision_id"])
        self.assertEqual(result["conversation"]["decision"], result["decision"])
        self.assertEqual(result["conversation"]["references"], result["references"])
        self.assertEqual(result["rule_version"], coaching.VERSION)


class Studio345PlannerContrastTest(unittest.TestCase):
    def test_event_and_800_profile_contrasts(self):
        cases = [coaching.stimulus_slots(event) for event in
                 ("800_mile", "5k_10k", "half_marathon", "marathon")]
        self.assertEqual(len({case["destination"] for case in cases}), 4)
        self.assertEqual(len({case["workouts"][0]["title"] for case in cases}), 4)
        speed = coaching.stimulus_slots("800_mile", "speed")
        endurance = coaching.stimulus_slots("800_mile", "endurance")
        self.assertEqual((speed["workouts"][0]["title"], endurance["workouts"][0]["title"]),
                         ("Aerobic support", "Aerobic power"))

    def test_double_threshold_requires_all_prerequisites(self):
        self.assertFalse(coaching.stimulus_slots("5k_10k", advanced=True, controlled=True)["double_threshold_available"])
        selected = coaching.stimulus_slots("5k_10k", advanced=True, controlled=True,
                                           double_threshold_selected=True)
        self.assertTrue(selected["double_threshold_available"])
        self.assertTrue(any("double-threshold" in x["title"] for x in selected["workouts"]))

    def test_held_out_800_goal_is_individualized_not_a_universal_template(self):
        common = dict(start=date(2027, 1, 4), goal="Progress repeated 400 m quality", race_date="2027-02-08",
                      baseline_miles=36, trailing_4=34, trailing_12=32,
                      available_days=multiweek.plan.DAYS, threshold_pace="controlled")
        speed = multiweek.draft(profile="800_mile", athlete_profile="speed", **common)
        endurance = multiweek.draft(profile="800_mile", athlete_profile="endurance", **common)
        five_k = multiweek.draft(profile="5k_10k", athlete_profile="endurance", **common)
        marathon = multiweek.draft(profile="general", athlete_profile="endurance", **common)
        titles = [x["weeks"][0]["workouts"][0]["title"] for x in (speed, endurance, five_k, marathon)]
        self.assertEqual(titles, ["Aerobic support", "Aerobic power", "Controlled aerobic power", "Aerobic durability"])
        self.assertFalse(speed["automatic_plan_change"])

    def test_age_alone_changes_no_rule_but_recovery_does(self):
        younger = coaching.decide(inputs(age=30)); masters = coaching.decide(inputs(age=61))
        self.assertEqual((younger["rule_id"], younger["decision"]),
                         (masters["rule_id"], masters["decision"]))
        self.assertEqual(coaching.decide(inputs(age=61, recovery="poor"))["decision"], "modify")

    def test_taper_reduces_volume_but_retains_familiar_intensity(self):
        result = coaching.decide(inputs(taper_ready=True))
        self.assertEqual((result["rule_id"], result["decision"]), ("transition.taper", "modify"))
        self.assertIn("Retain familiar intensity", result["alternatives"][1])


if __name__ == "__main__":
    unittest.main()
