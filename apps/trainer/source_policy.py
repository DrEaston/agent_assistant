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

    def __init__(self, db, user_id, use, restrict_to=None):
        self._db = db
        self._conn = sqlite3.connect(":memory:")
        self._conn.row_factory = sqlite3.Row
        db.connect().backup(self._conn)
        clause, sources = sql_filter(use)
        if restrict_to is not None:
            sources = tuple(src for src in sources if src in restrict_to)
            marks = ", ".join("?" for _ in sources)
            clause = f"lower(COALESCE(source, '')) IN ({marks})"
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


def filtered_db(db, user_id, use, *, restrict_to=None):
    """Snapshot a database for calculations without disallowed provider rows."""
    return _FilteredDatabase(db, user_id, use, restrict_to)


STRAVA_AI_DISABLED_MESSAGE = (
    "Strava's API terms don't allow using Strava data with AI. All deterministic Trainer analytics "
    "(pace maps, strides, threshold pace, speed load, and shoes) work in full — connect COROS on "
    "the Welcome page anytime to unlock Ask Deeter AI."
)


def trainer_ai_access(db, user_id):
    """Return whether a signed-in user may use Trainer AI features (Ask Deeter / AI workout reader).

    Admins always have AI access (still row-filtered by source_policy so Strava rows never reach LLMs).
    Non-admin Trainer accounts get AI access when they chose an AI-permitted watch source (COROS),
    and stay analytics-only when using Strava.
    """
    if not db or not user_id:
        return {"allowed": False, "provider": "", "reason": "Sign in first."}
    row = db.get_user_by_id(user_id)
    user = dict(row) if row else {}
    if user.get("status", "active") != "active":
        return {"allowed": False, "provider": "", "reason": "This account is not active."}
    if user.get("role") == "admin":
        return {"allowed": True, "provider": "admin", "reason": ""}

    conn = db.connect()
    has_onboarding = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tr_athlete_onboarding'"
    ).fetchone()
    record = None
    if has_onboarding:
        rec = conn.execute(
            "SELECT selected_provider, privacy_accepted_at, terms_accepted_at, connection_state "
            "FROM tr_athlete_onboarding WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        record = dict(rec) if rec else None

    if record:
        consented = bool(record.get("privacy_accepted_at") and record.get("terms_accepted_at"))
        provider = str(record.get("selected_provider") or "").lower()
        if not consented:
            return {
                "allowed": False,
                "provider": provider,
                "reason": "Choose COROS or Strava and accept the Trainer welcome terms first.",
            }
        if allows(provider, "ai"):
            return {"allowed": True, "provider": provider, "reason": ""}
        return {"allowed": False, "provider": provider or "strava", "reason": STRAVA_AI_DISABLED_MESSAGE}

    return {"allowed": False, "provider": "strava", "reason": STRAVA_AI_DISABLED_MESSAGE}
