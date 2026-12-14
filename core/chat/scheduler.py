"""Record-driven provider admission and ranking (Studio #217).

The policy is deliberately pure.  Start-now, chaining, Always on and answer
paths can all pass the same snapshots and receive the same explanation.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class AllowanceState:
    key: str
    reset_at: float
    remaining: float | None
    reserve: float = 0
    fresh: bool = True
    stale_budget: int = 0
    stale_builds: int = 0
    typical_cost: float = 0


@dataclass(frozen=True)
class ProviderState:
    key: str
    capabilities: frozenset[str] = field(default_factory=frozenset)
    allowance_keys: tuple[str, ...] = ()
    on: bool = True
    active: bool = True
    free_slots: int = 0
    preference: int = 99


def decide(required, providers, allowances):
    """Return every provider's admission result, ordered by the shared rule.

    Admitted providers rank by the allowance expiring/resetting soonest, then
    Curtis's preference, then the sum of their typical costs. Rejections retain
    all reasons so Now can explain a waiting item without reimplementing policy.
    """
    required = frozenset(required or ())
    allowance_by_key = {item.key: item for item in allowances}
    results = []
    for provider in providers:
        reasons = []
        if not provider.on:
            reasons.append("turned off")
        if not provider.active:
            reasons.append("not active today")
        if provider.free_slots < 1:
            reasons.append("no free slot")
        missing = sorted(required - provider.capabilities)
        if missing:
            reasons.append("missing " + ", ".join(missing))
        drawn = [allowance_by_key.get(key) for key in provider.allowance_keys]
        if any(item is None for item in drawn):
            reasons.append("allowance record missing")
        for allowance in (item for item in drawn if item is not None):
            if allowance.fresh:
                if allowance.remaining is None:
                    reasons.append(f"{allowance.key} reading missing")
                elif allowance.remaining <= allowance.reserve:
                    reasons.append(f"{allowance.key} is at its reserve")
            elif allowance.stale_builds >= allowance.stale_budget:
                reasons.append(f"{allowance.key} stale budget used")
        reset = min((item.reset_at for item in drawn if item is not None), default=float("inf"))
        cost = sum(item.typical_cost for item in drawn if item is not None)
        results.append({"provider": provider.key, "can_run": not reasons, "reasons": reasons,
                        "rank": (reset, provider.preference, cost, provider.key)})
    return sorted(results, key=lambda item: (not item["can_run"], item["rank"]))


def pick(required, providers, allowances):
    """The best admitted provider, or None."""
    return next((item for item in decide(required, providers, allowances) if item["can_run"]), None)
