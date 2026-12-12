"""Fail-closed rules for provider-derived Trainer data."""

import sqlite3

USES = ("store", "owner_calculation", "ai", "coach", "research")

POLICY = {
    "coros": frozenset(("store", "owner_calculation", "ai")),
    "strava": frozenset(("store", "owner_calculation")),
    "dieter": frozenset(("store", "owner_calculation", "ai", "research")),
    # Files the owner supplied have the same boundary as data entered in Dieter.
    "zepp": frozenset(("store", "owner_calculation", "ai", "research")),
    "fit": frozenset(("store", "owner_calculation", "ai", "research")),
}


def allows(source, use):
    """Return False for an unknown source or use; adapters must opt in explicitly."""
    return use in USES and use in POLICY.get(str(source or "").lower(), ())


def require(source, use):
    if not allows(source, use):
        raise PermissionError(f"Trainer source {source or 'unknown'} is not allowed for {use}.")


def user_sources(db, user_id):
    try:
        rows = db.connect().execute(
            "SELECT DISTINCT source FROM trainer_imported_workouts WHERE user_id = ?", (user_id,)
        ).fetchall()
    except Exception as exc:
        if "no such table" in str(exc):
            return set()
        raise
    return {str(row["source"] or "").lower() for row in rows}


def user_allows(db, user_id, use):
    """Compatibility helper for account-level features, not a gate for reading workout rows.

    Callers that expose workouts must filter each row with :func:`allows`.  One
    disallowed source in an account must never disable unrelated allowed data.
    """
    sources = user_sources(db, user_id)
    return all(allows(source, use) for source in sources)


def allowed_sources(use):
    """The explicit source allow-list for a boundary (unknown sources stay closed)."""
    return tuple(source for source in POLICY if allows(source, use))


def sql_filter(use, column="source"):
    """Return a parameterized per-row allow-list clause and its parameters."""
    sources = allowed_sources(use)
    placeholders = ", ".join("?" for _ in sources)
    return f"lower(COALESCE({column}, '')) IN ({placeholders})", sources


class _FilteredDatabase:
    """Database snapshot containing only rows allowed at one boundary."""

    def __init__(self, db, user_id, use):
        self._db = db
        self._conn = sqlite3.connect(":memory:")
        self._conn.row_factory = sqlite3.Row
        db.connect().backup(self._conn)
        clause, sources = sql_filter(use)
        blocked = self._conn.execute(
            f"SELECT external_id FROM trainer_imported_workouts WHERE user_id=? AND NOT ({clause})",
            (user_id, *sources)).fetchall()
        external_ids = [row[0] for row in blocked]
        if external_ids:
            marks = ", ".join("?" for _ in external_ids)
            if self._conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tr_run_speed'").fetchone():
                self._conn.execute(f"DELETE FROM tr_run_speed WHERE user_id=? AND external_id IN ({marks})",
                                   (user_id, *external_ids))
        self._conn.execute(f"DELETE FROM trainer_imported_workouts WHERE user_id=? AND NOT ({clause})",
                           (user_id, *sources))

    def connect(self):
        return self._conn

    def __getattr__(self, name):
        return getattr(self._db, name)


def filtered_db(db, user_id, use):
    """Snapshot a database for calculations without disallowed provider rows."""
    return _FilteredDatabase(db, user_id, use)
