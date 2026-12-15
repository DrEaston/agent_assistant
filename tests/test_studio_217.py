"""Studio #217: one record-driven scheduler policy."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.chat import builds as chat_builds
from core.chat.store import ChatStore
from core.chat.scheduler import AllowanceState, ProviderState, decide, pick
from core.usage_monitor import UsageMonitor
from database import Database, reset_current_user_id, set_current_user_id


class Studio217SchedulerTests(unittest.TestCase):
    def allowance(self, key="pool", **kw):
        values = dict(reset_at=200, remaining=50, reserve=10, fresh=True,
                      stale_budget=1, stale_builds=0, typical_cost=2)
        values.update(kw)
        return AllowanceState(key, **values)

    def provider(self, key="runner", allowance="pool", **kw):
        values = dict(capabilities=frozenset({"dieter_repo"}), allowance_keys=(allowance,),
                      on=True, active=True, free_slots=1, preference=1)
        values.update(kw)
        return ProviderState(key, **values)

    def test_studio_217_admission_uses_switch_date_slot_and_every_capability(self):
        providers = [self.provider("off", on=False), self.provider("ended", active=False),
                     self.provider("busy", free_slots=0), self.provider("missing"),
                     self.provider("ready", capabilities=frozenset({"dieter_repo", "pc_repo"}))]
        results = {r["provider"]: r for r in decide({"dieter_repo", "pc_repo"}, providers,
                                                     [self.allowance()])}
        self.assertTrue(results["ready"]["can_run"])
        for key in ("off", "ended", "busy", "missing"):
            self.assertFalse(results[key]["can_run"])

    def test_studio_217_reserve_and_stale_budget_block_until_fresh_reading(self):
        provider = self.provider()
        self.assertIsNone(pick([], [provider], [self.allowance(remaining=10)]))
        self.assertIsNone(pick([], [provider], [self.allowance(fresh=False, stale_builds=1)]))
        self.assertEqual("runner", pick([], [provider], [self.allowance(fresh=True, stale_builds=1)])["provider"])

    def test_studio_217_every_allowance_window_must_have_room(self):
        provider = self.provider(allowance="weekly")
        provider = ProviderState(**{**provider.__dict__, "allowance_keys": ("weekly", "rolling")})
        allowances = [self.allowance("weekly", remaining=80), self.allowance("rolling", remaining=10)]
        result = decide([], [provider], allowances)[0]
        self.assertFalse(result["can_run"])
        self.assertEqual(["rolling is at its reserve"], result["reasons"])

    def test_studio_217_rank_is_expiry_then_preference_then_cost(self):
        allowances = [self.allowance("soon", reset_at=100, typical_cost=9),
                      self.allowance("later", reset_at=200, typical_cost=1),
                      self.allowance("tie-cheap", reset_at=100, typical_cost=1)]
        providers = [self.provider("later", "later", preference=0),
                     self.provider("preferred", "soon", preference=0),
                     self.provider("cheap", "tie-cheap", preference=1)]
        self.assertEqual(["preferred", "cheap", "later"],
                         [r["provider"] for r in decide([], providers, allowances)])

    def test_studio_217_replays_need_no_policy_code_change(self):
        allowances = [self.allowance("duet", reset_at=100), self.allowance("codex", reset_at=200)]
        providers = [self.provider("duet", "duet"), self.provider("codex", "codex")]
        self.assertEqual("duet", pick([], providers, allowances)["provider"])
        providers[0] = self.provider("duet", "duet", active=False)  # Duet ends.
        self.assertEqual("codex", pick([], providers, allowances)["provider"])
        allowances[1] = self.allowance("codex", reset_at=200, remaining=10)  # Codex tier drops.
        providers.append(self.provider("new", "new"))
        allowances.append(self.allowance("new", reset_at=300))
        self.assertEqual("new", pick([], providers, allowances)["provider"])

    def test_studio_217_explanations_name_every_blocker(self):
        result = decide({"pc_repo"}, [self.provider(on=False, free_slots=0)],
                        [self.allowance(fresh=False, stale_builds=1)])[0]
        self.assertEqual(["turned off", "no free slot", "missing pc_repo", "pool stale budget used"],
                         result["reasons"])


class Studio217DollarReserveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "d.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.builds = chat_builds.Builds(self.db, ChatStore(self.db), dispatch=lambda _build: None)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def duet_reading(self, spent, observed_at):
        UsageMonitor(self.db, clock=lambda: observed_at).record_snapshot(1, {
            "provider": "anthropic", "source_kind": "connector_agent", "product": "claude_duet",
            "usage_kind": "credit_spend", "product_pool": "Claude Duet credit", "period_kind": "credits",
            "spend_amount": spent, "currency": "USD", "availability": "current", "observed_at": observed_at,
            "reset_at": observed_at + 86400})

    def test_studio_217_duet_dollar_balance_obeys_its_reserve(self):
        now = time.time()
        self.duet_reading(480, now - 2)  # $20 remains from the $500 window, below the $25 reserve.
        blocked = {row["provider"]: row for row in self.builds.provider_options({"user_id": 1}, 1, now)}
        self.assertFalse(blocked["claude_duet"]["can_run"])
        self.assertIn("claude_duet_credit is at its reserve", blocked["claude_duet"]["reasons"])

        self.duet_reading(470, now - 1)  # A fresh $30 balance restores eligibility.
        restored = {row["provider"]: row for row in self.builds.provider_options({"user_id": 1}, 1, now)}
        self.assertTrue(restored["claude_duet"]["can_run"])
