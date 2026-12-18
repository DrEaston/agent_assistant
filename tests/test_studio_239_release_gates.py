"""Studio #239: frozen release gates cannot widen existing authority."""
import unittest

from evals.shared.release_gates import (ReleaseGateError, apply_observed_failure,
    authorize_action, evaluate_release, freeze_manifest)


def profile(actions=None, version="policy-v1"):
    return {"schema": "autonomy-profile-v1", "profile_id": "synthetic-profile",
            "policy_version": version, "level": "bounded_execute",
            "actions": actions if actions is not None else ["draft", "reversible_execute"],
            "max_risk": "normal", "reversible_only": True}


def manifest(p=None, **criteria):
    return freeze_manifest({"model": "model-v1", "prompt": "prompt-v1", "harness": "harness-v1"},
        {"independent_review_required": False, "human_approval_required": False, **criteria},
        p or profile(), owner="evaluation-owner",
        rollback={"kill_switch": "synthetic-switch", "procedure": "restore-v1", "drill_passed": True})


def evidence(policy="policy-v1"):
    candidate = {"model": "model-v1", "prompt": "prompt-v1", "harness": "harness-v1"}
    return [{"suite": suite, "status": "passed", "candidate": candidate, "policy_version": policy}
            for suite in ("capability", "regression", "safety", "shadow")]


class Studio239ReleaseGateTests(unittest.TestCase):
    def test_studio_239_clean_frozen_evidence_promotes_and_policy_is_on_actions(self):
        p = profile()
        release = evaluate_release(manifest(p), evidence(), p)
        self.assertEqual(release["decision"], "promote")
        action = authorize_action(release, p, action="reversible_execute", risk="normal",
                                  policy_version="policy-v1")
        self.assertTrue(action["allowed"])
        self.assertEqual(action["policy_version"], "policy-v1")

    def test_studio_239_stale_incomplete_or_changed_evidence_cannot_promote(self):
        p = profile()
        self.assertIn("stale_policy_evidence",
                      evaluate_release(manifest(p), evidence("policy-old"), p)["gate_reasons"])
        self.assertIn("required_suites_not_clean",
                      evaluate_release(manifest(p), evidence()[:-1], p)["gate_reasons"])
        changed = manifest(p)
        changed["rollback"]["drill_passed"] = False
        with self.assertRaises(ReleaseGateError):
            evaluate_release(changed, evidence(), p)

    def test_studio_239_reserved_approvals_risk_widening_and_failures_fail_safe(self):
        with self.assertRaises(ReleaseGateError):
            manifest(profile(actions=["deploy"]))
        p = profile()
        release = evaluate_release(manifest(p), evidence(), p)
        self.assertFalse(authorize_action(release, p, action="deploy", risk="normal",
                                         policy_version="policy-v1")["allowed"])
        self.assertFalse(authorize_action(release, p, action="reversible_execute", risk="high",
                                         policy_version="policy-v1")["allowed"])
        self.assertEqual(apply_observed_failure(release, severity="normal")["decision"], "demote")
        self.assertEqual(apply_observed_failure(release, severity="critical")["decision"], "disable")

    def test_studio_239_existing_reviews_and_human_approval_stay_authoritative(self):
        p = profile()
        held = evaluate_release(manifest(p, independent_review_required=True,
                                         human_approval_required=True), evidence(), p)
        self.assertCountEqual(held["gate_reasons"],
                              ["independent_review_missing", "human_approval_missing"])
