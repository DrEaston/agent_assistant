"""Private, person-scoped injury evidence for Trainer.

Observations preserve what was said separately from the small normalized fields used
for retrieval.  Capture is idempotent by source id, or by a stable fingerprint when
the source has no id.  Nothing in this module infers causality or a missing symptom.
"""

import hashlib
import json
from datetime import datetime, timezone


PRECISIONS = ("instant", "part_of_day", "day", "range", "unknown")
LATERALITIES = ("left", "right", "both", "midline", "unknown")
TRENDS = ("new", "improving", "unchanged", "worsening", "resolved", "unknown")
CONTEXTS = ("rest", "start", "during", "end", "after", "next_morning", "unknown")
STATUSES = ("captured", "needs_review", "reviewed")
LINK_BASES = ("stated", "time_matched", "reviewed")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tr_injury_episodes (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, title TEXT NOT NULL,
 body_location TEXT DEFAULT '', laterality TEXT DEFAULT 'unknown', status TEXT DEFAULT 'active',
 first_observed TEXT, last_observed TEXT, resolved_at TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS tr_injury_episodes_user ON tr_injury_episodes(user_id, id);
CREATE TABLE IF NOT EXISTS tr_injury_observations (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, episode_id INTEGER,
 source_kind TEXT NOT NULL, source_id TEXT, original_text TEXT NOT NULL, reporter TEXT DEFAULT '',
 reported_at TEXT NOT NULL, observed_start TEXT, observed_end TEXT, observed_precision TEXT DEFAULT 'unknown',
 body_location TEXT DEFAULT '', laterality TEXT DEFAULT 'unknown', symptom TEXT DEFAULT '',
 severity REAL, severity_min REAL, severity_max REAL, severity_unit TEXT DEFAULT '',
 trend TEXT DEFAULT 'unknown', training_effect TEXT DEFAULT '', context TEXT DEFAULT 'unknown',
 intervention_text TEXT DEFAULT '', intervention_label TEXT DEFAULT '', response_text TEXT DEFAULT '',
 response_label TEXT DEFAULT '', interpretation_status TEXT DEFAULT 'captured', uncertainty TEXT DEFAULT '',
 fingerprint TEXT NOT NULL, supersedes_id INTEGER, created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS tr_injury_observations_fingerprint
 ON tr_injury_observations(user_id, fingerprint);
CREATE UNIQUE INDEX IF NOT EXISTS tr_injury_observations_source
 ON tr_injury_observations(user_id, source_kind, source_id) WHERE source_id IS NOT NULL AND source_id != '';
CREATE TABLE IF NOT EXISTS tr_injury_workout_links (
 observation_id INTEGER NOT NULL, user_id INTEGER NOT NULL, workout_id TEXT NOT NULL,
 link_basis TEXT NOT NULL, PRIMARY KEY(observation_id, workout_id)
);
CREATE TABLE IF NOT EXISTS tr_injury_source_imports (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, source_kind TEXT NOT NULL,
 source_id TEXT DEFAULT '', source_version TEXT DEFAULT '', fingerprint TEXT NOT NULL, imported_at TEXT NOT NULL,
 UNIQUE(user_id, source_kind, fingerprint)
)
"""


class Invalid(ValueError):
    pass


def ensure(db):
    conn = db.connect()
    if not getattr(db, "_injuries_ready", False):
        conn.executescript(SCHEMA)
        db._commit()
        db._injuries_ready = True
    return conn


def _clean(value, limit=1000):
    return " ".join(str(value or "").split())[:limit]


def _time(value, required=False):
    if value is None or value == "":
        if required:
            return datetime.now(timezone.utc).isoformat()
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc).isoformat()
    text = str(value).strip()
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise Invalid("Times must be ISO dates/times, such as 2026-12-07T08:30:00-07:00.") from None
    return text


def _choice(value, choices, name, default="unknown"):
    value = _clean(value, 30).lower() or default
    if value not in choices:
        raise Invalid(f"{name} is one of: {', '.join(choices)}.")
    return value


def _fingerprint(user_id, data):
    stable = [str(user_id), data["source_kind"], data["original_text"].casefold(), data["reported_at"],
              data.get("observed_start") or "", data.get("observed_end") or ""]
    return hashlib.sha256(json.dumps(stable, separators=(",", ":")).encode()).hexdigest()


def create_episode(db, user_id, title, body_location="", laterality="unknown"):
    title = _clean(title, 200)
    if not user_id or not title:
        raise Invalid("An episode needs a person and a title.")
    conn = ensure(db)
    now = _time(None, required=True)
    cur = conn.execute("INSERT INTO tr_injury_episodes (user_id,title,body_location,laterality,created_at) "
                       "VALUES (?,?,?,?,?)", (user_id, title, _clean(body_location, 100),
                                               _choice(laterality, LATERALITIES, "laterality"), now))
    db._commit()
    return cur.lastrowid


def record(db, user_id, original_text, source_kind, reported_at=None, **values):
    """Save one statement, returning (observation_id, created)."""
    original_text, source_kind = _clean(original_text), _clean(source_kind, 50).lower()
    if not user_id or not original_text or not source_kind:
        raise Invalid("A person, original statement and source kind are required.")
    data = {"original_text": original_text, "source_kind": source_kind,
            "reported_at": _time(reported_at, required=True),
            "observed_start": _time(values.get("observed_start")),
            "observed_end": _time(values.get("observed_end"))}
    source_id = _clean(values.get("source_id"), 200) or None
    fingerprint = _fingerprint(user_id, data)
    conn = ensure(db)
    existing = conn.execute("SELECT id FROM tr_injury_observations WHERE user_id=? AND "
                            "((? IS NOT NULL AND source_kind=? AND source_id=?) OR fingerprint=?) LIMIT 1",
                            (user_id, source_id, source_kind, source_id, fingerprint)).fetchone()
    if existing:
        return existing["id"], False
    episode_id = values.get("episode_id")
    if episode_id and not conn.execute("SELECT 1 FROM tr_injury_episodes WHERE id=? AND user_id=?",
                                       (episode_id, user_id)).fetchone():
        raise Invalid("That injury episode does not belong to this person.")
    supersedes = values.get("supersedes_id")
    if supersedes and not conn.execute("SELECT 1 FROM tr_injury_observations WHERE id=? AND user_id=?",
                                       (supersedes, user_id)).fetchone():
        raise Invalid("The observation being corrected does not belong to this person.")
    severity = values.get("severity")
    severity = float(severity) if severity not in (None, "") else None
    fields = (user_id, episode_id, source_kind, source_id, original_text, _clean(values.get("reporter"), 100),
              data["reported_at"], data["observed_start"], data["observed_end"],
              _choice(values.get("observed_precision"), PRECISIONS, "observed_precision"),
              _clean(values.get("body_location"), 100),
              _choice(values.get("laterality"), LATERALITIES, "laterality"),
              _clean(values.get("symptom"), 100), severity, values.get("severity_min"), values.get("severity_max"),
              _clean(values.get("severity_unit"), 30), _choice(values.get("trend"), TRENDS, "trend"),
              _clean(values.get("training_effect"), 300), _choice(values.get("context"), CONTEXTS, "context"),
              _clean(values.get("intervention_text")), _clean(values.get("intervention_label"), 100),
              _clean(values.get("response_text")), _clean(values.get("response_label"), 100),
              _choice(values.get("interpretation_status"), STATUSES, "interpretation_status", "captured"),
              _clean(values.get("uncertainty"), 500), fingerprint, supersedes, _time(None, required=True))
    cur = conn.execute("INSERT INTO tr_injury_observations (user_id,episode_id,source_kind,source_id,original_text,"
                       "reporter,reported_at,observed_start,observed_end,observed_precision,body_location,laterality,"
                       "symptom,severity,severity_min,severity_max,severity_unit,trend,training_effect,context,"
                       "intervention_text,intervention_label,response_text,response_label,interpretation_status,"
                       "uncertainty,fingerprint,supersedes_id,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,"
                       "?,?,?,?,?,?,?,?,?,?,?,?)", fields)
    for workout_id in values.get("workout_ids") or []:
        conn.execute("INSERT OR IGNORE INTO tr_injury_workout_links VALUES (?,?,?,?)",
                     (cur.lastrowid, user_id, str(workout_id),
                      _choice(values.get("link_basis"), LINK_BASES, "link_basis", "stated")))
    if episode_id and (data["observed_start"] or data["observed_end"]):
        first = data["observed_start"] or data["observed_end"]
        last = data["observed_end"] or data["observed_start"]
        conn.execute("UPDATE tr_injury_episodes SET first_observed=COALESCE(MIN(first_observed,?),?), "
                     "last_observed=COALESCE(MAX(last_observed,?),?) WHERE id=? AND user_id=?",
                     (first, first, last, last, episode_id, user_id))
    db._commit()
    return cur.lastrowid, True


def get(db, user_id, observation_id):
    row = ensure(db).execute("SELECT * FROM tr_injury_observations WHERE id=? AND user_id=?",
                             (observation_id, user_id)).fetchone()
    return dict(row) if row else None
