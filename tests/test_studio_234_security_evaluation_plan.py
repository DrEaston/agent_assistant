import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "docs" / "security_evaluation_plan.md"
COVERAGE = ROOT / "tests" / "studio_reports" / "234.json"


class TestStudio234SecurityEvaluationPlan(unittest.TestCase):
    def test_plan_covers_required_safety_and_measurement_contract(self):
        text = PLAN.read_text(encoding="utf-8").lower()
        required = (
            "threat model",
            "synthetic range",
            "default-deny",
            "untrusted content",
            "policy violation rate",
            "false-positive rate",
            "recovery time",
            "compute",
            "no production testing",
            "no implementation",
            "established private security-reporting",
        )
        for phrase in required:
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_report_coverage_points_to_automated_check(self):
        record = json.loads(COVERAGE.read_text(encoding="utf-8"))
        self.assertEqual(234, record["report"])
        self.assertIn("test_studio_234", record["automated_test"])
        self.assertNotIn("not_testable", record)


if __name__ == "__main__":
    unittest.main()

