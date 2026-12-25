"""Fail-closed accounting for Deeter-funded consumer conversation turns.

This module does not call a provider.  A caller must present the capability
stored on the server-owned thread; browser labels are never billing authority.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone


SCHEMA = """
CREATE TABLE IF NOT EXISTS conversation_allowance_reservations (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    capability TEXT NOT NULL,
    operation TEXT NOT NULL,
    reserved_units INTEGER NOT NULL,
    actual_units INTEGER,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    settled_at REAL
);
CREATE INDEX IF NOT EXISTS allowance_user_time
ON conversation_allowance_reservations (user_id, created_at);
"""

SAFE_OPERATIONS = frozenset({"send", "retry", "model_switch", "transfer", "voice"})
PERMANENTLY_DENIED_PREFIXES = ("studio.", "development.", "build.", "code.")


class AllowanceDenied(RuntimeError):
    """A display-safe refusal made before provider invocation."""


@dataclass(frozen=True)
class AllowanceReservation:
    id: str
    user_id: int
    capability: str
    reserved_units: int
    status: str


class IncludedAllowance:
    """Atomically reserves hard-capped units, disabled unless explicitly configured."""

    def __init__(self, db, *, enabled=False, allowed_capabilities=(), per_user_units=0,
                 aggregate_units=0, max_turn_units=0, max_input_chars=4000,
                 max_output_units=1000, requests_per_window=0, window_seconds=3600,
                 max_concurrent=1, approved_models=None, period_seconds=0,
                 max_turns_per_user=0, period_start=None, clock=time.time):
        self.db = db
        self.enabled = bool(enabled)
        self.allowed_capabilities = frozenset(str(item) for item in allowed_capabilities)
        self.per_user_units = max(0, int(per_user_units))
        self.aggregate_units = max(0, int(aggregate_units))
        self.max_turn_units = max(0, int(max_turn_units))
        self.max_input_chars = max(0, int(max_input_chars))
        self.max_output_units = max(0, int(max_output_units))
        self.requests_per_window = max(0, int(requests_per_window))
        self.window_seconds = max(1, int(window_seconds))
        self.max_concurrent = max(1, int(max_concurrent))
        self.approved_models = {str(scope): tuple(str(model) for model in models)
                                for scope, models in (approved_models or {}).items()}
        self.period_seconds = max(0, int(period_seconds))
        self.max_turns_per_user = max(0, int(max_turns_per_user))
        self.period_start = period_start
        self.clock = clock
        self._lock = threading.RLock()

    def _conn(self):
        conn = self.db.connect()
        conn.executescript(SCHEMA)
        return conn

    def reserve(self, reservation_id, user_id, server_capability, *, operation="send",
                context_capabilities=(), input_chars=0, requested_output_units=0, model=""):
        """Revalidate scope and atomically reserve worst-case units before a provider call."""
        capability = str(server_capability or "")
        contexts = tuple(str(item) for item in context_capabilities) or (capability,)
        requested = int(requested_output_units)
        if not self.enabled or not all((self.per_user_units, self.aggregate_units, self.max_turn_units)):
            raise AllowanceDenied("Included API credits are disabled.")
        if (capability not in self.allowed_capabilities
                or capability.startswith(PERMANENTLY_DENIED_PREFIXES)):
            raise AllowanceDenied("Included API credits are not available for this kind of conversation.")
        if any(item != capability for item in contexts):
            raise AllowanceDenied("Mixed conversation contexts cannot use included API credits.")
        if operation not in SAFE_OPERATIONS:
            raise AllowanceDenied("Actions and tools cannot use included API credits.")
        models = self.approved_models.get(capability, ())
        if models and str(model) != models[0]:
            raise AllowanceDenied("That model is not the approved lowest-cost included model.")
        if int(input_chars) < 0 or int(input_chars) > self.max_input_chars:
            raise AllowanceDenied("This request exceeds the included context limit.")
        if requested <= 0 or requested > self.max_output_units:
            raise AllowanceDenied("This request exceeds the included response limit.")
        units = min(self.max_turn_units, requested)
        now = float(self.clock())
        with self._lock, self.db._write_lock:
            conn = self._conn()
            existing = conn.execute(
                "SELECT * FROM conversation_allowance_reservations WHERE id=?", (str(reservation_id),)
            ).fetchone()
            if existing:
                if (existing["user_id"] == int(user_id) and existing["capability"] == capability
                        and existing["operation"] == operation and existing["reserved_units"] == units):
                    return self._reservation(existing)
                raise AllowanceDenied("That included-credit request conflicts with an earlier request.")
            since = now - self.window_seconds
            period_start = (float(self.period_start(now)) if self.period_start else
                            now - (now % self.period_seconds) if self.period_seconds else 0)
            recent = conn.execute(
                "SELECT COUNT(*) FROM conversation_allowance_reservations WHERE user_id=? AND created_at>=?",
                (int(user_id), since),
            ).fetchone()[0]
            active = conn.execute(
                "SELECT COUNT(*) FROM conversation_allowance_reservations WHERE user_id=? AND status='reserved'",
                (int(user_id),),
            ).fetchone()[0]
            if self.requests_per_window <= 0 or recent >= self.requests_per_window:
                raise AllowanceDenied("The included-credit rate limit has been reached.")
            turns = conn.execute(
                "SELECT COUNT(*) FROM conversation_allowance_reservations WHERE user_id=? AND created_at>=?",
                (int(user_id), period_start),
            ).fetchone()[0]
            if self.max_turns_per_user and turns >= self.max_turns_per_user:
                raise AllowanceDenied("The included turn allowance has been exhausted.")
            if active >= self.max_concurrent:
                raise AllowanceDenied("An included-credit response is already in progress.")
            period_where = "created_at>=?"
            user_total = self._total(conn, f"WHERE user_id=? AND {period_where}",
                                     (int(user_id), period_start))
            aggregate_total = self._total(conn, f"WHERE {period_where}", (period_start,))
            if user_total + units > self.per_user_units or aggregate_total + units > self.aggregate_units:
                raise AllowanceDenied("The included API allowance has been exhausted.")
            conn.execute(
                "INSERT INTO conversation_allowance_reservations "
                "(id,user_id,capability,operation,reserved_units,status,created_at) VALUES (?,?,?,?,?,'reserved',?)",
                (str(reservation_id), int(user_id), capability, operation, units, now),
            )
            self.db._commit()
            row = conn.execute(
                "SELECT * FROM conversation_allowance_reservations WHERE id=?", (str(reservation_id),)
            ).fetchone()
            return self._reservation(row)

    def reconcile(self, reservation_id, actual_units=None, *, outcome="completed"):
        """Settle once. Unknown usage keeps the full reservation consumed, never releases it."""
        if outcome not in {"completed", "failed", "timeout", "cancelled"}:
            raise ValueError("Unknown allowance outcome.")
        with self._lock, self.db._write_lock:
            conn = self._conn()
            row = conn.execute(
                "SELECT * FROM conversation_allowance_reservations WHERE id=?", (str(reservation_id),)
            ).fetchone()
            if not row:
                raise AllowanceDenied("That included-credit reservation is unavailable.")
            if row["status"] != "reserved":
                expected = row["actual_units"]
                supplied = expected if actual_units is None else int(actual_units)
                if supplied != expected:
                    raise AllowanceDenied("That included-credit result was already reconciled.")
                return self._reservation(row)
            actual = row["reserved_units"] if actual_units is None else int(actual_units)
            if actual < 0 or actual > row["reserved_units"]:
                raise AllowanceDenied("Provider usage exceeded the reserved allowance.")
            status = "reconciled" if outcome == "completed" else "consumed_uncertain"
            if outcome != "completed" and actual_units is None:
                actual = row["reserved_units"]
            conn.execute(
                "UPDATE conversation_allowance_reservations SET actual_units=?,status=?,settled_at=? "
                "WHERE id=? AND status='reserved'",
                (actual, status, float(self.clock()), str(reservation_id)),
            )
            self.db._commit()
            return self._reservation(conn.execute(
                "SELECT * FROM conversation_allowance_reservations WHERE id=?", (str(reservation_id),)
            ).fetchone())

    def status(self, user_id):
        """Return display-safe current-period totals from the authoritative ledger."""
        now = float(self.clock())
        period_start = (float(self.period_start(now)) if self.period_start else
                        now - (now % self.period_seconds) if self.period_seconds else 0)
        conn = self._conn()
        personal_used = self._total(conn, "WHERE user_id=? AND created_at>=?", (int(user_id), period_start))
        aggregate_used = self._total(conn, "WHERE created_at>=?", (period_start,))
        unknown_usage = conn.execute(
            "SELECT COUNT(*) FROM conversation_allowance_reservations "
            "WHERE created_at>=? AND status='consumed_uncertain'", (period_start,)
        ).fetchone()[0]
        if self.period_start:
            start = datetime.fromtimestamp(period_start, tz=timezone.utc)
            year, month = (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
            reset_at = datetime(year, month, 1, tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
        elif self.period_seconds:
            reset_at = datetime.fromtimestamp(period_start + self.period_seconds, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        else:
            reset_at = ""
        return {
            "personal_remaining": max(0, self.per_user_units - personal_used),
            "personal_limit": self.per_user_units,
            "aggregate_remaining": max(0, self.aggregate_units - aggregate_used),
            "aggregate_limit": self.aggregate_units,
            "reset_at": reset_at,
            "unknown_usage": bool(unknown_usage),
        }

    @staticmethod
    def _total(conn, where="", params=()):
        return conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN actual_units IS NULL THEN reserved_units ELSE actual_units END),0) "
            f"FROM conversation_allowance_reservations {where}", params,
        ).fetchone()[0]

    @staticmethod
    def _reservation(row):
        return AllowanceReservation(row["id"], row["user_id"], row["capability"],
                                    row["reserved_units"], row["status"])
