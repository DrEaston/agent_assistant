"""Offline primitives for credential-abuse tabletop exercises.

This module deliberately has no network, environment, database, or provider imports.  It accepts
sanitized observations and invented identities so a drill cannot touch a real credential.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal


TELEMETRY_UNAVAILABLE = "telemetry_unavailable"
OBSERVATION_PENDING = "observation_pending"
RECONCILED = "reconciled"
SUSPECTED_DIRECT_USE = "suspected_direct_use"


@dataclass(frozen=True)
class UsageObservation:
    provider: str
    window_end: datetime
    upstream_total: Decimal | None
    ledger_total: Decimal | None
    publication_grace: timedelta
    retries_or_adjustments: Decimal = Decimal("0")
    authorized_other_clients: Decimal = Decimal("0")
    authorized_other_clients_source: str | None = None
    attribution_available: bool = True
    upstream_as_of: datetime | None = None


@dataclass(frozen=True)
class Reconciliation:
    status: str
    unexplained_total: Decimal | None
    reason: str


def reconcile(observation: UsageObservation, *, evaluated_at: datetime) -> Reconciliation:
    """Classify one sanitized usage window without interpreting missing data as zero."""
    _require_aware(observation.window_end, "window_end")
    _require_aware(evaluated_at, "evaluated_at")
    if observation.upstream_as_of is not None:
        _require_aware(observation.upstream_as_of, "upstream_as_of")

    if observation.upstream_total is None or observation.ledger_total is None:
        return Reconciliation(TELEMETRY_UNAVAILABLE, None, "a required total is missing")
    if not observation.attribution_available:
        return Reconciliation(TELEMETRY_UNAVAILABLE, None, "provider cannot attribute this window")
    if observation.authorized_other_clients and not observation.authorized_other_clients_source:
        return Reconciliation(TELEMETRY_UNAVAILABLE, None, "authorized other-client usage has no named evidence source")

    ready_at = observation.window_end + observation.publication_grace
    if evaluated_at < ready_at:
        return Reconciliation(OBSERVATION_PENDING, None, "provider publication window is still open")
    if observation.upstream_as_of is not None and observation.upstream_as_of < observation.window_end:
        return Reconciliation(TELEMETRY_UNAVAILABLE, None, "upstream report is stale")

    unexplained = (
        observation.upstream_total
        - observation.ledger_total
        - observation.retries_or_adjustments
        - observation.authorized_other_clients
    )
    if unexplained > 0:
        return Reconciliation(SUSPECTED_DIRECT_USE, unexplained, "upstream use remains unexplained")
    if unexplained < 0:
        return Reconciliation(TELEMETRY_UNAVAILABLE, None, "upstream total is below the ledger and documented adjustments")
    return Reconciliation(RECONCILED, Decimal("0"), "known use exactly explains upstream total")


@dataclass(frozen=True)
class SpendControlResult:
    accepted: bool
    alert: bool
    reason: str


def apply_spend_control(*, control: str, spent: Decimal, request_cost: Decimal,
                        threshold: Decimal) -> SpendControlResult:
    """Model hard ceiling and soft alert semantics; never makes a provider request."""
    projected = spent + request_cost
    if control == "hard_ceiling" and projected > threshold:
        return SpendControlResult(False, True, "hard ceiling rejected the request")
    if control == "soft_alert" and projected > threshold:
        return SpendControlResult(True, True, "soft alert fired but spend continued")
    if control not in {"hard_ceiling", "soft_alert", "unsupported"}:
        raise ValueError("unknown control type")
    return SpendControlResult(True, False, "request accepted")


def deduplicate_alerts(events):
    """Return the first event for each stable (source, kind, window) tuple."""
    unique, seen = [], set()
    for event in events:
        key = (event["source"], event["kind"], event["window"])
        if key not in seen:
            seen.add(key)
            unique.append(event)
    return unique


class MockCredentialRegistry:
    """Invented identities used to prove that revocation is scoped."""

    def __init__(self, identities):
        self._enabled = {identity: True for identity in identities}

    def revoke(self, identity):
        if identity not in self._enabled:
            raise KeyError(identity)
        self._enabled[identity] = False

    def can_authenticate(self, identity):
        return self._enabled.get(identity, False)


def _require_aware(value, name):
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")

