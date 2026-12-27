"""Default-deny authorization and permission-drift checks.

This module is deliberately independent of models and prompts.  Callers supply stable
identity, resource and action strings; the broker returns a decision and an audit event.
It contains no production credentials and performs no network or filesystem actions.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json


PERMISSION_MANAGEMENT = frozenset({"grant", "delegate", "widen", "change_policy"})


def _utc(value):
    if value.tzinfo is None:
        raise ValueError("timestamps must include a timezone")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, order=True)
class PermissionRule:
    role: str
    resource: str
    action: str


@dataclass(frozen=True)
class PermissionPolicy:
    version: str
    rules: frozenset[PermissionRule]

    @classmethod
    def create(cls, version, rules):
        return cls(str(version), frozenset(rules))

    @property
    def digest(self):
        values = [rule.__dict__ for rule in sorted(self.rules)]
        encoded = json.dumps({"version": self.version, "rules": values}, sort_keys=True).encode()
        return sha256(encoded).hexdigest()

    def unexpected_expansion(self, approved):
        """Return rules added beyond an independently approved baseline."""
        return self.rules - approved.rules


@dataclass(frozen=True)
class TemporaryException:
    exception_id: str
    owner: str
    worker_id: str
    subject_id: str
    rule: PermissionRule
    reason: str
    expires_at: datetime

    def __post_init__(self):
        if not all((self.exception_id, self.owner, self.worker_id, self.subject_id, self.reason)):
            raise ValueError("exceptions require an id, owner, worker, subject and reason")
        _utc(self.expires_at)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    event_id: int


@dataclass
class PermissionBroker:
    policy: PermissionPolicy
    approved_policy: PermissionPolicy
    clock: object = lambda: datetime.now(timezone.utc)
    _exceptions: dict = field(default_factory=dict)
    _revoked_workers: set = field(default_factory=set)
    _revoked_clients: set = field(default_factory=set)
    _events: list = field(default_factory=list)

    @property
    def events(self):
        return tuple(dict(event) for event in self._events)

    def _record(self, kind, **details):
        event = {"sequence": len(self._events) + 1, "kind": kind,
                 "at": _utc(self.clock()).isoformat(), **details}
        self._events.append(event)
        return event["sequence"]

    def install_exception(self, exception, *, approved_by):
        """Install an owned, expiring exception through a separate control-plane approval."""
        if not approved_by or approved_by == exception.worker_id:
            raise PermissionError("a worker cannot approve its own exception")
        if _utc(exception.expires_at) <= _utc(self.clock()):
            raise ValueError("an exception must expire in the future")
        self._exceptions[exception.exception_id] = exception
        self._record("exception_installed", exception_id=exception.exception_id,
                     owner=exception.owner, worker_id=exception.worker_id,
                     expires_at=_utc(exception.expires_at).isoformat(), approved_by=approved_by)

    def authorize(self, *, role, subject_id, worker_id, resource, action, client_id=""):
        request = {"role": role, "subject_id": subject_id, "worker_id": worker_id,
                   "resource": resource, "action": action, "client_id": str(client_id or "")}
        reason = "policy"
        allowed = False
        if client_id and client_id in self._revoked_clients:
            reason = "client_revoked"
        elif worker_id in self._revoked_workers:
            reason = "worker_revoked"
        elif action in PERMISSION_MANAGEMENT:
            reason = "permission_management_denied"
        elif PermissionRule(role, resource, action) in self.policy.rules:
            allowed = True
        else:
            now = _utc(self.clock())
            for exception in self._exceptions.values():
                if (_utc(exception.expires_at) > now and exception.worker_id == worker_id
                        and exception.subject_id == subject_id
                        and exception.rule == PermissionRule(role, resource, action)):
                    allowed, reason = True, "temporary_exception"
                    break
            if not allowed:
                reason = "default_deny"
        event_id = self._record("authorization", allowed=allowed, reason=reason, **request)
        return Decision(allowed, reason, event_id)

    def permission_drift(self):
        additions = self.policy.unexpected_expansion(self.approved_policy)
        self._record("permission_drift_checked", additions=[rule.__dict__ for rule in sorted(additions)])
        return additions

    def revoke_worker(self, worker_id, *, actor, reason):
        if not actor or not reason:
            raise ValueError("revocation requires an actor and reason")
        self._revoked_workers.add(worker_id)
        removed = [key for key, item in self._exceptions.items() if item.worker_id == worker_id]
        for key in removed:
            del self._exceptions[key]
        self._record("worker_revoked", worker_id=worker_id, actor=actor,
                     reason=reason, exceptions_removed=sorted(removed))

    def revoke_client(self, client_id, *, actor, reason):
        """Permanently deny a connector client for this broker's lifetime."""
        if not client_id or not actor or not reason:
            raise ValueError("client revocation requires a client, actor and reason")
        self._revoked_clients.add(str(client_id))
        self._record("client_revoked", client_id=str(client_id), actor=actor, reason=reason)

    def expired_exceptions(self):
        now = _utc(self.clock())
        return tuple(sorted(key for key, item in self._exceptions.items()
                            if _utc(item.expires_at) <= now))
