"""Contract checks for Studio #311's no-apply provisioning package."""

import unittest
from pathlib import Path


class Studio311ProvisioningPackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).parents[1] / "docs" / "standalone_studio_provisioning_package.md"
        cls.text = " ".join(path.read_text(encoding="utf-8").lower().split())

    def test_package_is_non_operational_and_preserves_separate_gates(self):
        for boundary in (
            "no executable provisioning",
            "changes no cloud setting",
            "incurs no cost",
            "provisioning still does not authorize an invitation",
            "no coding agent performs the apply",
            "real provider",
            "github write access",
            "merge",
            "deploy",
        ):
            with self.subTest(boundary=boundary):
                self.assertIn(boundary, self.text)

    def test_package_has_a_complete_bounded_resource_specification(self):
        for control in (
            "complete resource and sku allowlist",
            "`e2-small`, no gpu",
            "20 gib standard persistent disk",
            "at most 5 gib",
            "zero gpus",
            "no autoscaling",
            "alerts at $5, $10, $20, and $25",
            "plausible exposure to $25",
            "seven-day",
        ):
            with self.subTest(control=control):
                self.assertIn(control, self.text)

    def test_package_specifies_identity_network_and_data_boundaries(self):
        for control in (
            "identity and permission matrix",
            "no default compute engine service account",
            "separate unprivileged os users",
            "primitive project-wide owner, editor, and viewer roles are forbidden",
            "only tcp 443 is public",
            "default-deny egress",
            "no route, peering, identity, or destination to dieter production",
            "fresh sqlite file",
            "write-only backup identity",
        ):
            with self.subTest(control=control):
                self.assertIn(control, self.text)

    def test_package_requires_reviewed_plan_verification_and_teardown(self):
        for evidence in (
            "saved, machine-readable plan",
            "full iam permission expansion",
            "effective firewall routes",
            "destroy preview",
            "changed plan digest",
            "ordered internal-verification runbook",
            "teardown and zero-inventory proof",
            "no continuing sku",
        ):
            with self.subTest(evidence=evidence):
                self.assertIn(evidence, self.text)


if __name__ == "__main__":
    unittest.main()
