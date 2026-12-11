"""Source-neutral identities and matching for Trainer activity history."""

import hashlib
import json
from datetime import datetime, timezone

MATCH_ALGORITHM = "start-distance-v1"
RUN_TYPES = frozenset(("run", "trailrun", "trail run", "virtualrun", "virtual run"))

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS tr_activity_import_jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, source TEXT NOT NULL,
        fingerprint TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
        accepted_count INTEGER NOT NULL DEFAULT 0, skipped_count INTEGER NOT NULL DEFAULT 0,
        error_summary TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE (user_id, source, fingerprint))""",
    """CREATE TABLE IF NOT EXISTS tr_source_activities (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, source TEXT NOT NULL,
        source_key TEXT NOT NULL, external_id TEXT NOT NULL DEFAULT '', fingerprint TEXT NOT NULL,
        imported_workout_id INTEGER, activity_type TEXT NOT NULL, started_at TEXT NOT NULL,
        distance_m REAL, elapsed_s REAL, provenance_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (user_id, source, source_key))""",
    "CREATE INDEX IF NOT EXISTS tr_source_activities_match ON tr_source_activities (user_id, activity_type, started_at)",
    """CREATE TABLE IF NOT EXISTS tr_activity_matches (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
        left_activity_id INTEGER NOT NULL, right_activity_id INTEGER NOT NULL,
        score REAL NOT NULL, reason TEXT NOT NULL, algorithm_version TEXT NOT NULL,
        human_override INTEGER NOT NULL DEFAULT 0, matched INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (user_id, left_activity_id, right_activity_id), CHECK (left_activity_id < right_activity_id))""",
    "CREATE INDEX IF NOT EXISTS tr_activity_matches_user ON tr_activity_matches (user_id, matched)",
)


def _utc_text(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("started_at must include a timezone")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def activity_fingerprint(activity_type, started_at, distance_m=None, elapsed_s=None):
    normalized = {
        "activity_type": str(activity_type or "").strip().lower(),
        "started_at": _utc_text(started_at),
        "distance_m": None if distance_m is None else round(float(distance_m), 1),
        "elapsed_s": None if elapsed_s is None else round(float(elapsed_s), 1),
    }
    payload = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ActivityHistory:
    def __init__(self, db):
        self.db = db

    def _conn(self):
        conn = self.db.connect()
        for statement in SCHEMA:
            conn.execute(statement)
        return conn

    def upsert_activity(self, user_id, source, activity_type, started_at, *, external_id=None,
                        distance_m=None, elapsed_s=None, imported_workout_id=None, provenance=None):
        source = str(source or "").strip().lower()
        activity_type = str(activity_type or "").strip().lower()
        if not source or not activity_type:
            raise ValueError("source and activity_type are required")
        started_at = _utc_text(started_at)
        fingerprint = activity_fingerprint(activity_type, started_at, distance_m, elapsed_s)
        external_id = str(external_id or "").strip()
        source_key = f"id:{external_id}" if external_id else f"fp:{fingerprint}"
        provenance_json = json.dumps(provenance or {}, sort_keys=True, separators=(",", ":"))
        conn = self._conn()
        conn.execute(
            """INSERT INTO tr_source_activities
               (user_id, source, source_key, external_id, fingerprint, imported_workout_id,
                activity_type, started_at, distance_m, elapsed_s, provenance_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(user_id, source, source_key) DO UPDATE SET
                 external_id=excluded.external_id, fingerprint=excluded.fingerprint,
                 imported_workout_id=excluded.imported_workout_id, activity_type=excluded.activity_type,
                 started_at=excluded.started_at, distance_m=excluded.distance_m,
                 elapsed_s=excluded.elapsed_s, provenance_json=excluded.provenance_json,
                 updated_at=CURRENT_TIMESTAMP""",
            (user_id, source, source_key, external_id, fingerprint, imported_workout_id,
             activity_type, started_at, distance_m, elapsed_s, provenance_json),
        )
        self.db._commit()
        return conn.execute(
            "SELECT * FROM tr_source_activities WHERE user_id=? AND source=? AND source_key=?",
            (user_id, source, source_key),
        ).fetchone()

    def activities(self, user_id):
        return self._conn().execute(
            "SELECT * FROM tr_source_activities WHERE user_id=? ORDER BY started_at, id", (user_id,)
        ).fetchall()

    def coverage(self, user_id, month=None, owned_sources=("coros", "zepp"), comparison_source="strava"):
        """Monthly run coverage plus optional unmatched detail, without changing source facts."""
        self._sync_workout_facts(user_id, {comparison_source, *owned_sources})
        self.recompute_matches(user_id, owned_sources, comparison_source)
        conn = self._conn()
        sources = {comparison_source, *owned_sources}
        rows = [dict(row) for row in conn.execute(
            "SELECT * FROM tr_source_activities WHERE user_id=? ORDER BY started_at, id", (user_id,)
        ).fetchall() if row["source"] in sources and row["activity_type"] in RUN_TYPES]
        by_id = {row["id"]: row for row in rows}
        matched_ids = set()
        comparison_month = {}
        for match in conn.execute(
                "SELECT left_activity_id, right_activity_id FROM tr_activity_matches "
                "WHERE user_id=? AND matched=1", (user_id,)).fetchall():
            if match["left_activity_id"] in by_id and match["right_activity_id"] in by_id:
                pair = (by_id[match["left_activity_id"]], by_id[match["right_activity_id"]])
                matched_ids.update(row["id"] for row in pair)
                compared = next((row for row in pair if row["source"] == comparison_source), None)
                if compared:
                    for row in pair:
                        comparison_month[row["id"]] = compared["started_at"][:7]
        months = {}
        for row in rows:
            key = comparison_month.get(row["id"], row["started_at"][:7])
            bucket = months.setdefault(key, {"month": key, "strava": 0, "owned": 0, "matched": 0,
                                             "strava_only": 0, "owned_only": 0})
            side = "strava" if row["source"] == comparison_source else "owned"
            bucket[side] += 1
            if row["id"] in matched_ids:
                if side == "strava":
                    bucket["matched"] += 1
            else:
                bucket[f"{side}_only"] += 1
        result = {"months": [months[key] for key in sorted(months, reverse=True)]}
        if month:
            result["selected_month"] = month
            result["unmatched"] = [
                {"id": row["id"], "date": row["started_at"][:10], "source": row["source"],
                 "distance_m": row["distance_m"], "elapsed_s": row["elapsed_s"],
                 "match_state": "strava-only" if row["source"] == comparison_source else "owned-only"}
                for row in rows if row["started_at"][:7] == month and row["id"] not in matched_ids
            ]
        return result

    def _sync_workout_facts(self, user_id, sources):
        """Bring legacy canonical-log rows into the source-neutral index used by coverage."""
        conn = self._conn()
        placeholders = ",".join("?" for _ in sources)
        rows = conn.execute(
            f"SELECT id, source, external_id, activity_type, started_at, distance_meters, "
            f"elapsed_time_seconds FROM trainer_imported_workouts WHERE user_id=? AND source IN ({placeholders})",
            (user_id, *sorted(sources)),
        ).fetchall()
        for row in rows:
            if not row["started_at"]:
                continue
            try:
                self.upsert_activity(
                    user_id, row["source"], row["activity_type"], row["started_at"],
                    external_id=row["external_id"], distance_m=row["distance_meters"],
                    elapsed_s=row["elapsed_time_seconds"], imported_workout_id=row["id"],
                    provenance={"canonical_log": True},
                )
            except (TypeError, ValueError):
                continue

    def latest_import(self, user_id, source="zepp"):
        row = self._conn().execute(
            "SELECT state, accepted_count, skipped_count, error_summary, updated_at "
            "FROM tr_activity_import_jobs WHERE user_id=? AND source=? ORDER BY updated_at DESC, id DESC LIMIT 1",
            (user_id, source),
        ).fetchone()
        return dict(row) if row else None

    def set_manual_match(self, user_id, first_activity_id, second_activity_id, matched=True):
        """Record an explicit link or unlink without changing either source fact."""
        first, second = sorted((int(first_activity_id), int(second_activity_id)))
        conn = self._conn()
        count = conn.execute(
            "SELECT COUNT(*) FROM tr_source_activities WHERE user_id=? AND id IN (?, ?)",
            (user_id, first, second),
        ).fetchone()[0]
        if count != 2 or first == second:
            raise ValueError("both activities must belong to this athlete")
        conn.execute(
            """INSERT INTO tr_activity_matches
               (user_id, left_activity_id, right_activity_id, score, reason,
                algorithm_version, human_override, matched)
               VALUES (?, ?, ?, 0, 'manual decision', ?, 1, ?)
               ON CONFLICT(user_id, left_activity_id, right_activity_id) DO UPDATE SET
                 score=0, reason='manual decision', algorithm_version=excluded.algorithm_version,
                 human_override=1, matched=excluded.matched, updated_at=CURRENT_TIMESTAMP""",
            (user_id, first, second, MATCH_ALGORITHM, int(bool(matched))),
        )
        self.db._commit()

    def recompute_matches(self, user_id, owned_sources=("coros", "zepp"), comparison_source="strava"):
        """Replace automatic matches for one athlete; explicit human decisions survive."""
        conn = self._conn()
        rows = conn.execute(
            "SELECT * FROM tr_source_activities WHERE user_id=? ORDER BY started_at, id", (user_id,)
        ).fetchall()
        owned_sources = {str(value).lower() for value in owned_sources}
        owned = [r for r in rows if r["source"] in owned_sources and r["activity_type"] in RUN_TYPES]
        compared = [r for r in rows if r["source"] == comparison_source and r["activity_type"] in RUN_TYPES]
        conn.execute("DELETE FROM tr_activity_matches WHERE user_id=? AND human_override=0", (user_id,))
        candidates = {}
        for left in owned:
            choices = [(score, right) for right in compared if (score := _match_score(left, right)) is not None]
            candidates[left["id"]] = sorted(choices, key=lambda item: (item[0], item[1]["id"]))
        proposals = []
        for left in owned:
            choices = candidates[left["id"]]
            if not choices or (len(choices) > 1 and abs(choices[1][0] - choices[0][0]) < 0.01):
                continue
            best_score, right = choices[0]
            reverse = sorted(
                ((score, candidate) for candidate in owned for score, possible in candidates[candidate["id"]]
                 if possible["id"] == right["id"]), key=lambda item: (item[0], item[1]["id"])
            )
            if not reverse or reverse[0][1]["id"] != left["id"]:
                continue
            if len(reverse) > 1 and abs(reverse[1][0] - reverse[0][0]) < 0.01:
                continue
            proposals.append((best_score, left, right))
        for score, left, right in proposals:
            first, second = sorted((left["id"], right["id"]))
            conn.execute(
                """INSERT INTO tr_activity_matches
                   (user_id, left_activity_id, right_activity_id, score, reason, algorithm_version)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (user_id, first, second, score, "start and distance agree", MATCH_ALGORITHM),
            )
        self.db._commit()
        return conn.execute(
            "SELECT * FROM tr_activity_matches WHERE user_id=? AND matched=1 ORDER BY id", (user_id,)
        ).fetchall()


def _match_score(left, right):
    parse = lambda value: datetime.fromisoformat(value.replace("Z", "+00:00"))
    start_delta = abs((parse(left["started_at"]) - parse(right["started_at"])).total_seconds())
    if start_delta > 300 or left["distance_m"] is None or right["distance_m"] is None:
        return None
    distance_delta = abs(float(left["distance_m"]) - float(right["distance_m"]))
    distance_limit = max(250.0, max(float(left["distance_m"]), float(right["distance_m"])) * 0.05)
    if distance_delta > distance_limit:
        return None
    elapsed_delta = 0.0
    if left["elapsed_s"] is not None and right["elapsed_s"] is not None:
        elapsed_delta = abs(float(left["elapsed_s"]) - float(right["elapsed_s"]))
    return round(start_delta / 300.0 + distance_delta / distance_limit + elapsed_delta / 3600.0, 6)
