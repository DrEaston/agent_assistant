"""Studio #311 phase 4 fake-provider and workspace budget tests."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from apps.studio_demo.app import create_app
from apps.studio_demo.policy import WorkspaceContext, WorkspacePolicyBlocked
from apps.studio_demo.provider import FakeProvider
from apps.studio_demo.store import DemoStore, seed


class ProviderAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Path(self.tmp.name) / "studio.db"
        seed(self.db)
        self.store = DemoStore(self.db, WorkspaceContext("sample-owner", 1))
        with self.store._conn() as conn:
            conn.execute("UPDATE demo_workspaces SET max_cost_cents = 20 WHERE id = 1")

    def tearDown(self):
        self.tmp.cleanup()

    def test_fake_provider_is_deterministic_and_usage_is_scoped(self):
        provider = FakeProvider()
        first = provider.complete("make a harmless docs change")
        self.assertEqual(first, provider.complete("make  a harmless docs change"))
        self.store.record_provider_usage(provider.name, first.input_units, first.output_units, first.cost_cents)
        self.assertEqual(self.store.metrics()["provider_cost_cents"], first.cost_cents)
        other = DemoStore(self.db, WorkspaceContext("other-owner", 2))
        self.assertEqual(other.provider_usage(), [])

    def test_budget_emergency_stop_and_real_providers_fail_closed(self):
        with self.assertRaises(WorkspacePolicyBlocked):
            self.store.record_provider_usage("real-provider", 1, 1, 1)
        self.store.record_provider_usage("deterministic-fake", 2, 3, 5)
        with self.assertRaises(WorkspacePolicyBlocked):
            self.store.record_provider_usage("deterministic-fake", 10, 10, 16)
        self.store.set_emergency_stop(True)
        with self.assertRaises(WorkspacePolicyBlocked):
            self.store.record_provider_usage("deterministic-fake", 1, 1, 1)

    def test_composed_app_provider_cannot_bypass_emergency_stop(self):
        fake = Mock(wraps=FakeProvider())
        app = create_app(self.db, provider=fake)
        self.store.set_emergency_stop(True)
        with self.assertRaises(WorkspacePolicyBlocked):
            app.state.provider.complete("this must not reach the provider")
        fake.complete.assert_not_called()

    def test_merge_deploy_spend_and_unknown_actions_need_explicit_policy(self):
        for action in ("merge", "deploy", "spend", "draft_pr"):
            with self.subTest(action=action), self.assertRaises(WorkspacePolicyBlocked):
                self.store.require_approval(action)


if __name__ == "__main__":
    unittest.main()
