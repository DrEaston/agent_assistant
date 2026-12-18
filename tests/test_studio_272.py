"""Risk-classifier regression coverage for Studio #272."""

import importlib.util
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _risk_module():
    spec = importlib.util.spec_from_file_location("merge_risk_272", ROOT / ".github" / "scripts" / "merge_risk.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Studio272RiskTests(unittest.TestCase):
    def setUp(self):
        self.risk = _risk_module()

    def test_studio_272_persistence_security_and_approval_flow_are_high_risk(self):
        expected = {
            "cloud_persistence.py": "Cloud Storage persistence",
            "core/security/permissions.py": "security permissions",
            "approval_flow.py": "approval flow",
        }
        for path, reason in expected.items():
            with self.subTest(path=path):
                level, reasons = self.risk.classify([path])
                self.assertEqual(level, "high")
                self.assertIn(reason, reasons[0])

    def test_studio_272_rename_away_from_high_risk_path_stays_high_risk(self):
        diff = (
            "diff --git a/core/security/permissions.py b/core/access/permissions.py\n"
            "similarity index 100%\n"
            "rename from core/security/permissions.py\n"
            "rename to core/access/permissions.py\n"
        )
        paths, added = self.risk.parse_diff(diff)
        self.assertEqual(paths, ["core/security/permissions.py", "core/access/permissions.py"])
        level, reasons = self.risk.classify(paths, added)
        self.assertEqual(level, "high")
        self.assertIn("core/security/permissions.py", reasons[0])

    def test_studio_272_existing_destination_additions_are_preserved(self):
        diff = (
            "diff --git a/apps/example/old.py b/apps/example/new.py\n"
            "--- a/apps/example/old.py\n"
            "+++ b/apps/example/new.py\n"
            "+CREATE TABLE example (id INTEGER)\n"
        )
        paths, added = self.risk.parse_diff(diff)
        self.assertEqual(added["apps/example/old.py"], [])
        self.assertEqual(added["apps/example/new.py"], ["CREATE TABLE example (id INTEGER)"])
        self.assertEqual(self.risk.classify(paths, added)[0], "high")


if __name__ == "__main__":
    unittest.main()
