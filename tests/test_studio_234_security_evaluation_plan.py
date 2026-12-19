import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "docs" / "security_evaluation_plan.md"


class TestStudio234SecurityEvaluationPlan(unittest.TestCase):
    def test_studio_234_plan_covers_required_safety_and_measurement_contract(self):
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


if __name__ == "__main__":
    unittest.main()

