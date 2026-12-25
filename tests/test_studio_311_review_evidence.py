"""Exact-commit review evidence for Studio #311."""

import unittest

from apps.studio_demo.review_evidence import build_review_evidence


class Studio311ReviewEvidenceTests(unittest.TestCase):
    def test_inventory_names_exact_commit_and_routes(self):
        evidence = build_review_evidence()

        self.assertRegex(evidence["commit"], r"^[0-9a-f]{40}$")
        unauthenticated = evidence["mounted_routes"]["authentication_disabled"]
        authenticated = evidence["mounted_routes"]["authentication_enabled"]
        self.assertIn("/now", unauthenticated)
        self.assertIn("/reports/{report_id}", authenticated)
        self.assertIn("/operator/stop", authenticated)
        self.assertNotIn("/kitchen", authenticated)
        self.assertNotIn("/login", unauthenticated)

    def test_inventory_records_fail_closed_external_boundaries(self):
        evidence = build_review_evidence()

        self.assertEqual([], evidence["outbound_destinations"])
        self.assertEqual([], evidence["secret_references"])
        self.assertEqual([], evidence["service_identities"]["external"])
        for capability in ("external_egress", "provider_spend", "github", "merge", "deploy"):
            with self.subTest(capability=capability):
                self.assertEqual("deny", evidence["policy_defaults"][capability])

    def test_inventory_is_machine_readable_and_complete_for_review(self):
        evidence = build_review_evidence()

        for field in (
            "commit", "tracked_checkout_clean", "mounted_routes", "outbound_destinations",
            "service_identities", "secret_references", "storage",
            "runner_capabilities", "policy_defaults", "review_documents",
        ):
            with self.subTest(field=field):
                self.assertIn(field, evidence)

        self.assertIn(
            "docs/standalone_studio_provisioning_package.md",
            evidence["review_documents"],
        )


if __name__ == "__main__":
    unittest.main()
