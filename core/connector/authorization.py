"""Connector permission boundary derived from the tools a signed-in client may see."""

from collections import deque
from dataclasses import dataclass, field

from core.security.permissions import PermissionBroker, PermissionPolicy, PermissionRule


ENFORCED_FAMILIES = frozenset({"studio"})


def tool_family(name):
    return str(name or "").split("_", 1)[0]


@dataclass
class ConnectorAuthorization:
    """Audit every call and enforce the independently selected first family."""

    enforced_families: frozenset = ENFORCED_FAMILIES
    _events: deque = field(default_factory=lambda: deque(maxlen=1000))

    @property
    def events(self):
        return tuple(dict(event) for event in self._events)

    def check(self, user, tool_name, visible_names):
        role = str((user or {}).get("connector_app") or "unknown").lower()
        subject_id = str((user or {}).get("id") or "missing")
        worker_id = str((user or {}).get("connector_client") or "missing")
        rules = [PermissionRule(role, f"tool:{name}", "call") for name in visible_names]
        policy = PermissionPolicy.create("connector-visible-tools-v1", rules)
        decision = PermissionBroker(policy, policy).authorize(
            role=role, subject_id=subject_id, worker_id=worker_id,
            resource=f"tool:{tool_name}", action="call")
        family = tool_family(tool_name)
        enforced = family in self.enforced_families
        self._events.append({
            "tool": str(tool_name), "family": family, "role": role,
            "allowed": decision.allowed, "reason": decision.reason,
            "mode": "enforce" if enforced else "audit",
            "mismatch": not decision.allowed,
        })
        return decision.allowed or not enforced
