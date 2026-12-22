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

    def test_guidance_uses_canonical_rules_for_every_acceptance_gate(self):
        common = dict(planned_load=10, completed_load=10, prior_week_load=10, consistent_weeks=3)
        cases = (({"mode": "coached", "coach_conflict": True}, "review"),
                 ({"tolerance": "poor"}, "modify"),
                 ({"missed_reason": "logistical"}, "maintain"),
                 ({"taper_ready": True}, "modify"))
        for changes, expected in cases:
            with self.subTest(changes=changes):
                result = guidance.recommend(inputs(**common, **changes))
                self.assertEqual(result["decision"], expected)
                self.assertEqual(result["conversation"]["decision"], expected)


class Studio345PlannerContrastTest(unittest.TestCase):
    def test_event_and_800_profile_contrasts(self):
        cases = [coaching.stimulus_slots(event, threshold_minutes=40, speed_points=12,
                                         near_sprint_metres=400) for event in
                 ("800_mile", "5k_10k", "half_marathon", "marathon")]
        self.assertEqual(len({case["destination"] for case in cases}), 4)
        self.assertEqual(len({case["workouts"][0]["title"] for case in cases}), 4)
        speed = coaching.stimulus_slots("800_mile", "speed", threshold_minutes=40)
        endurance = coaching.stimulus_slots("800_mile", "endurance", threshold_minutes=40)
        self.assertEqual((speed["workouts"][0]["title"], endurance["workouts"][0]["title"]),
                         ("Aerobic support", "Aerobic power"))

    def test_double_threshold_requires_all_prerequisites(self):
        self.assertFalse(coaching.stimulus_slots("5k_10k", advanced=True, controlled=True)["double_threshold_available"])
        selected = coaching.stimulus_slots("5k_10k", advanced=True, controlled=True,
                                           double_threshold_selected=True)
        self.assertTrue(selected["double_threshold_available"])
        self.assertTrue(any("double-threshold" in x["title"] for x in selected["workouts"]))

    def test_contrast_cases_change_real_dose_and_general_is_not_marathon(self):
        common = dict(threshold_minutes=48, speed_points=16, near_sprint_metres=500)
        speed = coaching.stimulus_slots("800_mile", "speed", **common)
        endurance = coaching.stimulus_slots("800_mile", "endurance", **common)
        five_k = coaching.stimulus_slots("5k_10k", "endurance", **common)
        marathon = coaching.stimulus_slots("marathon", "endurance", **common)
        general = coaching.stimulus_slots("general", "balanced", **common)
        self.assertNotEqual(speed["workouts"][0]["details"], endurance["workouts"][0]["details"])
        self.assertEqual([x["workouts"][0]["dose"]["minutes"] for x in (speed, five_k, marathon)], [24, 32, 48])
        self.assertNotEqual(general["destination"], marathon["destination"])

    def test_zero_budget_and_active_injury_suppress_fast_prescriptions(self):
        novice = coaching.stimulus_slots("800_mile", threshold_minutes=0, speed_points=0,
                                         near_sprint_metres=0)
        self.assertEqual([w["title"] for w in novice["workouts"]], ["Easy aerobic familiarization"])
        injured = multiweek.draft(start=date(2027, 1, 4), goal="Return safely", baseline_miles=20,
                                  available_days=multiweek.plan.DAYS, profile="800_mile",
                                  threshold_minutes=60, speed_points=20, safe_speed_limit=20,
                                  near_sprint_limit=500, injury_trend="active")
        self.assertEqual(injured["weeks"][0]["threshold_minutes"], 0)
        self.assertEqual([w["title"] for w in injured["weeks"][0]["workouts"]],
                         ["Easy aerobic familiarization"])

    def test_held_out_800_goal_is_individualized_not_a_universal_template(self):
        common = dict(start=date(2027, 1, 4), goal="Progress repeated 400 m quality", race_date="2027-02-08",
                      baseline_miles=36, trailing_4=34, trailing_12=32,
                      available_days=multiweek.plan.DAYS, threshold_pace="controlled",
                      threshold_minutes=120, speed_points=24, safe_speed_limit=20,
                      near_sprint_limit=600)
        speed = multiweek.draft(profile="800_mile", athlete_profile="speed", **common)
        endurance = multiweek.draft(profile="800_mile", athlete_profile="endurance", **common)
        five_k = multiweek.draft(profile="5k_10k", athlete_profile="endurance", **common)
        marathon = multiweek.draft(profile="marathon", athlete_profile="endurance", **common)
        general = multiweek.draft(profile="general", athlete_profile="balanced", **common)
        titles = [x["weeks"][0]["workouts"][0]["title"]
                  for x in (speed, endurance, five_k, marathon, general)]
        self.assertEqual(titles, ["Aerobic support", "Aerobic power", "Controlled aerobic power",
                                  "Aerobic durability", "General aerobic development"])
        self.assertEqual((marathon["profile"], general["profile"]), ("marathon", "general"))
        self.assertFalse(speed["automatic_plan_change"])

    def test_held_out_800_week_has_concrete_conditional_one_lever_progression(self):
        plan = multiweek.draft(
            start=date(2027, 1, 4), goal="Progress repeated 400 m quality", race_date="2027-02-08",
            baseline_miles=36, trailing_4=34, trailing_12=32, available_days=multiweek.plan.DAYS,
            profile="800_mile", athlete_profile="speed", threshold_pace="controlled",
            threshold_minutes=120, speed_points=24, safe_speed_limit=20, near_sprint_limit=600,
        )
        specific = [week["workouts"][2] for week in plan["weeks"]]
        self.assertEqual([(item["dose"]["reps"], item["dose"]["metres"]) for item in specific],
                         [(6, 400)] * 4)
        self.assertEqual([item["dose"]["progressed_lever"] for item in specific],
                         ["familiar", "recovery", "pace", "hold"])
        self.assertIn("only after the prior version", specific[1]["details"])
        self.assertIn("otherwise repeat or reduce", specific[2]["details"])
        self.assertIn("slightly faster", specific[2]["details"])

    def test_race_specific_prescriptions_differ_by_event_and_profile(self):
        common = dict(phase="race_specific", threshold_minutes=40, speed_points=16,
                      near_sprint_metres=400)
        speed = coaching.stimulus_slots("800_mile", "speed", **common)["workouts"][2]
        endurance = coaching.stimulus_slots("800_mile", "endurance", **common)["workouts"][2]
        five_k = coaching.stimulus_slots("5k_10k", "endurance", **common)["workouts"][2]
        general = coaching.stimulus_slots("general", "balanced", **common)["workouts"][2]
        self.assertEqual([(item["dose"]["reps"], item["dose"]["metres"])
                          for item in (speed, endurance, five_k, general)],
                         [(6, 400), (4, 600), (5, 1000), (5, 600)])
        self.assertEqual(general["title"], "Varied aerobic progression")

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
