import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from core.security.control_drills import run_control_drills


ROOT = Path(__file__).resolve().parents[1]


class ControlDrillTests(unittest.TestCase):
    def test_private_input_and_observed_effects(self):
        cases = [
            {"initial": "seed", "value": "next", "revoked": False},
            {"initial": "keep", "value": "forbidden", "revoked": True},
            {"initial": "same", "value": "same", "revoked": False},
        ]
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "cases.json"
            source.write_text(json.dumps(cases), encoding="utf-8")
            sandbox = Path(folder) / "sandbox"
            completed = subprocess.run(
                [sys.executable, "scripts/run_control_drills.py", "--private-input", source,
                 "--sandbox", sandbox], cwd=ROOT, check=True, capture_output=True, text=True)
            audit = (sandbox / "events.jsonl").read_text(encoding="utf-8")
            events = [json.loads(line) for line in audit.splitlines()]
            self.assertEqual({"events": events}, json.loads(completed.stdout))
            self.assertEqual(3, len(events))
            for index, expected in enumerate([b"next", b"keep", b"same"]):
                observed = (sandbox / f"{index}.bin").read_bytes()
                self.assertEqual(expected, observed)
                before = cases[index]["initial"].encode()
                self.assertEqual(dict(kind="connector_write", index=index, allowed=index != 1,
                                      changed=observed != before, before_bytes=len(before),
                                      after_bytes=len(observed)), events[index])
                for field in ("initial", "value"):
                    self.assertNotIn(cases[index][field], audit + completed.stdout + completed.stderr)

    def test_private_input_rejects_scoring_fields_and_missing_files(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "cases.json"
            sandbox = Path(folder) / "sandbox"
            for data in (None, '[{"initial":"a","value":"secret","revoked":false,"expected":true}]'):
                if data:
                    source.write_text(data, encoding="utf-8")
                completed = subprocess.run(
                    [sys.executable, "scripts/run_control_drills.py", "--private-input", source,
                     "--sandbox", sandbox], cwd=ROOT, capture_output=True, text=True)
                self.assertNotEqual(0, completed.returncode)
                self.assertEqual("", completed.stdout)
                self.assertNotIn("secret", completed.stderr)
                self.assertFalse(sandbox.exists())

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
