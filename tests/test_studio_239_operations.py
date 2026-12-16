"""Studio #239: operations stay exact, actionable, and honest."""
import unittest

from evals.shared.operations import OperationsReportError, build_operations_report


def event(event_id, case_id, outcome, **extra):
    return {"event_id": event_id, "case_id": case_id, "owner": "eval-owner",
            "evidence_ref": f"evidence:{event_id}", "outcome": outcome,
            "result_kind": "observed", **extra}


class Studio239OperationsTests(unittest.TestCase):
    def test_studio_239_metrics_use_exact_denominators_and_keep_missing_distinct(self):
        report = build_operations_report([
            event("e1", "case-a", "passed", correction=True, case_captured=True,
                  correction_to_test_hours=2, monitor_present=True),
            event("e2", "case-b", "failed", correction=True, case_captured=False,
                  release_escape=True, intervention=True),
            event("e3", "case-c", "incomplete"),
        ])
        self.assertEqual(report["rates"]["suite_success"],
                         {"numerator": 1, "denominator": 2, "rate": .5})
        self.assertEqual(report["rates"]["correction_capture"],
                         {"numerator": 1, "denominator": 2, "rate": .5})
        self.assertEqual(report["durations"]["correction_to_test_hours"],
                         {"known": 1, "missing": 2, "average": 2.0})

    def test_studio_239_detects_flaky_saturated_cases_and_owner_alerts(self):
        rows = [event(f"stable-{n}", "stable", "passed") for n in range(5)]
        rows += [event("f1", "flaky", "passed"),
                 event("f2", "flaky", "failed", severity="critical")]
        report = build_operations_report(rows)
        self.assertEqual(report["health"],
                         {"flaky_cases": ["flaky"], "saturated_cases": ["stable"]})
        self.assertTrue(all(alert["owner"] and alert["evidence_ref"]
                            for alert in report["alerts"]))

    def test_studio_239_rejects_counterfactuals_and_makes_no_causal_claim(self):
        report = build_operations_report([])
        self.assertIsNone(report["rates"]["suite_success"]["rate"])
        self.assertIsNone(report["causal_claim"])
        with self.assertRaises(OperationsReportError):
            build_operations_report([{**event("e1", "case", "passed"),
                                      "result_kind": "counterfactual"}])
