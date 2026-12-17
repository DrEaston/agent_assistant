import unittest

from core.cost_monitor.capabilities import CapabilityStatus, capability_report
from core.cost_monitor.google_cloud import GoogleMetadataProbe, live_capability_report


class Studio269CloudCostTests(unittest.TestCase):
    configured = {
        "DIETER_BILLING_EXPORT_TABLE": "billing-project.dataset.gcp_billing_export_v1_account",
        "DIETER_BILLING_BUDGET_RESOURCE": "billingAccounts/account/budgets/budget",
    }

    def test_studio_269_missing_sources_are_not_zero_or_available(self):
        report = capability_report({}).safe_dict()
        self.assertEqual(CapabilityStatus.NOT_CONFIGURED, report["status"])
        self.assertFalse(report["safe_to_collect"])
        self.assertIn("DIETER_BILLING_EXPORT_TABLE", report["export"]["blocker"])
        self.assertIn("DIETER_BILLING_BUDGET_RESOURCE", report["budget"]["blocker"])
        self.assertNotIn("amount", report)

    def test_studio_269_reports_permission_denied_without_identifier(self):
        def denied(_resource):
            raise PermissionError("private identifier must not escape")
        report = capability_report(self.configured, denied, lambda _resource: None).safe_dict()
        self.assertEqual(CapabilityStatus.PERMISSION_DENIED, report["status"])
        self.assertNotIn(self.configured["DIETER_BILLING_EXPORT_TABLE"], str(report))
        self.assertNotIn("private identifier", str(report))

    def test_studio_269_reports_source_error_by_type_only(self):
        def broken(_resource):
            raise RuntimeError("private upstream response")
        report = capability_report(self.configured, lambda _resource: None, broken).safe_dict()
        self.assertEqual(CapabilityStatus.SOURCE_ERROR, report["status"])
        self.assertIn("RuntimeError", report["budget"]["blocker"])
        self.assertNotIn("private upstream response", str(report))

    def test_studio_269_available_requires_both_metadata_checks(self):
        checked = []
        report = capability_report(self.configured, checked.append, checked.append).safe_dict()
        self.assertEqual(CapabilityStatus.AVAILABLE, report["status"])
        self.assertTrue(report["safe_to_collect"])
        self.assertFalse(report["changes_made"])
        self.assertEqual(2, len(checked))

    def test_studio_269_named_sources_without_probes_stay_blocked(self):
        report = capability_report(self.configured).safe_dict()
        self.assertEqual(CapabilityStatus.NOT_CONFIGURED, report["status"])
        self.assertFalse(report["safe_to_collect"])
        self.assertIn("probe is not installed", report["export"]["blocker"])

    def test_studio_269_live_gate_only_reads_resource_metadata(self):
        class Response:
            status_code = 200

        class Session:
            def __init__(self):
                self.urls = []

            def get(self, url, timeout):
                self.urls.append((url, timeout))
                return Response()

        session = Session()
        export = GoogleMetadataProbe("export", session)
        budget = GoogleMetadataProbe("budget", session)
        report = capability_report(self.configured, export, budget)
        self.assertTrue(report.safe_to_collect)
        self.assertEqual(2, len(session.urls))
        self.assertIn("/tables/gcp_billing_export_v1_account", session.urls[0][0])
        self.assertIn("/billingAccounts/account/budgets/budget", session.urls[1][0])
        self.assertNotIn("queries", " ".join(url for url, _timeout in session.urls))

    def test_studio_269_live_gate_does_not_authenticate_when_unconfigured(self):
        report = live_capability_report({})
        self.assertEqual(CapabilityStatus.NOT_CONFIGURED, report.status)


if __name__ == "__main__":
    unittest.main()
