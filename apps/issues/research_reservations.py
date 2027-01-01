"""One durable Studio launch decision for a supplied, already approved stage.

Restricted integration only. No queue scan, dispatch, process control or expiry
of uncertain starts. The trusted decision source supplies no local token.
"""

import hashlib
import re
from contextlib import contextmanager
from dataclasses import replace

from .research_clearance import Decision, _scope, answer
from .research_jobs import Directive


SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_research_reservations (
    build INTEGER PRIMARY KEY,
    scope TEXT NOT NULL,
    device_key TEXT NOT NULL,
    reference TEXT NOT NULL DEFAULT '',
    committed INTEGER NOT NULL DEFAULT 0,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS studio_research_device
    ON studio_research_reservations(device_key)
    WHERE reference != '' AND (revoked = 0 OR committed = 1);
"""


class Reservations:
    def __init__(self, builds, decision):
        self.builds = builds
        self.db = builds.db
        self.decision = decision

    @contextmanager
    def _transaction(self):
        # Match the scheduler's lock order. Initialize dependencies before
        # BEGIN because first-use schema setup can commit the connection.
        with self.builds._reservation_lock, self.db._write_lock:
            if self.db.connect().in_transaction:
                raise RuntimeError("Studio connection busy")
            self.builds._conn()
            conn = self.db.run_schema_once("studio_research_reservations", SCHEMA)
            conn.execute("BEGIN IMMEDIATE")
            before = conn.total_changes
            try:
                yield conn
                if conn.total_changes != before:
                    self.db._commit()
            finally:
                if conn.in_transaction:
                    conn.rollback()

    @staticmethod
    def _row(conn, spec, stage):
        return conn.execute("SELECT * FROM studio_research_reservations WHERE build=? AND scope=?",
                            (spec.build, _scope(spec, stage, ""))).fetchone()

    def revoke(self, spec, stage):
        """From an independently verified owner action, even before the first claim."""
        with self._transaction() as conn:
            conn.execute("""INSERT OR IGNORE INTO studio_research_reservations
                (build, scope, device_key, revoked) VALUES (?, ?, '', 1)""",
                         (spec.build, _scope(spec, stage, "")))
            row = self._row(conn, spec, stage)
            if not row:
                return None
            if not row["revoked"]:
                conn.execute("UPDATE studio_research_reservations SET revoked=1 WHERE build=?", (spec.build,))
            return "stop_requested" if row["committed"] else "revoked"

    def status(self, spec, stage, reference):
        """Trusted reconciliation only. Never return another launch grant."""
        with self._transaction() as conn:
            row = self._row(conn, spec, stage)
            if not row or not reference or row["reference"] != reference:
                return None
            if row["committed"]:
                return "stop_requested" if row["revoked"] else "committed"
            return "revoked" if row["revoked"] else "reserved"

    def exchange(self, owner, device, pinned, request):
        if type(request) is not dict:
            return {}
        check = request.copy()
        binding = "bind" in check
        reference = check.pop("bind", "")
        if binding and (type(reference) is not str or not re.fullmatch("[0-9a-f]{64}", reference)):
            return {}

        with self._transaction() as conn:
            def lookup(user, worker, build):
                nonlocal row
                current = self.decision(user, worker, build)
                if (type(current) is not Decision or type(current.directive) is not Directive
                        or current.reservation_ref != ""):
                    return None
                spec = current.directive
                if (spec.owner, spec.device, spec.build) != (user, worker, build):
                    return None
                row = self._row(conn, spec, current.stage)
                if (row and (row["revoked"] or row["committed"])) or self.builds._report_dependencies(spec.report):
                    return None
                if binding and (not row or row["reference"] not in ("", reference)):
                    return None
                stored = row["reference"] if row else ""
                return replace(current, reservation_ref=reference if binding else stored)

            row = None
            reply = answer(owner, device, pinned, lookup, check)
            if not reply:
                return {}
            build = check["build"]
            if not row:
                # First successful claim check pins the exact approved stage.
                key = hashlib.sha256(device.encode("utf-8")).hexdigest()
                changed = conn.execute("INSERT OR IGNORE INTO studio_research_reservations "
                                       "(build, scope, device_key) VALUES (?, ?, ?)", (build, check["scope"], key))
                return reply if changed.rowcount == 1 else {}
            if binding:
                if not row["reference"]:
                    changed = conn.execute("""UPDATE OR IGNORE studio_research_reservations SET reference=?
                        WHERE build=? AND reference='' AND revoked=0 AND committed=0""", (reference, build))
                    if changed.rowcount != 1:
                        return {}
                return {"research_reserved": check["nonce"]}
            if row["reference"]:
                # The commit wins once, even if the response never reaches the
                # companion. Replays cannot refresh the local validity window.
                changed = conn.execute("""UPDATE studio_research_reservations SET committed=1
                    WHERE build=? AND reference=? AND revoked=0 AND committed=0""", (build, row["reference"]))
                if changed.rowcount != 1:
                    return {}
            return reply
