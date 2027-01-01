"""Opt-in check of one local research admission over the paired companion channel.

The existing authenticated transport is the trust boundary. Fingerprints compare
independently supplied scopes. They are neither credentials nor proof of approval.
"""

import hashlib
import json
import re
import secrets
import time
from contextlib import contextmanager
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
    decision = lookup(owner, device, build)
    if (type(decision) is not Decision or decision.approved is not True
            or decision.revoked is not False or decision.dependencies_met is not True):
        return {}
    spec = decision.directive
    if (type(spec) is not Directive or (spec.owner, spec.device, spec.build) != (owner, device, build)
            or _scope(spec, decision.stage, decision.reservation_ref) != request["scope"]
            or pinned() != device):
        return {}
    return {"research_accepted": request["nonce"]}


class ClearanceCheck:
    """Single-threaded companion. Only receive replies directly from the trusted wait call."""

    response_key = "research_accepted"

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


class ReservationCheck:
    """Bind a journal reservation after claim. An acknowledgement cannot grant admission."""

    response_key = "research_reserved"

    def __init__(self, spec, stage, reservation):
        self._reference = reservation_ref(reservation)
        if not self._reference:
            raise ValueError("Missing reservation")
        self._scope = _scope(spec, stage, self._reference)
        self._build = spec.build
        self._pending = None
        self.bound = False

    def request(self):
        self.bound = False
        self._pending = secrets.token_hex(24)
        return {"build": self._build, "scope": self._scope, "nonce": self._pending, "bind": self._reference}

    def receive(self, accepted):
        pending, self._pending = self._pending, None
        self.bound = pending is not None and type(accepted) is str and accepted == pending
