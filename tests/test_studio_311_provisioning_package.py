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

    def test_package_closes_independent_review_blockers(self):
        for control in (
            "pilot-only private certificate authority",
            "14-day leaf certificate",
            "ip subject alternative name",
            "normal renewal is deliberately disabled",
            "iap tcp forwarding to tcp 22 with os login",
            "35.235.240.0/20",
            "session no longer than 30 minutes",
            "maximum 15-minute lifetime",
            "root-readable anonymous pipe",
            "conditional bucket binding permits `storage.objects.get`",
            "append-only, hash-chained audit spool",
            "1 gib of cumulative non-iap internet response bytes",
            "missing, stale, unreadable, or reset counter leaves tcp 443 disabled",
            "even if the https endpoint is continuously attacked",
        ):
            with self.subTest(control=control):
                self.assertIn(control, self.text)

    def test_package_closes_writer_and_restore_authority_gap(self):
        for control in (
            "`iam.serviceaccounts.getaccesstoken`",
            "restore-reader service identity",
            "requires no runtime iam edit",
            "neither can expand its own access",
            "`storage.buckets.setiampolicy`",
            "changed policy `etag`",
            "never authorizes project owner, editor, storage admin",
        ):
            with self.subTest(control=control):
                self.assertIn(control, self.text)

    def test_restore_uses_immutable_predeclared_backup_names(self):
        for control in (
            "`backup/day-1.sqlite.enc` through `backup/day-7.sqlite.enc`",
            "explicit or of those seven full resource names",
            "not a prefix, wildcard, runtime substitution, or operator-selected name",
            "sends `ifgenerationmatch=0`",
            "cannot overwrite an existing slot",
            "up to seven restorable backups",
            "rejects duplicate day entries",
            "anything outside the allowlist",
            "binding cannot restrict an object generation",
            "exact numeric object generation",
            "exact `generation` query parameter",
            "`ifgenerationmatch` precondition",
            "response metadata whose name or generation does not equal the manifest",
            "policy `etag` is never used for object selection",
        ):
            with self.subTest(control=control):
                self.assertIn(control, self.text)

    def test_package_fail_closes_public_request_log_cost(self):
        for control in (
            "firewall logging is disabled on the public tcp 443 rule",
            "does not emit per-request access logs",
            "boot-persistent 64 mib local quota",
            "drops new and established public tcp 443 traffic before the reverse proxy",
            "256 mib cumulative counter",
            "zero request-generated cloud-log ingestion",
            "including billing-reporting delay through automatic stop",
        ):
            with self.subTest(control=control):
                self.assertIn(control, self.text)


if __name__ == "__main__":
    unittest.main()
