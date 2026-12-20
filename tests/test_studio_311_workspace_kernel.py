"""Studio #311 phase 2 workspace/policy kernel security tests."""
import tempfile
import unittest
from pathlib import Path

from apps.studio_demo.policy import WorkspaceAccessDenied, WorkspaceContext, WorkspacePolicyBlocked
from apps.studio_demo.store import DemoStore, seed

class WorkspaceKernelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.path = Path(self.tmp.name) / "kernel.db"
        seed(self.path)
        self.owner = DemoStore(self.path, WorkspaceContext("sample-owner", 1))

    def tearDown(self):
        self.tmp.cleanup()

    def test_unknown_and_foreign_actors_cannot_use_ids_as_authority(self):
        for actor, workspace in (("unknown", 1), ("other-owner", 1), ("sample-owner", 2)):
            store = DemoStore(self.path, WorkspaceContext(actor, workspace))
            for operation in (store.workspace, store.reports, store.questions, store.claims, store.audit):
                with self.assertRaises(WorkspaceAccessDenied): operation()
            with self.assertRaises(WorkspaceAccessDenied): store.report(101)
            with self.assertRaises(WorkspaceAccessDenied): store.admit_job(101)

    def test_roles_are_enforced_below_routes(self):
        reviewer = DemoStore(self.path, WorkspaceContext("sample-reviewer", 1))
        runner = DemoStore(self.path, WorkspaceContext("sample-runner", 1))
        self.assertTrue(reviewer.reports())
        with self.assertRaises(WorkspaceAccessDenied): reviewer.set_emergency_stop(True)
        with self.assertRaises(WorkspaceAccessDenied): runner.audit()
        with self.assertRaises(WorkspaceAccessDenied): runner.export_workspace()

    def test_limits_egress_and_emergency_stop_fail_closed(self):
        with self.assertRaises(WorkspacePolicyBlocked): self.owner.admit_job(103, cost_cents=1)
        with self.assertRaises(WorkspacePolicyBlocked): self.owner.admit_job(103, requests_egress=True)
        self.owner.set_emergency_stop(True)
        with self.assertRaises(WorkspacePolicyBlocked): self.owner.admit_job(103)

    def test_runner_cannot_claim_foreign_job_and_stop_blocks_claim(self):
        runner = DemoStore(self.path, WorkspaceContext("sample-runner", 1))
        with self.assertRaises(WorkspaceAccessDenied): runner.claim_job(2, "synthetic-local-runner")
        self.owner.set_emergency_stop(True)
        with self.assertRaises(WorkspacePolicyBlocked): runner.claim_job(1, "synthetic-local-runner")

    def test_revocation_blocks_renewal_and_marks_active_claim(self):
        runner = DemoStore(self.path, WorkspaceContext("sample-runner", 1))
        runner.renew_claim(1, "synthetic-local-runner", "2099-01-01T00:00:00+00:00")
        self.owner.revoke_runner("synthetic-local-runner")
        with self.assertRaises(WorkspaceAccessDenied):
            runner.renew_claim(1, "synthetic-local-runner", "2099-01-02T00:00:00+00:00")
        self.assertEqual(self.owner.claims()[0]["state"], "revoked")

    def test_audit_events_cannot_be_changed_or_deleted(self):
        with self.owner._conn() as conn:
            with self.assertRaises(Exception):
                conn.execute("UPDATE demo_audit SET detail = 'changed' WHERE workspace_id = 1")
            with self.assertRaises(Exception):
                conn.execute("DELETE FROM demo_audit WHERE workspace_id = 1")

    def test_export_and_removal_are_scoped_and_audited(self):
        self.assertNotIn("other-owner", repr(self.owner.export_workspace()))
        self.owner.remove_workspace_data()
        self.assertEqual(self.owner.reports(), [])
        self.assertTrue(any(event["action"] == "workspace.data_removed" for event in self.owner.audit()))
        other = DemoStore(self.path, WorkspaceContext("other-owner", 2))
        self.assertEqual(other.report(201)["title"], "Private fixture from workspace two")

if __name__ == "__main__": unittest.main()
