"""Contract checks for Studio #311's non-operational pilot readiness package."""

import unittest
from pathlib import Path


class Studio311PilotReadinessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        docs = Path(__file__).parents[1] / "docs"
        raw = (docs / "standalone_studio_pilot_readiness.md").read_text(
            encoding="utf-8"
        )
        cls.text = " ".join(raw.lower().split())
        hosting_raw = (docs / "standalone_studio_hosting_design.md").read_text(encoding="utf-8")
        cls.hosting_text = " ".join(hosting_raw.lower().split())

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

    def test_hosting_design_is_non_operational_and_keeps_separate_gates(self):
        for boundary in (
            "not permission to provision anything",
            "separate curtis approvals",
            "provisioning approval permits setup and internal verification only",
            "it does not permit an invitation",
            "no route or identity to dieter production",
            "real providers",
            "merge",
            "deploy",
        ):
            with self.subTest(boundary=boundary):
                self.assertIn(boundary, self.hosting_text)

    def test_hosting_design_has_an_explicit_bounded_cost_proposal(self):
        for control in (
            "one `e2-small`",
            "$10 operating target",
            "$25.00",
            "$25 absolute calendar-month approval ceiling",
            "budget is an alert, not a guaranteed hard cap",
            "infrastructure allowlist",
            "one vm, zero gpus, no autoscaling",
            "seven-day timer",
            "any unbounded or unexplained cost path is a blocking finding",
        ):
            with self.subTest(control=control):
                self.assertIn(control, self.hosting_text)

    def test_hosting_design_preserves_isolation_and_teardown_evidence(self):
        for requirement in (
            "fresh service identity",
            "default-deny egress",
            "no inbound port",
            "authentication",
            "backup restore",
            "export/removal",
            "teardown transcript",
            "loopback-only local demo",
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, self.hosting_text)


if __name__ == "__main__":
    unittest.main()

