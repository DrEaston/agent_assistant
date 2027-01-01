"""Opt-in check of one local research admission over the paired companion channel.

The existing authenticated transport is the trust boundary. Fingerprints compare
independently supplied scopes. They are neither credentials nor proof of approval.
"""

import hashlib
import json
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace

from .research_jobs import Clearance, Directive, FRESH_SECONDS, OUTCOMES, STAGES, positive, reservation_ref


def _scope(spec, stage, reference, outcome=None):
    if (type(spec) is not Directive or type(stage) is not str or stage not in {s[0] for s in STAGES}
            or type(reference) is not str or (reference and not re.fullmatch("[0-9a-f]{64}", reference))):
        raise ValueError("Invalid research scope")
    spec.validate()
    fields = [asdict(spec), stage, reference]
    if outcome is not None:
        fields.append(outcome)
    data = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("ascii")).hexdigest()


@dataclass(frozen=True, repr=False)
class Decision:
    """Server lookup only. Use the current stage and reservation from Studio."""
    directive: Directive
    stage: str
    reservation_ref: str
    approved: bool
    revoked: bool
    dependencies_met: bool
    # Only the trusted source can delegate reservation binding to the paired device.
    allow_registration: bool = False
    # Separate permission to acknowledge a stopped attempt after withdrawal.
    allow_revoked_exit: bool = False


def eligible(decision):
    return (type(decision) is Decision and decision.approved is True
            and decision.revoked is False and decision.dependencies_met is True)


def revoked_exit(decision, outcome):
    return (type(decision) is Decision and decision.revoked is True
            and decision.allow_revoked_exit is True and outcome in ("cancelled", "failed"))


class ReservationStore:
    """An opt-in server authority. A plain lookup cannot grant launches or record exits."""

    def admit(self, owner, device, build, verify, *, register=None):
        raise NotImplementedError

    def reconcile(self, owner, device, build, verify, stage, outcome):
        return False


class Reservations(ReservationStore):
    """Wrap a current Studio decision source. Never infer approval from a stored row."""

    def __init__(self, path, lookup):
        self.path = path
        self.lookup = lookup
        with self._write() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS research_reservation (
                owner INTEGER NOT NULL, build INTEGER NOT NULL, stage TEXT NOT NULL,
                scope TEXT NOT NULL, committed INTEGER NOT NULL DEFAULT 0,
                revoked INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(owner, build, stage))""")
            if "registered_ref" not in {row[1] for row in db.execute("PRAGMA table_info(research_reservation)")}:
                db.execute("ALTER TABLE research_reservation ADD COLUMN registered_ref TEXT NOT NULL DEFAULT ''")

    @contextmanager
    def _write(self):
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def bind(self, decision):
        """Trusted fixture supplies the exact local claim independently of the request."""
        if not eligible(decision) or not decision.reservation_ref:
            return False
        spec = decision.directive
        scope = _scope(spec, decision.stage, decision.reservation_ref)
        with self._write() as db:
            return self._bind(db, (spec.owner, spec.build, decision.stage), scope, "")

    def _bind(self, db, key, scope, reference):
        db.execute("""INSERT INTO research_reservation(owner, build, stage, scope, registered_ref)
                      VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""", (*key, scope, reference))
        return self._row(db, key) == (scope, 0, 0, reference)

    @staticmethod
    def _row(db, key):
        return db.execute("""SELECT scope, committed, revoked, registered_ref FROM research_reservation
                             WHERE owner=? AND build=? AND stage=?""", key).fetchone()

    def revoke(self, spec, stage):
        """Fence even a late bind. Return whether a launch may already be in flight."""
        _scope(spec, stage, "")
        key = spec.owner, spec.build, stage
        with self._write() as db:
            db.execute("""INSERT INTO research_reservation(owner, build, stage, scope, revoked)
                          VALUES (?, ?, ?, '', 1) ON CONFLICT(owner, build, stage)
                          DO UPDATE SET revoked=1""", key)
            return bool(self._row(db, key)[1])

    def admit(self, owner, device, build, verify, *, register=None):
        """Commit before returning permission. Lost replies leave the stage fenced."""
        with self._write() as db:
            decision = self.lookup(owner, device, build)
            if not eligible(decision):
                return False
            key = owner, build, decision.stage
            row = self._row(db, key)
            registered = row[3] if row else ""
            if register is not None or registered:
                # A registered reference is never an approval. Verify the current
                # directive against the original scope again before commitment.
                if decision.allow_registration is not True or decision.reservation_ref != "":
                    return False
                decision = replace(decision, reservation_ref=register or registered)
            scope = verify(decision)
            if not scope:
                return False
            if register is not None:
                return self._bind(db, key, scope, register)
            if not decision.reservation_ref:
                return row is None
            return db.execute("""UPDATE research_reservation SET committed=1
                                 WHERE owner=? AND build=? AND stage=? AND scope=?
                                 AND committed=0 AND revoked=0""", (*key, scope)).rowcount == 1


def answer(owner, device, pinned, lookup, request):
    """Called under Studio's reservation lock. Nothing in the request selects an identity."""
    if (not positive(owner) or type(device) is not str or not device
            or type(request) is not dict
            or set(request) not in ({"build", "nonce", "scope"}, {"build", "nonce", "scope", "register"},
                                    {"build", "nonce", "scope", "stage", "outcome"})
            or not positive(request["build"]) or request["build"] >= 2**63
            or type(request["nonce"]) is not str or not re.fullmatch("[0-9a-f]{48}", request["nonce"])
            or type(request["scope"]) is not str or not re.fullmatch("[0-9a-f]{64}", request["scope"])):
        return {}
    register = request.get("register")
    if "register" in request and (not isinstance(lookup, ReservationStore) or type(register) is not str
                                  or not re.fullmatch("[0-9a-f]{64}", register)):
        return {}
    if pinned() != device:
        return {}
    build = request["build"]

    def verify(decision):
        if not eligible(decision) and not revoked_exit(decision, request.get("outcome")):
            return None
        spec = decision.directive
        if (type(spec) is Directive and (spec.owner, spec.device, spec.build) == (owner, device, build)
                and _scope(spec, decision.stage, decision.reservation_ref, request.get("outcome")) == request["scope"]
                and pinned() == device):
            return request["scope"]

    if "outcome" in request:
        stage, outcome = request["stage"], request["outcome"]
        if (isinstance(lookup, ReservationStore) and type(stage) is str and stage in {s[0] for s in STAGES}
                and type(outcome) is str and outcome in OUTCOMES
                and (outcome != "checkpointed" or stage == "train")
                and lookup.reconcile(owner, device, build, verify, stage, outcome)):
            return {"research_recorded": request["nonce"]}
        return {}
    if isinstance(lookup, ReservationStore):
        if not lookup.admit(owner, device, build, verify, register=register):
            return {}
        if register is not None:
            return {"research_registered": request["nonce"]}
    else:
        # A snapshot alone can check eligibility but cannot commit a launch.
        decision = lookup(owner, device, build)
        if not verify(decision) or decision.reservation_ref:
            return {}
    return {"research_accepted": request["nonce"]}


class _JournalAcknowledgement:
    """An acknowledgement can never issue a local clearance."""

    def __init__(self, journal, spec, *, clock=time.monotonic):
        self._journal = journal
        self._spec = spec
        self._clock = clock
        self._pending = None
        self.acknowledged = False

    def request(self):
        self.acknowledged = False
        self._pending = None
        message = self._message()
        if not message:
            return {}
        nonce = secrets.token_hex(24)
        self._pending = nonce, self._clock(), message
        return dict(message, nonce=nonce)

    def receive(self, accepted):
        pending, self._pending = self._pending, None
        if pending:
            nonce, started, message = pending
            self.acknowledged = (type(accepted) is str and accepted == nonce and self._message() == message
                                 and started <= self._clock() < started + FRESH_SECONDS)


class ClaimRegistration(_JournalAcknowledgement):
    """Acknowledge a pending journal claim."""

    @property
    def registered(self):
        return self.acknowledged

    def _message(self):
        spec = self._spec
        try:
            pending = self._journal.pending_reservation(spec, spec.worker, spec.revision)
            if not pending or not pending[1]:
                return None
            stage, token, _ = pending
            reference = reservation_ref(token)
            return {"build": spec.build, "scope": _scope(spec, stage[0], reference), "register": reference}
        except (sqlite3.Error, OSError, ValueError):
            # An unavailable local journal must not interrupt chat or Lab work.
            return None


class StageReceipt(_JournalAcknowledgement):
    """Report only the exit tied to the journal's one committed reservation."""

    def __init__(self, journal, spec, stage, *, clock=time.monotonic):
        super().__init__(journal, spec, clock=clock)
        self._stage = stage

    def _message(self):
        try:
            saved = self._journal.receipt(self._spec, self._stage)
            if saved:
                reference, outcome = saved
                return dict(build=self._spec.build, stage=self._stage, outcome=outcome,
                            scope=_scope(self._spec, self._stage, reference, outcome))
        except (sqlite3.Error, OSError, ValueError):
            return None


class ClearanceCheck:
    """Single-threaded companion. Only receive replies directly from the trusted wait call."""

    def __init__(self, spec, stage, reservation="", *, clock=time.monotonic):
        self._scope = _scope(spec, stage, reservation_ref(reservation))
        self._spec = spec
        self._stage = stage
        self._reservation = reservation
        self._clock = clock
        self._pending = self._grant = self._active = None

    def request(self):
        self._grant = self._active = None
        nonce = secrets.token_hex(24)
        self._pending = nonce, self._clock()
        return {"build": self._spec.build, "nonce": nonce, "scope": self._scope}

    def receive(self, accepted):
        pending, self._pending = self._pending, None
        if pending is None:
            return
        nonce, started = pending
        if type(accepted) is str and accepted == nonce and started <= self._clock() < started + FRESH_SECONDS:
            self._grant = Clearance(self._spec, self._stage, self._reservation, started, started + FRESH_SECONDS)

    @contextmanager
    def admission(self):
        """Consume one response around the journal's two local clearance reads."""
        grant, self._grant = self._grant, None
        self._active = grant
        remaining = 2

        def lookup(build, stage, reservation):
            nonlocal remaining
            if (grant and self._active is grant and remaining and positive(build) and build == self._spec.build
                    and grant.valid(self._spec, stage, reservation, self._clock())):
                remaining -= 1
                return grant
            remaining = 0

        try:
            yield lookup
        finally:
            self._active = None
