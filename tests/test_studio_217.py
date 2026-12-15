"""Studio #217: one record-driven scheduler policy."""

import unittest

from core.chat.scheduler import AllowanceState, ProviderState, decide, pick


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
