"""Recovery check-ins: Dieter asks after a hard run, or while an injury is active.

- A big effort: a run with reps or a tempo (two or more fast stretches other than strides), a race or hard run, or
  BIG_POINTS speed points. Strides alone don't count. (His runs, Dec 2026: 8 x 1K at threshold scored 191; 200s
  and the turkey trot 230 to 305; stride days 10 to 105.)
- When: as soon as an eligible run has been read (within BIG_WITHIN_DAYS of it), once per run. Easy runs stay quiet
  unless an injury episode is open or a symptom was reported in the last two weeks.
- How: a notification (core/notify) whose link opens Ask Dieter with Dieter's question already asked
  (?dieter_asks=...). He answers in his own words; the chat saves it with the trainer_save_recovery tool: his words,
  Dieter's short read (fresh / a bit tired / sore / hurting) and where it hurts if he said.

New, additive table: tr_recovery_checkins.
"""

import json
import time
from datetime import date, timedelta
from urllib.parse import quote

from . import clock, injuries, sessions, speed, sprint_load

BIG_POINTS = 150
BIG_WITHIN_DAYS = 2
ACTIVE_INJURY_DAYS = 14
READS = ("fresh", "a bit tired", "sore", "hurting")
LONG_KINDS = {"tempo", "hard run", "3K", "5K", "10K", "half", "marathon"}
SETTLE_MINUTES = 60  # wait this long after a session's last run before asking (Studio #184)

SCHEMA = """CREATE TABLE IF NOT EXISTS tr_recovery_checkins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    asked_at REAL,
    trigger TEXT DEFAULT '',
    run_ids TEXT DEFAULT '[]',
    question TEXT DEFAULT '',
    answered_at REAL,
    answer TEXT DEFAULT '',
    read TEXT DEFAULT '',
    sore_where TEXT DEFAULT '',
    closed_at REAL
)"""


class Invalid(ValueError):
    pass


def ensure(db):
    """The table, made once per database (a save on every page view would start a backup each time)."""
    conn = db.connect()
    if not getattr(db, "_recovery_ready", False):
        conn.execute(SCHEMA)
        db._commit()
        db._recovery_ready = True
    return conn


def is_big(run_efforts, points):
    """True for reps, a tempo, a race, or a lot of speed points; never for strides alone."""
    if points is not None and points >= BIG_POINTS:
        return True
    fast = [e for e in run_efforts if e.get("kind") != "stride"]
    return len(fast) >= 2 or any(e.get("kind") in LONG_KINDS for e in fast)


def _day_word(day, today):
    day = date.fromisoformat(str(day))
    if day == today:
        return "today's"
    if day == today - timedelta(days=1):
        return "yesterday's"
    return f"{day.strftime('%A')}'s"


def big_runs(db, user_id, today=None, races=None):
    """His big efforts from the last BIG_WITHIN_DAYS days, newest first: [{id, day, summary, points}]."""
    today = today or clock.today()
    since = today - timedelta(days=BIG_WITHIN_DAYS)
    out = []
    for run in speed.recent(db, user_id, limit=8, races=races):
        if date.fromisoformat(str(run["day"])) < since:
            continue
        if is_big(run.get("efforts") or [], run.get("points")):
            out.append(run)
    return out


def has_active_injury(db, user_id, today=None):
    """An open episode or a symptom report in the last two weeks keeps reflections useful."""
    today = today or clock.today()
    history = injuries.history(db, user_id)
    if any((episode.get("status") or "active") == "active" for episode in history["episodes"]):
        return True
    cutoff = today - timedelta(days=ACTIVE_INJURY_DAYS)
    for observation in history["observations"]:
        instant = injuries._instant(observation.get("observed_start") or observation.get("reported_at"))
        if instant and instant.date() >= cutoff:
            return True
    return False


def _asked_runs(conn, user_id):
    ids = set()
    for row in conn.execute("SELECT run_ids FROM tr_recovery_checkins WHERE user_id = ?", (user_id,)):
        ids.update(str(run_id) for run_id in json.loads(row["run_ids"] or "[]"))
    return ids


def _run_answers(db, user_id):
    """Reflections use local workout keys. Explicit injury links use run IDs."""
    conn = injuries.ensure(db)
    reflections = {}
    external = {}
    for row in conn.execute(
            "SELECT r.imported_workout_id, r.notes, r.rpe, w.external_id FROM trainer_run_reflections r "
            "LEFT JOIN trainer_imported_workouts w ON w.id=r.imported_workout_id AND w.user_id=r.user_id "
            "WHERE r.user_id=? ORDER BY r.updated_at, r.id", (user_id,)):
        answer = (row["notes"] or "").strip()
        if not answer and row["rpe"] is None:
            continue
        answer = answer or f"Feel {row['rpe']}/10"
        reflections[str(row["imported_workout_id"])] = answer
        if row["external_id"]:
            external[str(row["external_id"])] = answer
    for row in conn.execute(
            "SELECT l.workout_id, o.original_text FROM tr_injury_workout_links l "
            "JOIN tr_injury_observations o ON o.id=l.observation_id AND o.user_id=l.user_id "
            "WHERE l.user_id=? ORDER BY o.id DESC", (user_id,)):
        external.setdefault(str(row["workout_id"]), row["original_text"])
    return reflections, external


def _open(conn, user_id):
    return conn.execute("SELECT * FROM tr_recovery_checkins WHERE user_id = ? AND answered_at IS NULL "
                        "AND closed_at IS NULL ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()


def open_checkin(db, user_id):
    """The check-in still waiting for his answer, or None."""
    if not user_id:
        return None
    row = _open(ensure(db), user_id)
    return dict(row) if row else None


def ask_url(question):
    """Trainer, with Ask Dieter opening on Dieter's question (core/shell/dock.html reads dieter_asks)."""
    return "/apps/trainer?dieter_asks=" + quote(question)


def _checkins(conn, user_id):
    rows = conn.execute("SELECT * FROM tr_recovery_checkins WHERE user_id = ? ORDER BY id", (user_id,)).fetchall()
    return [dict(r, ids={str(i) for i in json.loads(r["run_ids"] or "[]")}) for r in rows]


def _question(session_runs, main, day, today, race):
    word = _day_word(day, today)
    if race:
        return f"How did {word} race feel? A one-line or voice note is enough."
    what = main["summary"] or "run"
    if len(session_runs) > 1:
        return (f"How did {word} session feel ({len(session_runs)} runs, the main one {what})? "
                "A one-line or voice note is enough.")
    return f"How did {word} {what} feel? A one-line or voice note is enough."


def _warning_runs(db, user_id, today):
    """Warning runs whose next-morning check-in is still timely, keyed by external id."""
    since = (today - timedelta(days=BIG_WITHIN_DAYS)).isoformat()
    return {str(row["external_id"]): row for row in sprint_load.rows(db, user_id, since=since)
            if row["recovery_warning"]}


def check(db, notify, user_id, today=None, now=None, races=None):
    """Post a check-in if one is due. Returns the new check-in's question, or None.

    Studio #184: one check-in per run and per session. Linked COROS and Strava copies are one run, and runs less
    than an hour apart on one day (a warm-up, a race, a cool-down) are one session, asked about once, after the
    last of them has been done for SETTLE_MINUTES. A piece that arrives later joins the session's check-in: his
    answer covers it, and an unanswered question is reworded in place, without a second push."""
    if not user_id:
        return None
    conn = ensure(db)
    today, now = today or clock.today(), now or time.time()
    recent = speed.recent(db, user_id, limit=8, races=races)
    active = has_active_injury(db, user_id, today)
    warnings = _warning_runs(db, user_id, today)
    ordinarily_eligible = recent if active else big_runs(db, user_id, today=today, races=races)
    eligible = ordinarily_eligible + [r for r in recent if str(r["id"]) in warnings and r not in ordinarily_eligible]
    alias = sessions.aliases(db, user_id)
    reflected, external = _run_answers(db, user_id)
    checkins = _checkins(conn, user_id)
    # An older prompt may outlive its run's eligibility for a new one.
    for item in checkins:
        if item["answered_at"] or item["closed_at"]:
            continue
        names = item["ids"].union(*(alias.get(i, set()) for i in item["ids"]))
        answer = next((external[i] for i in names if i in external), None)
        if answer:
            _answer_matching(db, notify, user_id, [item], answer, now)
    by_id = {str(r["id"]): r for r in recent}
    seen = set()
    for run in eligible:
        if date.fromisoformat(str(run["day"])) < today - timedelta(days=BIG_WITHIN_DAYS):
            continue
        session = sessions.session_of(db, user_id, run["day"], run["id"])
        if session:
            names = set().union(*(sessions.ids(r) for r in session))
            workouts = {str(r["id"]) for r in session}
        else:
            names = {str(run["id"])} | alias.get(str(run["id"]), set())
            workouts = {str(run["workout_id"])} if run.get("workout_id") else set()
        if names & seen:
            continue
        seen |= names
        touching = [c for c in checkins if c["ids"] & names]
        answered = [c for c in touching if c["answered_at"]]
        waiting = [c for c in touching if not c["answered_at"] and not c["closed_at"]]
        answer = next((reflected[i] for i in workouts if i in reflected), None)
        if not answer:
            answer = next((external[i] for i in names if i in external), None)
        if answer:
            if waiting:
                _answer_matching(db, notify, user_id, waiting, answer, now)
            continue
        asked = set().union(*(c["ids"] for c in touching)) if touching else set()
        members = [by_id[i] for i in names if i in by_id] or [run]
        main = max(members, key=lambda r: (is_big(r.get("efforts") or [], r.get("points")), r.get("points") or 0))
        warning = next((warnings[i] for i in names if i in warnings), None)
        if warning and date.fromisoformat(warning["day"]) >= today:
            continue  # a sprint-load warning asks the next morning, not just after the run
        race = sessions.is_race(session or [], [e.get("kind") for r in members for e in r.get("efforts") or []])
        if answered:  # his answer covers the whole session, pieces that came later included
            latest = answered[-1]
            if names - latest["ids"]:
                conn.execute("UPDATE tr_recovery_checkins SET run_ids = ? WHERE id = ?",
                             (json.dumps(sorted(latest["ids"] | names)), latest["id"]))
            for stray in waiting:  # a question about a piece of a session he already answered goes away
                conn.execute("UPDATE tr_recovery_checkins SET closed_at = ? WHERE id = ?", (now, stray["id"]))
                if notify is not None:
                    notify.done(user_id, f"recovery:{stray['id']}")
            db._commit()
            continue
        if waiting:  # still waiting for him: the same question grows to cover the new piece
            open_one = waiting[-1]
            if names - open_one["ids"]:
                question = _question(session or [run], main, run["day"], today, race)
                conn.execute("UPDATE tr_recovery_checkins SET run_ids = ?, question = ? WHERE id = ?",
                             (json.dumps(sorted(open_one["ids"] | names)), question, open_one["id"]))
                db._commit()
                if notify is not None:
                    notify.post(user_id, "trainer", f"recovery:{open_one['id']}", question, url=ask_url(question),
                                kind="recovery", body="Tap to answer Dieter")
            continue
        if names <= asked:  # asked before and set aside for a newer question
            continue
        ends = [r["end"] for r in session or [] if r["end"]]
        if ends and clock.local_at(now) - max(ends) < timedelta(minutes=SETTLE_MINUTES):
            continue  # another piece of this session may still come
        question = ("How are you feeling this morning after yesterday's run? A one-line or voice note is enough."
                    if warning and date.fromisoformat(warning["day"]) == today - timedelta(days=1)
                    else _question(session or [run], main, run["day"], today, race))
        trigger = "recovery_warning" if warning else ("active_injury" if active and not any(
            is_big(r.get("efforts") or [], r.get("points")) for r in members) else "big_effort")
        return _ask(db, conn, notify, user_id, trigger, sorted(names), question, now)
    return None


def _ask(db, conn, notify, user_id, trigger, run_ids, question, now):
    old = _open(conn, user_id)
    if old:  # a newer question replaces an unanswered older one
        conn.execute("UPDATE tr_recovery_checkins SET closed_at = ? WHERE id = ?", (now, old["id"]))
    cur = conn.execute("INSERT INTO tr_recovery_checkins (user_id, asked_at, trigger, run_ids, question) "
                       "VALUES (?, ?, ?, ?, ?)", (user_id, now, trigger, json.dumps(run_ids), question))
    db._commit()
    key = f"recovery:{cur.lastrowid}"
    if notify is not None:
        notify.post(user_id, "trainer", key, question, url=ask_url(question), kind="recovery", push=True,
                    body="Tap to answer Dieter")
        notify.done_kind(user_id, "recovery", keep_key=key)
    return question


def save(db, notify, user_id, answer, read="", where=""):
    """His answer, from the chat. Goes on the check-in waiting for him (or a new one when he brought it up)."""
    answer = " ".join(str(answer or "").split())[:1000]
    if not answer:
        raise Invalid("Say how he's feeling, in his words.")
    read = str(read or "").strip().lower()
    if read and read not in READS:
        raise Invalid("read is one of: " + ", ".join(READS) + ".")
    conn = ensure(db)
    now = time.time()
    row = _open(conn, user_id)
    if row and now - row["asked_at"] < 4 * 86400:
        checkin_id = row["id"]
        conn.execute("UPDATE tr_recovery_checkins SET answered_at = ?, answer = ?, read = ?, sore_where = ? "
                     "WHERE id = ?", (now, answer, read, " ".join(str(where or "").split())[:200], checkin_id))
    else:
        cur = conn.execute("INSERT INTO tr_recovery_checkins (user_id, asked_at, trigger, answered_at, answer, read, "
                           "sore_where) VALUES (?, ?, 'his own', ?, ?, ?, ?)",
                           (user_id, now, now, answer, read, " ".join(str(where or "").split())[:200]))
        checkin_id = cur.lastrowid
    db._commit()
    # Recovery stays the familiar check-in record. Symptom-bearing answers also
    # become first-class evidence; a repeat adapter call is harmless by source id.
    if read in ("sore", "hurting") or where:
        injuries.record_symptom_statement(
            db, user_id, answer, "recovery_checkin", str(checkin_id), reported_at=now,
            body_location=where, symptom=read if read in ("sore", "hurting") else "soreness",
            observed_precision="unknown", interpretation_status="needs_review",
            uncertainty="Observed time was not stated; normalized only from explicit words.")
    if notify is not None:
        notify.done(user_id, f"recovery:{checkin_id}")
    return checkin_id


def _answer_matching(db, notify, user_id, waiting, answer, now):
    answer = " ".join(str(answer).split())[:1000]
    for item in waiting:
        db.connect().execute("UPDATE tr_recovery_checkins SET answered_at=?, answer=? "
                             "WHERE id=? AND user_id=? AND answered_at IS NULL AND closed_at IS NULL",
                             (now, answer, item["id"], user_id))
        item["answered_at"] = now
        if notify is not None:
            notify.done(user_id, f"recovery:{item['id']}")
    db._commit()
    return waiting[-1]["id"]


def answer_open_for_runs(db, notify, user_id, run_ids, answer):
    """Settle matching prompts, including linked copies, without creating a new check-in."""
    conn = ensure(db)
    aliases = sessions.aliases(db, user_id)
    ids = {str(i) for i in run_ids}
    ids.update(set().union(*(aliases.get(i, set()) for i in ids)))
    waiting = [c for c in _checkins(conn, user_id)
               if not c["answered_at"] and not c["closed_at"] and c["ids"] & ids]
    if waiting:
        return _answer_matching(db, notify, user_id, waiting, answer, time.time())


def recent(db, user_id, limit=10):
    """His latest answered check-ins, newest first."""
    conn = ensure(db)
    rows = conn.execute("SELECT * FROM tr_recovery_checkins WHERE user_id = ? AND answered_at IS NOT NULL "
                        "ORDER BY answered_at DESC LIMIT ?", (user_id, limit)).fetchall()
    out = []
    for r in rows:
        when = date.fromtimestamp(r["answered_at"])
        out.append({"id": r["id"], "day": when.isoformat(), "label": f"{when.strftime('%a %b')} {when.day}",
                    "question": r["question"], "answer": r["answer"], "read": r["read"],
                    "where": r["sore_where"], "runs": json.loads(r["run_ids"] or "[]")})
    return out


def warning_outcomes(db, user_id):
    """Sprint-load warnings beside recorded next-morning outcomes; missing stays unknown."""
    checkins = _checkins(ensure(db), user_id)
    outcomes = []
    for row in sprint_load.rows(db, user_id):
        if not row.get("recovery_warning"):
            continue
        run_id = str(row["external_id"])
        run_day = date.fromisoformat(str(row["day"]))
        answer = next(
            (item for item in checkins
             if run_id in item["ids"] and item.get("answered_at")
             and clock.local_at(item["answered_at"]).date() == run_day + timedelta(days=1)),
            None,
        )
        outcomes.append({
            "day": run_day.isoformat(),
            "reason": row.get("warning_reason") or "Recovery warning",
            "outcome": (answer.get("read") or answer.get("answer") or "unknown") if answer else "unknown",
        })
    return list(reversed(outcomes))
