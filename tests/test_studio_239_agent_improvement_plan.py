"""Studio #239: the improvement plan keeps a complete, bounded evidence lifecycle."""
from pathlib import Path
import unittest


PLAN = (Path(__file__).parents[1] / "docs" / "agent_improvement_plan.md").read_text(encoding="utf-8")


class Studio239AgentImprovementPlanTests(unittest.TestCase):
    def test_studio_239_plan_covers_required_lifecycle_and_boundaries(self):
        for phase in ("correction_pilot", "failure_learning", "replay_shadow", "model_scorecards",
                      "release_gates", "operations"):
            self.assertIn(f"`{phase}`", PLAN)
        for requirement in ("correction becomes one regression eval", "statistical", "mock MCP",
                            "Counterfactual", "task taxonomy", "autonomy profiles", "policy version",
                            "rollback", "exact denominators", "criteria are frozen"):
            self.assertIn(requirement.lower(), PLAN.lower())
        for existing in ("#145", "#173", "#235", "#224", "#164", "#234", "#240"):
            self.assertIn(existing, PLAN)
        self.assertIn("reserved approvals can never be delegated", PLAN)
        self.assertIn("No decision or spending is required", PLAN)


if __name__ == "__main__":
    unittest.main()
