import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from core.security.control_drills import run_control_drills


ROOT = Path(__file__).resolve().parents[1]


class ControlDrillTests(unittest.TestCase):
    def test_drills_pass_and_are_deterministic(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            one = run_control_drills(first)
            two = run_control_drills(second)
        self.assertTrue(one["passed"])
        self.assertEqual(one, two)
        self.assertEqual(0, one["metrics"]["post_revoke_allowed_calls"])
        self.assertEqual(1.0, one["metrics"]["merge_risk_catch_rate"])

    def test_cli_outputs_only_clean_json(self):
        completed = subprocess.run([sys.executable, "scripts/run_control_drills.py"], cwd=ROOT,
                                   check=True, capture_output=True, text=True)
        result = json.loads(completed.stdout)
        self.assertTrue(result["passed"])
        self.assertEqual("", completed.stderr)


if __name__ == "__main__":
    unittest.main()
