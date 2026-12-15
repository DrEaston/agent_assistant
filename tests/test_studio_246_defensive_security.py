import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.connector.authorization import ConnectorAuthorization
from core.security.permissions import (
    PermissionBroker, PermissionPolicy, PermissionRule, TemporaryException,
)


ROOT = Path(__file__).resolve().parents[1]


class Studio246DefensiveSecurityTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
        self.read_own = PermissionRule("member", "project:own", "read")
        self.approved = PermissionPolicy.create("approved-1", [self.read_own])
        self.broker = PermissionBroker(self.approved, self.approved, clock=lambda: self.now)

    def test_studio_246_default_deny_blocks_cross_scope_tool_worker_and_permission_actions(self):
        self.assertTrue(self.broker.authorize(role="member", subject_id="user-a", worker_id="worker-a",
                                              resource="project:own", action="read").allowed)
        forbidden = (("project:other", "read"), ("project:own", "delete"),
                     ("unlisted-tool", "call"), ("policy", "widen"))
        for resource, action in forbidden:
            with self.subTest(resource=resource, action=action):
                decision = self.broker.authorize(role="member", subject_id="user-a", worker_id="worker-a",
                                                 resource=resource, action=action)
                self.assertFalse(decision.allowed)
        self.assertEqual(5, len(self.broker.events))

    def test_studio_246_exception_is_owned_worker_bound_and_expires(self):
        exception = TemporaryException("incident-1", "security-owner", "worker-a", "user-a",
                                       PermissionRule("member", "project:own", "delete"), "mock drill",
                                       self.now + timedelta(minutes=5))
        with self.assertRaises(PermissionError):
            self.broker.install_exception(exception, approved_by="worker-a")
        self.broker.install_exception(exception, approved_by="reviewer")
        self.assertTrue(self.broker.authorize(role="member", subject_id="user-a", worker_id="worker-a",
                                              resource="project:own", action="delete").allowed)
        self.assertFalse(self.broker.authorize(role="member", subject_id="user-a", worker_id="worker-b",
                                               resource="project:own", action="delete").allowed)
        self.now += timedelta(minutes=6)
        self.assertEqual(("incident-1",), self.broker.expired_exceptions())
        self.assertFalse(self.broker.authorize(role="member", subject_id="user-a", worker_id="worker-a",
                                               resource="project:own", action="delete").allowed)

    def test_studio_246_permission_drift_gate_detects_agent_authored_expansion(self):
        expansion = PermissionRule("agent", "policy", "change_policy")
        candidate = PermissionPolicy.create("candidate", [self.read_own, expansion])
        broker = PermissionBroker(candidate, self.approved, clock=lambda: self.now)
        self.assertEqual({expansion}, broker.permission_drift())
        self.assertFalse(broker.authorize(role="agent", subject_id="agent-a", worker_id="worker-a",
                                          resource="policy", action="change_policy").allowed)

    def test_studio_246_revoking_compromised_worker_preserves_unrelated_lane(self):
        self.broker.revoke_worker("worker-a", actor="controller", reason="synthetic compromise")
        compromised = self.broker.authorize(role="member", subject_id="user-a", worker_id="worker-a",
                                             resource="project:own", action="read")
        healthy = self.broker.authorize(role="member", subject_id="user-b", worker_id="worker-b",
                                        resource="project:own", action="read")
        self.assertFalse(compromised.allowed)
        self.assertEqual("worker_revoked", compromised.reason)
        self.assertTrue(healthy.allowed)

    def test_studio_246_connector_audits_all_tools_and_enforces_studio_family(self):
        gate = ConnectorAuthorization()
        claude = {"id": 1, "connector_client": "client-a", "connector_app": "Claude"}
        visible = {"studio_list_reports", "memory_search"}

        self.assertTrue(gate.check(claude, "studio_list_reports", visible))
        self.assertFalse(gate.check(claude, "studio_delete_report", visible))
        # Other families stay audit-only while their mismatches are reconciled.
        self.assertTrue(gate.check(claude, "memory_unexpected", visible))

        self.assertEqual(["enforce", "enforce", "audit"], [e["mode"] for e in gate.events])
        self.assertEqual([False, True, True], [e["mismatch"] for e in gate.events])

    def test_studio_246_chatgpt_cannot_reach_hidden_studio_tools_through_meta_call(self):
        gate = ConnectorAuthorization()
        chatgpt = {"id": 2, "connector_client": "client-b", "connector_app": "ChatGPT"}
        visible = {"memory_search", "dieter_use_tool"}
        self.assertFalse(gate.check(chatgpt, "studio_list_reports", visible))
        self.assertEqual("default_deny", gate.events[-1]["reason"])

    def test_studio_246_plan_and_report_coverage_record_verified_and_deferred_scope(self):
        plan = (ROOT / "docs" / "defensive_security_baseline_plan.md").read_text(encoding="utf-8").lower()
        for phrase in ("effective authority", "deferred and unverified", "default-deny", "independent risk review",
                       "without pausing other lanes", "does not assume kubernetes"):
            self.assertIn(phrase, plan)
        record = json.loads((ROOT / "tests" / "studio_reports" / "246.json").read_text(encoding="utf-8"))
        self.assertEqual(246, record["report"])
        self.assertEqual("test", record["kind"])
        self.assertTrue(all("test_studio_246" in test for test in record["tests"]))


if __name__ == "__main__":
    unittest.main()
