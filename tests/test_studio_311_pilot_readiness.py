"""Contract checks for Studio #311's non-operational pilot readiness package."""

import unittest
from pathlib import Path


class Studio311PilotReadinessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw = (Path(__file__).parents[1] / "docs" / "standalone_studio_pilot_readiness.md").read_text(
            encoding="utf-8"
        )
        cls.text = " ".join(raw.lower().split())

    def test_package_keeps_external_actions_behind_separate_gates(self):
        for boundary in (
            "does **not** authorize or perform a pilot",
            "no user is invited",
            "no environment is provisioned",
            "no credential is accepted",
            "maximum spend",
            "separate approvals for provisioning and",
            "public signup",
            "real providers",
            "merge",
            "deploy",
        ):
            with self.subTest(boundary=boundary):
                self.assertIn(boundary, self.text)

    def test_package_has_evidence_based_security_and_lifecycle_gates(self):
        for requirement in (
            "independent review packet",
            "two-workspace negative matrix",
            "default-deny egress",
            "opaque secret references",
            "emergency stop",
            "backup/restore",
            "audit export",
            "workspace export/removal",
            "runner revocation",
            "stop immediately",
            "go/no-go record",
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, self.text)

    def test_package_identifies_current_evidence_without_overclaiming(self):
        for evidence in (
            "test_studio_311_demo.py",
            "test_studio_311_workspace_kernel.py",
            "test_studio_311_byo_repo_runner.py",
            "test_studio_311_provider_adapters.py",
            "ready for security review, not for an external user",
        ):
            with self.subTest(evidence=evidence):
                self.assertIn(evidence, self.text)


if __name__ == "__main__":
    unittest.main()

