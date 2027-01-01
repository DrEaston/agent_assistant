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
from dataclasses import asdict, dataclass

from .research_jobs import Clearance, Directive, FRESH_SECONDS, STAGES, positive


def reservation_ref(token):
    if token == "":
        return ""
    if type(token) is not str or not re.fullmatch("[0-9a-f]{48}", token):
        raise ValueError("Invalid local reservation")
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _scope(spec, stage, reference):
    if (type(spec) is not Directive or type(stage) is not str or stage not in {s[0] for s in STAGES}
            or type(reference) is not str or (reference and not re.fullmatch("[0-9a-f]{64}", reference))):
        raise ValueError("Invalid research scope")
    spec.validate()
    data = json.dumps([asdict(spec), stage, reference], sort_keys=True, separators=(",", ":"))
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


def eligible(decision):
    return (type(decision) is Decision and decision.approved is True
            and decision.revoked is False and decision.dependencies_met is True)


class Reservations:
    """Wrap a current Studio decision source. Never infer approval from a stored row."""

    def __init__(self, path, lookup):
        self.path = path
        self.lookup = lookup
        with self._write() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS research_reservation (
                owner INTEGER NOT NULL, build INTEGER NOT NULL, stage TEXT NOT NULL,
                scope TEXT NOT NULL, committed INTEGER NOT NULL DEFAULT 0,
                revoked INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(owner, build, stage))""")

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
            key = spec.owner, spec.build, decision.stage
            db.execute("""INSERT INTO research_reservation(owner, build, stage, scope)
                          VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING""", (*key, scope))
            return self._row(db, key) == (scope, 0, 0)

    @staticmethod
    def _row(db, key):
        return db.execute("""SELECT scope, committed, revoked FROM research_reservation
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

    def admit(self, owner, device, build, verify):
        """Commit before returning permission. Lost replies leave the stage fenced."""
        with self._write() as db:
            decision = self.lookup(owner, device, build)
            scope = verify(decision)
            if not scope:
                return False
            key = owner, build, decision.stage
            if not decision.reservation_ref:
                return self._row(db, key) is None
            return db.execute("""UPDATE research_reservation SET committed=1
                                 WHERE owner=? AND build=? AND stage=? AND scope=?
                                 AND committed=0 AND revoked=0""", (*key, scope)).rowcount == 1


def answer(owner, device, pinned, lookup, request):
    """Called under Studio's reservation lock. Nothing in the request selects an identity."""
    if (not positive(owner) or type(device) is not str or not device
            or type(request) is not dict or set(request) != {"build", "nonce", "scope"}
            or not positive(request["build"]) or request["build"] >= 2**63
            or type(request["nonce"]) is not str or not re.fullmatch("[0-9a-f]{48}", request["nonce"])
            or type(request["scope"]) is not str or not re.fullmatch("[0-9a-f]{64}", request["scope"])):
        return {}
    if pinned() != device:
        return {}
    build = request["build"]

    def verify(decision):
        if not eligible(decision):
            return None
        spec = decision.directive
        if (type(spec) is Directive and (spec.owner, spec.device, spec.build) == (owner, device, build)
                and _scope(spec, decision.stage, decision.reservation_ref) == request["scope"]
                and pinned() == device):
            return request["scope"]

    if isinstance(lookup, Reservations):
        if not lookup.admit(owner, device, build, verify):
            return {}
    else:
        # A snapshot alone can check eligibility but cannot commit a launch.
        decision = lookup(owner, device, build)
        if not verify(decision) or decision.reservation_ref:
            return {}
    return {"research_accepted": request["nonce"]}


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
