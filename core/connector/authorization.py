"""Connector permission boundary derived from the tools a signed-in client may see."""

from collections import deque
from dataclasses import dataclass, field
import json
from pathlib import Path

from core.security.permissions import PermissionBroker, PermissionPolicy, PermissionRule


ENFORCED_FAMILIES = frozenset({"studio"})


def tool_family(name):
    return str(name or "").split("_", 1)[0]


@dataclass
class ConnectorAuthorization:
    """Audit every call and enforce the independently selected first family."""

    enforced_families: frozenset = ENFORCED_FAMILIES
    _events: deque = field(default_factory=lambda: deque(maxlen=1000))
    audit_path: object = None
    _broker: object = field(default=None, init=False, repr=False)

    @property
    def events(self):
        return tuple(dict(event) for event in self._events)

    def _record(self, event):
        event = dict(event)
        self._events.append(event)
        if self.audit_path:
            path = Path(self.audit_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n")

    def revoke_client(self, client_id, actor, reason):
        if self._broker is None:
            empty = PermissionPolicy.create("connector-visible-tools-v1", [])
            self._broker = PermissionBroker(empty, empty)
        self._broker.revoke_client(str(client_id), actor=actor, reason=reason)
        self._record({"kind": "client_revoked", "client_id": str(client_id),
                      "actor": str(actor), "reason": str(reason)})

    def check(self, user, tool_name, visible_names):
        role = str((user or {}).get("connector_app") or "unknown").lower()
        subject_id = str((user or {}).get("id") or "missing")
        worker_id = str((user or {}).get("connector_client") or "missing")
        rules = [PermissionRule(role, f"tool:{name}", "call") for name in visible_names]
        policy = PermissionPolicy.create("connector-visible-tools-v1", rules)
        if self._broker is None:
            self._broker = PermissionBroker(policy, policy)
        else:
            self._broker.policy = policy
            self._broker.approved_policy = policy
        decision = self._broker.authorize(
            role=role, subject_id=subject_id, worker_id=worker_id,
            client_id=worker_id, resource=f"tool:{tool_name}", action="call")
        family = tool_family(tool_name)
        enforced = family in self.enforced_families
        self._record({
            "tool": str(tool_name), "family": family, "role": role,
            "allowed": decision.allowed, "reason": decision.reason,
            "mode": "enforce" if enforced else "audit",
            "mismatch": not decision.allowed,
        })
        return decision.allowed if decision.reason == "client_revoked" else decision.allowed or not enforced
