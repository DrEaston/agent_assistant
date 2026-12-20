"""Private, person-scoped injury evidence for Trainer.

Observations preserve what was said separately from the small normalized fields used
for retrieval.  Capture is idempotent by source id, or by a stable fingerprint when
the source has no id.  Nothing in this module infers causality or a missing symptom.
"""

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone


PRECISIONS = ("instant", "part_of_day", "day", "range", "unknown")
LATERALITIES = ("left", "right", "both", "midline", "unknown")
TRENDS = ("new", "improving", "unchanged", "worsening", "resolved", "unknown")
CONTEXTS = ("rest", "start", "during", "end", "after", "next_morning", "unknown")
STATUSES = ("captured", "needs_review", "reviewed")
LINK_BASES = ("stated", "time_matched", "reviewed")
SYMPTOM_WORDS = ("pain", "sore", "soreness", "hurt", "hurting", "ache", "aching", "niggle",
                 "tight", "tightness", "tender", "swollen", "swelling")
BODY_LOCATIONS = ("achilles", "ankle", "arch", "calf", "foot", "groin", "hamstring", "heel",
                  "hip", "knee", "quad", "shin", "toe")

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
);
CREATE TABLE IF NOT EXISTS tr_injury_migrations (
 name TEXT PRIMARY KEY, completed_at TEXT NOT NULL
)
"""


class Invalid(ValueError):
    pass


def ensure(db):
    conn = db.connect()
    if not getattr(db, "_injuries_ready", False):
        conn.executescript(SCHEMA)
        db._injuries_ready = True
        try:
            _normalize_existing(db, conn)
            db._commit()
        except Exception:
            db._injuries_ready = False
            raise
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
              data.get("observed_start") or "", data.get("observed_end") or "", data.get("source_id") or ""]
    return hashlib.sha256(json.dumps(stable, separators=(",", ":")).encode()).hexdigest()


def _structured_fields(text, **hints):
    """Extract only explicit, low-ambiguity injury fields from a person's words."""
    lowered = _clean(text).casefold()
    fields = {}
    for location in BODY_LOCATIONS:
        if re.search(rf"\b{re.escape(location)}s?\b", lowered):
            fields["body_location"] = location
            break
    if re.search(r"\bleft\b", lowered):
        fields["laterality"] = "left"
    elif re.search(r"\bright\b", lowered):
        fields["laterality"] = "right"
    elif re.search(r"\b(both|bilateral)\b", lowered):
        fields["laterality"] = "both"
    symptom_forms = (
        ("swelling", ("swollen", "swelling")), ("tightness", ("tight", "tightness")),
        ("soreness", ("sore", "soreness")), ("aching", ("ache", "aching")),
        ("pain", ("pain", "hurt", "hurting")), ("tenderness", ("tender",)),
        ("niggle", ("niggle",)),
    )
    for label, words in symptom_forms:
        if any(re.search(rf"\b{word}\b", lowered) for word in words):
            fields["symptom"] = label
            break
    if re.search(r"\b(worse|worsening|more painful|more sore)\b", lowered):
        fields["trend"] = "worsening"
    elif re.search(r"\b(better|improving|less painful|less sore)\b", lowered):
        fields["trend"] = "improving"
    elif re.search(r"\b(gone|resolved|no longer|doesn't hurt|does not hurt)\b", lowered):
        fields["trend"] = "resolved"
    elif re.search(r"\b(same|unchanged|still)\b", lowered):
        fields["trend"] = "unchanged"
    elif fields.get("symptom"):
        fields["trend"] = "new"
    contexts = (("next_morning", r"\b(next morning|morning after)\b"),
                ("during", r"\b(during|while running|mid[- ]run)\b"),
                ("start", r"\b(at the start|starting out|early in)\b"),
                ("end", r"\b(near the end|at the end|late in)\b"),
                ("after", r"\b(after|post[- ]run|afterward)\b"),
                ("rest", r"\b(at rest|resting)\b"))
    for context, pattern in contexts:
        if re.search(pattern, lowered):
            fields["context"] = context
            break
    severity = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:/\s*10|out of\s+(?:10|ten))\b", lowered)
    if severity:
        rating = float(severity.group(1))
        if 0 <= rating <= 10:
            fields.update(severity=rating, severity_min=0, severity_max=10, severity_unit="rating")
    for key, value in hints.items():
        if value not in (None, "", "unknown"):
            fields[key] = value
    fields.setdefault("laterality", "unknown")
    fields.setdefault("trend", "unknown")
    fields.setdefault("context", "unknown")
    return fields


def _normalize_existing(db, conn):
    """Complete the one-time normalization of previously captured evidence."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "tr_injury_observations" not in tables:
        return 0
    migration_name = "structured-observations-v6"
    if conn.execute("SELECT 1 FROM tr_injury_migrations WHERE name=?", (migration_name,)).fetchone():
        return 0
    rows = conn.execute(
        "SELECT id,source_id,original_text,body_location,laterality,symptom,severity,severity_min,severity_max,"
        "severity_unit,trend,context "
        "FROM tr_injury_observations o WHERE NOT EXISTS ("
        "SELECT 1 FROM tr_injury_observations newer "
        "WHERE newer.user_id=o.user_id AND newer.supersedes_id=o.id) ORDER BY id"
    ).fetchall()
    shared_severity = {}
    for row in rows:
        if row["severity"] is not None:
            shared_severity.setdefault(row["original_text"], (
                row["severity"], row["severity_min"], row["severity_max"], row["severity_unit"]))
    changed = 0
    for row in rows:
        parsed = _structured_fields(row["original_text"])
        values = {key: (parsed.get(key) if row[key] in (None, "", "unknown") else row[key]) or "" for key in
                  ("body_location", "laterality", "symptom", "trend", "context")}
        values["laterality"] = values["laterality"] or "unknown"
        values["trend"] = values["trend"] or "unknown"
        values["context"] = values["context"] or "unknown"
        conn.execute("UPDATE tr_injury_observations SET body_location=?,laterality=?,symptom=?,trend=?,context=? "
                     "WHERE id=?", (*values.values(), row["id"]))
        severity = None
        if parsed.get("severity") is not None:
            severity = (parsed["severity"], parsed["severity_min"], parsed["severity_max"], parsed["severity_unit"])
        elif row["original_text"] in shared_severity:
            severity = shared_severity[row["original_text"]]
        if row["severity"] is None and severity is not None:
            conn.execute(
                "UPDATE tr_injury_observations SET severity=?,severity_min=?,severity_max=?,severity_unit=? WHERE id=?",
                (*severity, row["id"]))
        changed += 1
        segments = _symptom_segments(row["original_text"])
        if len(segments) > 1 and ":normalized:" not in (row["source_id"] or ""):
            original = conn.execute("SELECT * FROM tr_injury_observations WHERE id=?", (row["id"],)).fetchone()
            for index, segment in enumerate(segments, 1):
                parsed_segment = _structured_fields(segment["structured_text"])
                replacement_id, created = record(
                    db, original["user_id"], original["original_text"], original["source_kind"],
                    source_id=f"{original['source_id'] or original['id']}:normalized:{index}",
                    reported_at=original["reported_at"], observed_start=original["observed_start"],
                    observed_end=original["observed_end"], observed_precision=original["observed_precision"],
                    _structured_text=segment["structured_text"], body_location=parsed_segment.get("body_location", ""),
                    laterality=parsed_segment.get("laterality", "unknown"),
                    symptom=parsed_segment.get("symptom", ""), severity=parsed_segment.get("severity"),
                    severity_min=parsed_segment.get("severity_min"), severity_max=parsed_segment.get("severity_max"),
                    severity_unit=parsed_segment.get("severity_unit", ""),
                    trend=parsed_segment.get("trend", "unknown"), context=parsed_segment.get("context", "unknown"),
                    episode_id=original["episode_id"], reporter=original["reporter"],
                    training_effect=original["training_effect"], intervention_text=original["intervention_text"],
                    intervention_label=original["intervention_label"], response_text=original["response_text"],
                    response_label=original["response_label"], interpretation_status="needs_review",
                    uncertainty="Split conservatively from explicit symptom clauses; review ambiguous details.",
                    supersedes_id=original["id"] if index == 1 else None)
                if created:
                    conn.execute(
                        "INSERT OR IGNORE INTO tr_injury_workout_links (observation_id,user_id,workout_id,link_basis) "
                        "SELECT ?,user_id,workout_id,link_basis FROM tr_injury_workout_links WHERE observation_id=?",
                        (replacement_id, original["id"]))
                    changed += 1
    conn.execute("INSERT INTO tr_injury_migrations (name,completed_at) VALUES (?,?)",
                 (migration_name, _time(None, required=True)))
    return changed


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
    source_id = _clean(values.get("source_id"), 200) or None
    data = {"original_text": original_text, "source_kind": source_kind, "source_id": source_id,
            "reported_at": _time(reported_at, required=True),
            "observed_start": _time(values.get("observed_start")),
            "observed_end": _time(values.get("observed_end"))}
    normalized = _structured_fields(values.pop("_structured_text", original_text), **values)
    fingerprint = _fingerprint(user_id, data)
    conn = ensure(db)
    existing = conn.execute(
        "SELECT id FROM tr_injury_observations WHERE user_id=? AND "
        "((? IS NOT NULL AND source_kind=? AND source_id=?) OR (? IS NULL AND fingerprint=?)) LIMIT 1",
        (user_id, source_id, source_kind, source_id, source_id, fingerprint)).fetchone()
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
    severity = normalized.get("severity")
    severity = float(severity) if severity not in (None, "") else None
    fields = (user_id, episode_id, source_kind, source_id, original_text, _clean(values.get("reporter"), 100),
              data["reported_at"], data["observed_start"], data["observed_end"],
              _choice(values.get("observed_precision"), PRECISIONS, "observed_precision"),
              _clean(normalized.get("body_location"), 100),
              _choice(normalized.get("laterality"), LATERALITIES, "laterality"),
              _clean(normalized.get("symptom"), 100), severity, normalized.get("severity_min"), normalized.get("severity_max"),
              _clean(normalized.get("severity_unit"), 30), _choice(normalized.get("trend"), TRENDS, "trend"),
              _clean(values.get("training_effect"), 300), _choice(normalized.get("context"), CONTEXTS, "context"),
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


def assign_episode(db, user_id, observation_id, episode_id=None):
    """Group current evidence without changing the statement it preserves."""
    conn = ensure(db)
    observation = conn.execute("SELECT id,observed_start,observed_end FROM tr_injury_observations "
                               "WHERE id=? AND user_id=?",
                               (int(observation_id), user_id)).fetchone()
    if not observation:
        raise Invalid("That observation does not belong to this person.")
    if episode_id not in (None, ""):
        episode_id = int(episode_id)
        if not conn.execute("SELECT 1 FROM tr_injury_episodes WHERE id=? AND user_id=?",
                            (episode_id, user_id)).fetchone():
            raise Invalid("That injury episode does not belong to this person.")
    else:
        episode_id = None
    conn.execute("UPDATE tr_injury_observations SET episode_id=? WHERE id=? AND user_id=?",
                 (episode_id, int(observation_id), user_id))
    if episode_id and (observation["observed_start"] or observation["observed_end"]):
        first = observation["observed_start"] or observation["observed_end"]
        last = observation["observed_end"] or observation["observed_start"]
        conn.execute("UPDATE tr_injury_episodes SET first_observed=COALESCE(MIN(first_observed,?),?), "
                     "last_observed=COALESCE(MAX(last_observed,?),?) WHERE id=? AND user_id=?",
                     (first, first, last, last, episode_id, user_id))
    db._commit()


def correct(db, user_id, observation_id, original_text, **changes):
    """Create a current replacement while retaining the original evidence."""
    old = get(db, user_id, observation_id)
    if not old:
        raise Invalid("That observation does not belong to this person.")
    copied = {name: old.get(name) for name in (
        "episode_id", "observed_start", "observed_end", "observed_precision", "body_location", "laterality",
        "symptom", "severity", "severity_min", "severity_max", "severity_unit", "trend", "training_effect",
        "context", "intervention_text", "intervention_label", "response_text", "response_label", "uncertainty")}
    copied.update({name: value for name, value in changes.items() if value is not None})
    copied.update({"supersedes_id": int(observation_id), "interpretation_status": "reviewed",
                   "reporter": "Trainer injury history"})
    corrected_id, created = record(db, user_id, original_text, "manual_correction", **copied)
    if created:
        conn = ensure(db)
        conn.execute("INSERT OR IGNORE INTO tr_injury_workout_links (observation_id,user_id,workout_id,link_basis) "
                     "SELECT ?,user_id,workout_id,link_basis FROM tr_injury_workout_links "
                     "WHERE observation_id=? AND user_id=?", (corrected_id, int(observation_id), user_id))
        db._commit()
    return corrected_id, created


def _symptom_text(*parts):
    text = _clean(" ".join(str(part or "") for part in parts))
    lowered = text.casefold()
    return text if any(word in lowered for word in SYMPTOM_WORDS) else ""


def _symptom_segments(text):
    """Return distinct located symptoms, including conservative shared-symptom shorthand."""
    text = _clean(text)
    clauses = [_clean(part) for part in re.split(r"\s*(?:[.;]|\bbut\b|\band\b)\s*", text,
                                                 flags=re.IGNORECASE) if _clean(part)]
    parsed_clauses = [(part, _structured_fields(part)) for part in clauses]
    statement_fields = _structured_fields(text)
    explicit_symptoms = {parsed.get("symptom") for _, parsed in parsed_clauses if parsed.get("symptom")}
    shared_symptom = next(iter(explicit_symptoms)) if len(explicit_symptoms) == 1 else None
    symptoms, identities = [], set()
    for part, parsed in parsed_clauses:
        if not parsed.get("body_location") or (not parsed.get("symptom") and not shared_symptom):
            continue
        structured_text = part if parsed.get("symptom") else f"{part} {shared_symptom}"
        parsed = _structured_fields(structured_text)
        if parsed.get("severity") is None and statement_fields.get("severity") is not None:
            structured_text = f'{structured_text} {statement_fields["severity"]:g}/10'
            parsed = _structured_fields(structured_text)
        identity = (parsed.get("body_location"), parsed.get("laterality"), parsed.get("symptom"))
        if identity not in identities:
            symptoms.append({"text": text, "structured_text": structured_text})
            identities.add(identity)
    return symptoms if len(symptoms) > 1 else [{"text": text, "structured_text": text}]


def record_symptom_statement(db, user_id, text, source_kind, source_id, **values):
    """Capture each explicit symptom clause while retaining stable source identities."""
    segments = _symptom_segments(text)
    results = []
    for index, segment in enumerate(segments, 1):
        segment_source = str(source_id) if len(segments) == 1 else f"{source_id}:{index}"
        segment_values = dict(values)
        if len(segments) > 1:
            for key in ("body_location", "laterality", "symptom", "severity", "trend", "context"):
                segment_values.pop(key, None)
        results.append(record(db, user_id, segment["text"], source_kind, source_id=segment_source,
                              _structured_text=segment["structured_text"], **segment_values))
    return results


def capture_reflection(db, user_id, reflection_id):
    """Copy a symptom-bearing run reflection into injury evidence, once."""
    conn = ensure(db)
    row = conn.execute(
        "SELECT r.*,w.started_at FROM trainer_run_reflections r JOIN trainer_imported_workouts w "
        "ON w.id=r.imported_workout_id WHERE r.id=? AND r.user_id=?", (reflection_id, user_id)).fetchone()
    if not row:
        return None, False
    flags = " ".join(json.loads(row["body_flags_json"] or "[]"))
    text = _symptom_text(row["notes"], row["feel"], flags)
    if not text:
        return None, False
    original = _clean("; ".join(part for part in (row["notes"], row["feel"], flags) if part))
    results = []
    segments = _symptom_segments(original)
    for index, segment in enumerate(segments, 1):
        source_id = str(row["id"]) if len(segments) == 1 else f"{row['id']}:{index}"
        results.append(record(
            db, user_id, segment["text"], "run_reflection", source_id=source_id,
            _structured_text=segment["structured_text"],
            reported_at=row["updated_at"] or row["created_at"],
            observed_start=row["started_at"] or None, observed_precision="instant",
            workout_ids=[str(row["imported_workout_id"])], link_basis="stated",
            interpretation_status="needs_review",
            uncertainty="Normalized only from explicit words; ambiguous details still need review."))
    return results[0][0], any(created for _, created in results)


def _backfill_candidates(db, user_id):
    """Yield conservative candidates from sources Trainer already owns for this person."""
    conn = ensure(db)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "tr_recovery_checkins" in tables:
        rows = conn.execute("SELECT * FROM tr_recovery_checkins WHERE user_id=? AND answered_at IS NOT NULL "
                            "ORDER BY id", (user_id,)).fetchall()
        for row in rows:
            text = _symptom_text(row["answer"], row["read"], row["sore_where"])
            if text:
                segments = _symptom_segments(row["answer"])
                for index, segment in enumerate(segments, 1):
                    source_id = str(row["id"]) if len(segments) == 1 else f"{row['id']}:{index}"
                    yield {"source_kind": "recovery_checkin", "source_id": source_id,
                           "original_text": segment["text"], "_structured_text": segment["structured_text"],
                           "reported_at": row["answered_at"],
                           "body_location": row["sore_where"] if len(segments) == 1 else "",
                           "symptom": row["read"] if len(segments) == 1 and row["read"] in ("sore", "hurting") else "",
                           "observed_precision": "unknown", "interpretation_status": "needs_review",
                           "uncertainty": "Historical check-in did not state a precise observed time."}
    if "trainer_run_reflections" in tables:
        rows = conn.execute(
            "SELECT r.*,w.started_at FROM trainer_run_reflections r JOIN trainer_imported_workouts w "
            "ON w.id=r.imported_workout_id WHERE r.user_id=? ORDER BY r.id", (user_id,)).fetchall()
        for row in rows:
            flags = " ".join(json.loads(row["body_flags_json"] or "[]"))
            text = _symptom_text(row["notes"], row["feel"], flags)
            if text:
                original = _clean("; ".join(part for part in (row["notes"], row["feel"], flags) if part))
                segments = _symptom_segments(original)
                for index, segment in enumerate(segments, 1):
                    source_id = str(row["id"]) if len(segments) == 1 else f"{row['id']}:{index}"
                    yield {"source_kind": "run_reflection", "source_id": source_id,
                           "original_text": segment["text"], "_structured_text": segment["structured_text"],
                           "reported_at": row["created_at"],
                           "observed_start": row["started_at"] or None, "observed_precision": "instant",
                           "workout_ids": [str(row["imported_workout_id"])], "link_basis": "stated",
                           "interpretation_status": "needs_review",
                           "uncertainty": "Normalized only from explicit words; ambiguous details still need review."}


def backfill(db, user_id, dry_run=True):
    """Preview or import historical Trainer evidence. Repeated commits create no duplicates."""
    candidates = list(_backfill_candidates(db, user_id))
    conn = ensure(db)
    summary = {"dry_run": bool(dry_run), "candidates": len(candidates), "created": 0, "duplicates": 0,
               "needs_review": sum(c["interpretation_status"] == "needs_review" for c in candidates),
               "by_source": {}}
    for candidate in candidates:
        kind = candidate["source_kind"]
        summary["by_source"][kind] = summary["by_source"].get(kind, 0) + 1
        exists = conn.execute("SELECT id FROM tr_injury_observations WHERE user_id=? AND source_kind=? "
                              "AND source_id=?", (user_id, kind, candidate["source_id"])).fetchone()
        if exists:
            summary["duplicates"] += 1
        elif not dry_run:
            values = dict(candidate)
            original = values.pop("original_text")
            source_kind = values.pop("source_kind")
            reported_at = values.pop("reported_at")
            record(db, user_id, original, source_kind, reported_at=reported_at, **values)
            conn.execute("INSERT OR IGNORE INTO tr_injury_source_imports "
                         "(user_id,source_kind,source_id,fingerprint,imported_at) VALUES (?,?,?,?,?)",
                         (user_id, kind, candidate["source_id"],
                          hashlib.sha256(f"{kind}:{candidate['source_id']}".encode()).hexdigest(),
                          _time(None, required=True)))
            summary["created"] += 1
    if not dry_run and summary["created"]:
        db._commit()
    summary["limitations"] = ["Only symptom-bearing recovery check-ins and run reflections are candidates.",
                              "Imported interpretations require review; no missing report means no symptoms."]
    return summary


def _instant(value, end_of_day=False):
    """Comparable UTC instant; date-only evidence deliberately keeps its broad bound."""
    if not value:
        return None
    text = str(value)
    if len(text) == 10:
        dt = datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
        return dt + (timedelta(days=1) if end_of_day else timedelta())
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def history(db, user_id, episode_id=None):
    """Current evidence only. Corrections remain stored but their superseded rows are omitted."""
    conn = ensure(db)
    params = [user_id]
    episode_filter = ""
    if episode_id is not None:
        episode_filter = " AND o.episode_id=?"
        params.append(int(episode_id))
    rows = conn.execute(
        "SELECT o.* FROM tr_injury_observations o WHERE o.user_id=?" + episode_filter +
        " AND NOT EXISTS (SELECT 1 FROM tr_injury_observations newer "
        "WHERE newer.user_id=o.user_id AND newer.supersedes_id=o.id) "
        "ORDER BY COALESCE(o.observed_start,o.reported_at),o.id", params).fetchall()
    episodes = conn.execute("SELECT * FROM tr_injury_episodes WHERE user_id=? ORDER BY "
                            "COALESCE(last_observed,created_at) DESC,id DESC", (user_id,)).fetchall()
    observations = [dict(r) for r in rows]
    for observation in observations:
        links = conn.execute("SELECT workout_id,link_basis FROM tr_injury_workout_links "
                             "WHERE observation_id=? AND user_id=? ORDER BY workout_id",
                             (observation["id"], user_id)).fetchall()
        observation["workout_links"] = [dict(link) for link in links]
    return {"episodes": [dict(r) for r in episodes], "observations": observations,
            "limitations": ["A missing symptom report is not evidence of no symptoms."]}


def _activities(db, user_id, start=None, end=None):
    conn = db.connect()
    columns = {r[1] for r in conn.execute("PRAGMA table_info(trainer_imported_workouts)").fetchall()}
    if not columns:
        return []
    when = "COALESCE(NULLIF(started_at_local,''),started_at)" if "started_at_local" in columns else "started_at"
    deleted = " AND COALESCE(strava_deleted_at,'')=''" if "strava_deleted_at" in columns else ""
    rows = conn.execute(f"SELECT * FROM trainer_imported_workouts WHERE user_id=?{deleted} ORDER BY {when}",
                        (user_id,)).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        began = _instant(item.get("started_at_local") or item.get("started_at"))
        if not began or (start and began < start) or (end and began > end):
            continue
        item["_start"] = began
        item["_end"] = began + timedelta(seconds=float(item.get("elapsed_time_seconds") or
                                                        item.get("moving_time_seconds") or 0))
        out.append(item)
    return out


def _activity_public(row):
    return {"activity_id": str(row.get("external_id") or row.get("id")), "source": row.get("source"),
            "sport": row.get("activity_type") or row.get("workout_category") or "unknown",
            "title": row.get("title") or "", "started_at": row["_start"].isoformat(),
            "duration_seconds": row.get("moving_time_seconds"), "distance_meters": row.get("distance_meters"),
            "intensity": row.get("suffer_score") or row.get("perceived_exertion"),
            "average_speed_mps": row.get("average_speed_mps"), "average_watts": row.get("average_watts"),
            "average_cadence": row.get("average_cadence"),
            "elevation_gain_meters": row.get("elevation_gain_meters")}


def timeline(db, user_id, start=None, end=None):
    start_at, end_at = _instant(start), _instant(end, end_of_day=True)
    events = []
    for row in history(db, user_id)["observations"]:
        at = _instant(row.get("observed_start") or row.get("reported_at"))
        if at and (not start_at or at >= start_at) and (not end_at or at <= end_at):
            events.append({"kind": "observation", "at": at.isoformat(), "evidence": row})
    for row in _activities(db, user_id, start_at, end_at):
        events.append({"kind": "activity", "at": row["_start"].isoformat(), "activity": _activity_public(row)})
    events.sort(key=lambda event: (event["at"], event["kind"]))
    return {"events": events, "limitations": ["Overlapping uncertain dates are not forced into an order.",
                                                 "No event in this timeline establishes causation."]}


def exposures(db, user_id, observation_id, windows=(24, 48, 72, 168)):
    observation = get(db, user_id, int(observation_id))
    if not observation:
        raise Invalid("That observation does not belong to this person.")
    cutoff = _instant(observation.get("observed_start") or observation.get("reported_at"))
    if not cutoff:
        raise Invalid("That observation has no usable observed or reported time.")
    widest = max(int(w) for w in windows)
    activities = _activities(db, user_id, cutoff - timedelta(hours=widest), cutoff)
    result = []
    for hours in windows:
        since = cutoff - timedelta(hours=int(hours))
        preceding, boundary = [], []
        for activity in activities:
            if activity["_start"] < cutoff < activity["_end"]:
                boundary.append(_activity_public(activity))
            elif activity["_end"] <= cutoff and activity["_start"] >= since:
                preceding.append(_activity_public(activity))
        by_sport = {}
        for activity in preceding:
            sport = activity["sport"]
            summary = by_sport.setdefault(sport, {"activity_count": 0, "duration_seconds": 0,
                                                   "distance_meters": 0})
            summary["activity_count"] += 1
            for field in ("duration_seconds", "distance_meters"):
                if activity[field] is not None:
                    summary[field] += activity[field]
        result.append({"hours": int(hours), "coverage": "partial",
                       "coverage_note": "Trainer can summarize imported activities, but cannot prove the log covers every activity.",
                       "by_sport": by_sport, "activities": preceding, "boundary_uncertain": boundary})
    return {"observation": observation, "cutoff": cutoff.isoformat(), "windows": result,
            "limitations": ["Windows contain only activities ending before the earliest possible observation time.",
                            "Temporal association is not evidence that an activity caused a symptom."]}


def _comparison_observations(db, user_id, episode_id=None):
    """Reviewed/current observations that can be placed in a descriptive trend group."""
    rows = history(db, user_id, episode_id)["observations"]
    return [row for row in rows if row.get("trend") in ("worsening", "improving", "unchanged")
            and (row.get("observed_start") or row.get("reported_at"))]


def _selected_window(db, user_id, observation_id, hours):
    result = exposures(db, user_id, observation_id, windows=(hours,))
    return result["windows"][0]


def correlations(db, user_id, episode_id=None, hours=72):
    """Compare preceding exposure by symptom trend without estimating causality.

    The deliberately named connector tool answers correlation questions, but this
    implementation only returns auditable descriptive evidence. Small or uneven
    groups never receive a coefficient or a significance-like score.
    """
    hours = int(hours)
    if hours not in (24, 48, 72, 168):
        raise Invalid("Comparison window must be 24, 48, 72 or 168 hours.")
    observations = _comparison_observations(db, user_id, episode_id)
    groups = {name: [] for name in ("worsening", "improving", "unchanged")}
    sport_names = set()
    for row in observations:
        window = _selected_window(db, user_id, row["id"], hours)
        sport_names.update(window["by_sport"])
        groups[row["trend"]].append({
            "observation_id": row["id"], "observed_start": row.get("observed_start"),
            "context": row.get("context"), "intervention": row.get("intervention_text") or None,
            "response": row.get("response_text") or None, "coverage": window["coverage"],
            "activities": window["activities"], "boundary_uncertain": window["boundary_uncertain"],
        })

    summaries = {}
    for trend, examples in groups.items():
        by_sport = {}
        for sport in sorted(sport_names):
            counts, durations, distances = [], [], []
            for example in examples:
                matching = [a for a in example["activities"] if a["sport"] == sport]
                counts.append(len(matching))
                durations.append(sum(a["duration_seconds"] for a in matching
                                     if a["duration_seconds"] is not None))
                distances.append(sum(a["distance_meters"] for a in matching
                                     if a["distance_meters"] is not None))
            if any(counts):
                by_sport[sport] = {
                    "observations_with_exposure": sum(1 for value in counts if value),
                    "activity_count": sum(counts), "duration_seconds": sum(durations),
                    "distance_meters": sum(distances),
                }
        summaries[trend] = {"observation_count": len(examples), "by_sport": by_sport,
                            "examples": examples}

    comparable = all(len(groups[name]) >= 2 for name in ("worsening", "improving"))
    worsening_sports = summaries["worsening"]["by_sport"]
    counterexamples = []
    for example in groups["improving"] + groups["unchanged"]:
        exposed = sorted({a["sport"] for a in example["activities"] if a["sport"] in worsening_sports})
        if exposed:
            counterexamples.append({"observation_id": example["observation_id"], "trend":
                                    next(row["trend"] for row in observations
                                         if row["id"] == example["observation_id"]),
                                    "shared_exposures": exposed})
    competing = sorted(sport_names) if len(sport_names) > 1 else []
    return {
        "window_hours": hours, "comparison": "descriptive_only",
        "sample_is_comparable": comparable, "groups": summaries,
        "counterexamples": counterexamples, "competing_exposures": competing,
        "interventions": [{"observation_id": row["id"], "trend": row["trend"],
                            "intervention": row.get("intervention_text"),
                            "response": row.get("response_text")}
                           for row in observations if row.get("intervention_text") or row.get("response_text")],
        "limitations": [
            "These are descriptive temporal comparisons, not a correlation coefficient or causal estimate.",
            "At least two worsening and two improving observations are required before groups are called comparable."
            if not comparable else "Comparable group counts do not remove confounding or establish causation.",
            "Imported activity coverage may be incomplete; silence is not evidence of no symptoms.",
        ],
    }


def patterns(db, user_id, episode_id=None, hours=72):
    """Return recurring descriptive groupings only when minimum evidence rules pass."""
    comparison = correlations(db, user_id, episode_id, hours)
    observations = _comparison_observations(db, user_id, episode_id)
    buckets = {}
    for row in observations:
        key = (row.get("body_location") or "unknown", row.get("laterality") or "unknown",
               row.get("symptom") or "unknown")
        buckets.setdefault(key, []).append(row)
    recurring = []
    for (location, laterality, symptom), rows in sorted(buckets.items()):
        episodes = {row["episode_id"] for row in rows if row.get("episode_id") is not None}
        if len(rows) < 3 or (episode_id is None and len(episodes) < 2):
            continue
        recurring.append({"body_location": location, "laterality": laterality, "symptom": symptom,
                          "observation_count": len(rows), "episode_count": len(episodes),
                          "supporting_observation_ids": [row["id"] for row in rows],
                          "trends": {trend: sum(1 for row in rows if row["trend"] == trend)
                                     for trend in ("worsening", "improving", "unchanged")}})
    return {"window_hours": int(hours), "patterns": recurring,
            "counterexamples": comparison["counterexamples"],
            "limitations": ["A pattern requires at least three observations and, across history, two episodes.",
                            "Patterns are descriptive recurrences, not diagnoses, predictions or causal claims.",
                            "Missing reports and incomplete activity coverage can change the picture."]}
