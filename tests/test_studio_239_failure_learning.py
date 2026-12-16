import unittest

from evals.shared import cluster_failures, normalize_failure
from evals.shared.failures import clustering_precision_recall


def ev(source_id, symptom, source="studio_regression", stage="save", **extra):
    return {"source_kind": source, "source_id": source_id, "stage": stage,
            "symptom": symptom, **extra}


class Studio239FailureLearningTests(unittest.TestCase):
    def test_studio_239_repeated_variants_group_and_different_failures_stay_apart(self):
        records = [
            ev("r1", "Timeout after 30 s saving list 4411", links={"eval_case": "correction-a"}),
            ev("h1", "timeout after 31s saving list 9", source="health_check", severity="high",
               links={"owner": "kitchen"}),
            ev("r2", "Wrong oven temperature shown", stage="render"),
        ]
        clusters = cluster_failures(records)
        self.assertEqual(2, len(clusters))
        repeated = clusters[0]
        self.assertEqual(2, repeated["count"])
        self.assertTrue(repeated["recurring"])
        self.assertEqual("high", repeated["severity"])
        self.assertEqual(["health_check", "studio_regression"], repeated["sources"])
        self.assertEqual(["correction-a"], repeated["eval_cases"])
        self.assertEqual(["kitchen"], repeated["owners"])
        self.assertEqual({"r1", "h1"}, {e["source_id"] for e in repeated["evidence"]})
        other = clusters[1]
        self.assertEqual(1, other["count"])
        self.assertFalse(other["covered_by_eval"])

    def test_studio_239_duplicates_counted_once_and_counterfactual_rejected(self):
        same = ev("r1", "Disk full")
        self.assertEqual(1, cluster_failures([same, dict(same)])[0]["count"])
        with self.assertRaises(ValueError):
            normalize_failure(ev("s1", "Disk full", counterfactual=True))
        with self.assertRaises(ValueError):
            normalize_failure(ev("s1", "Disk full", observed=False))
        with self.assertRaises(ValueError):
            normalize_failure(ev("s1", "x", source="shadow_run"))
        with self.assertRaises(ValueError):
            normalize_failure(ev("s1", ""))

    def test_studio_239_precision_recall_reports_unmatched(self):
        clusters = cluster_failures([ev("a", "Disk full"), ev("b", "disk full"), ev("c", "Bad token")])
        score = clustering_precision_recall(clusters, {"a": "x", "b": "x", "c": "y", "d": "y"})
        self.assertEqual(1.0, score["precision"])
        self.assertEqual(1.0, score["recall"])
        self.assertEqual(["d"], score["unmatched"])


if __name__ == "__main__":
    unittest.main()
