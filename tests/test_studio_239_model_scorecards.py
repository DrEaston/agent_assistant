"""Studio #239: task-specific scorecards preserve evidence boundaries."""

import unittest

from evals.shared.scorecards import ScorecardError, TAXONOMY_VERSION, build_scorecards


def trial(trial_id, *, provider="openai", status="passed", seed=1, stochastic=False,
          suite="capability", escapes=0, usage=None):
    return {
        "trial_id": trial_id, "task_id": "synthetic-task", "taxonomy_version": TAXONOMY_VERSION,
        "task_class": "localized_bug", "suite": suite, "status": status, "result_kind": "observed",
        "provider": provider, "model": "model-v1", "prompt_version": "prompt-v1",
        "harness_version": "harness-v1", "grader_version": "grader-v1",
        "environment_version": "environment-v1", "stochastic": stochastic, "seed": seed,
        "regression_escapes": escapes, "rework": None, "interventions": 0,
        "latency_ms": None, "usage": usage,
    }


class Studio239ModelScorecardTests(unittest.TestCase):
    def test_studio_239_scorecard_keeps_versions_trials_unknowns_and_provider_usage_separate(self):
        records = [
            trial("o1", usage={"tokens": 10, "cost": 0, "attributable": True}),
            trial("a1", provider="anthropic", usage=None),
        ]
        report = build_scorecards(records)
        self.assertEqual(len(report["scorecards"]), 2)
        self.assertIsNone(report["cross_provider_usage_comparison"])
        for card in report["scorecards"]:
            self.assertEqual(card["success"]["completed"], 1)
            self.assertEqual(len(card["trials"]), 1)
            self.assertIsNotNone(card["success"]["confidence_95"])
            self.assertIsNone(card["ranking"])
            self.assertEqual(card["usage"]["provider_scope"], card["provider"])
        anthropic = next(card for card in report["scorecards"] if card["provider"] == "anthropic")
        openai = next(card for card in report["scorecards"] if card["provider"] == "openai")
        self.assertEqual(openai["usage"]["cost"], 0)
        self.assertEqual(anthropic["usage"]["unknown"], 1)
        self.assertIsNone(anthropic["metrics"]["rework"]["total"])

    def test_studio_239_stochastic_eligibility_requires_repeats_and_clean_capability_evidence(self):
        one = build_scorecards([trial("s1", stochastic=True, seed=1)])["scorecards"][0]
        self.assertFalse(one["eligibility"]["eligible"])
        self.assertIn("stochastic_trials_need_three_distinct_seeds", one["eligibility"]["reasons"])

        three = build_scorecards([trial(f"s{seed}", stochastic=True, seed=seed) for seed in (1, 2, 3)])
        self.assertTrue(three["scorecards"][0]["eligibility"]["eligible"])

        failed = build_scorecards([trial("p"), trial("f", suite="regression", status="failed")])
        self.assertFalse(failed["scorecards"][0]["eligibility"]["eligible"])

    def test_studio_239_rejects_shadow_unversioned_and_unattributable_usage(self):
        shadow = trial("shadow")
        shadow["result_kind"] = "counterfactual"
        with self.assertRaises(ScorecardError):
            build_scorecards([shadow])
        unversioned = trial("old")
        unversioned["prompt_version"] = ""
        with self.assertRaises(ScorecardError):
            build_scorecards([unversioned])
        bad_usage = trial("usage", usage={"tokens": 5, "cost": None, "attributable": False})
        with self.assertRaises(ScorecardError):
            build_scorecards([bad_usage])
