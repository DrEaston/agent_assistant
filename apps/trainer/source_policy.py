"""Fail-closed rules for provider-derived Trainer data."""

USES = ("store", "owner_calculation", "ai", "coach")

POLICY = {
    "coros": frozenset(("store", "owner_calculation", "ai")),
    "strava": frozenset(("store", "owner_calculation")),
    "dieter": frozenset(("store", "owner_calculation", "ai")),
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
    """No provider data is harmless; every present provider must permit the requested boundary."""
    sources = user_sources(db, user_id)
    return all(allows(source, use) for source in sources)
