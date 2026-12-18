"""The live audit checklist (Studio #216, Curtis Dec 13: "Yes, add both").

Dieter runs it itself, hourly beside the health checks, so it keeps working when no agent has usage left. Each check
reads live data and returns findings: plain lines for Now. A run is stored so Now shows the latest one; nothing here
changes who builds or opens reports. Quiet usage meters also push (core/usage_monitor/records.py); the rest only
show on Now.
"""

import json
import time

HOUR = 3600
REPEAT_WINDOW = 6 * HOUR
REPEAT_LIMIT = 3            # builds of one report or project in REPEAT_WINDOW without a new pull request
WAITING_AFTER = 30 * 60     # queued this long while a runner sits idle
DUET_WAITING_AFTER = 65 * 60  # Duet claims when it wakes, once an hour: only longer than that is idle
# How long an escalation may stay open before it shows, by severity, until #220 gives each agent its own window.
ESCALATION_WINDOW = {"urgent": HOUR, "high": 4 * HOUR, "medium": 24 * HOUR, "low": 72 * HOUR}
ESCALATION_OPEN = ("detected", "owner_named", "acknowledged", "recovering", "blocked")
KEEP_RUNS = 48

SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_audit_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    ran_at REAL NOT NULL,
    findings TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS studio_audit_runs_latest ON studio_audit_runs (user_id, ran_at DESC);
"""

def _conn(db):
    """Made on first use, after the live database is restored (it runs hourly and on Now: cheap enough to repeat)."""
    conn = db.connect()
    conn.executescript(SCHEMA)
    return conn


def _finding(check, text, tone="warn"):
    return {"check": check, "text": text, "tone": tone}


def _label(value):
    from core.usage_monitor.records import _label as label
    return label(value)


# --- The checks. Each takes (db, user_id, now) and returns a list of findings. ---

def spend_pace(db, user_id, now, monitor=None, records=None):
    """Each allowance against its reset or end: on pace to run out before it resets, or (for credit that expires)
    on pace to leave most of the week unused."""
    from core.usage_monitor import UsageMonitor, UsageRecords

    monitor = monitor or UsageMonitor(db, clock=lambda: now)
    records = records or UsageRecords(db, clock=lambda: now)
    found = []
    labels = {"anthropic": "Claude plan", "openai": "ChatGPT pool (Codex)"}
    for provider in ("anthropic", "openai"):
        for row in monitor.current(user_id, provider):
            if row.get("freshness") != "current" or row["usage_kind"] != "allowance":
                continue
            projection, reset = row.get("projection"), row.get("reset_at")
            if projection and reset and projection["exhaustion_at"] < reset:
                period = "5-hour" if row["period_kind"] == "rolling" else row["period_kind"]
                found.append(_finding("spend_pace", f"{labels[provider]} {period}: on pace to run out about "
                                      f"{_label(projection['exhaustion_at'])}, before it resets {_label(reset)}."))
    duet = {a["key"]: a for a in records.allowances(user_id)}.get("claude_duet_credit")
    rows = [r for r in monitor.history(user_id, "anthropic", limit=50)
            if r["product"] == "claude_duet" and r["usage_kind"] == "credit_spend" and r["spend_amount"] is not None]
    week_start = (rows[0].get("weekly_reset_at") or 0) - 7 * 24 * HOUR if rows else 0
    rows = [r for r in rows if r["observed_at"] >= week_start]
    if duet and len(rows) >= 2 and rows[0]["freshness"] == "current":
        newest, older = rows[0], rows[-1]
        weekly = next((w for w in duet["windows"] if w.get("amount")), None)
        reset = newest.get("weekly_reset_at")
        span = newest["observed_at"] - older["observed_at"]
        if weekly and reset and reset > now and span > HOUR and newest["spend_amount"] >= older["spend_amount"]:
            rate = (newest["spend_amount"] - older["spend_amount"]) / span
            projected = newest["spend_amount"] + rate * (reset - newest["observed_at"])
            if projected > weekly["amount"]:
                found.append(_finding("spend_pace", f"Claude Duet credit: on pace to use this week's "
                                      f"${weekly['amount']:g} before it resets {_label(reset)}."))
            elif projected < weekly["amount"] / 2:
                found.append(_finding("spend_pace", f"Claude Duet credit: on pace to use about ${projected:.0f} of "
                                      f"${weekly['amount']:g} before it resets {_label(reset)}; the rest is lost.",
                                      "info"))
    return found


def quiet_meters(db, user_id, now, records=None):
    from core.usage_monitor import UsageRecords

    records = records or UsageRecords(db, clock=lambda: now)
    return [_finding("quiet_meter", f"{a['label']} meter: no reading for {a['quiet_for']} (last {a['since_label']}).")
            for a in records.open_alerts(user_id)]


def repeat_builds(db, user_id, now):
    """One report or project started more than REPEAT_LIMIT times in REPEAT_WINDOW, on any lane, with no new pull
    request among those builds."""
    rows = db.connect().execute(
        "SELECT report_id, project_id, count(*) AS n, count(DISTINCT pull_request) AS prs, "
        "group_concat(DISTINCT builder_lane) AS lanes FROM dieter_chat_builds "
        "WHERE user_id=? AND created_at>=? AND status!='queued' "
        "AND (report_id IS NOT NULL OR project_id IS NOT NULL) GROUP BY report_id, project_id HAVING count(*)>?",
        (user_id, now - REPEAT_WINDOW, REPEAT_LIMIT)).fetchall()
    found = []
    for row in rows:
        if row["prs"] >= row["n"]:
            continue  # each build made its own pull request: progress, not a loop
        what = f"Report #{row['report_id']}" if row["report_id"] is not None else f"Project #{row['project_id']}"
        lanes = ", ".join(sorted(x for x in (row["lanes"] or "").split(",") if x)) or "unknown lane"
        found.append(_finding("repeat_builds", f"{what} started {row['n']} times in 6 hours ({lanes})."))
    return found


def old_escalations(db, user_id, now):
    try:
        rows = db.connect().execute(
            "SELECT id, title, severity, status, owner_role, updated_at FROM coord_messages "
            f"WHERE user_id=? AND kind='escalation' AND status IN ({','.join('?' * len(ESCALATION_OPEN))})",
            (user_id, *ESCALATION_OPEN)).fetchall()
    except Exception:  # coordination tables are made on their first use
        return []
    found = []
    for row in rows:
        window = ESCALATION_WINDOW.get(row["severity"] or "medium", ESCALATION_WINDOW["medium"])
        if now - float(row["updated_at"] or now) > window:
            owner = row["owner_role"] or "no owner"
            found.append(_finding("old_escalations", f"Escalation {row['id']} ({row['severity']}, {row['status']}, "
                                  f"{owner}) unchanged for {int((now - row['updated_at']) // HOUR)} hours: "
                                  f"{row['title'][:80]}"))
    return found


def _duet_could_take(builds, build):
    from core.chat import lanes

    return (build.get("builder_lane") == lanes.CLAUDE_DUET and builds._report_may_start(build, lanes.CLAUDE_DUET)
            and builds.can_run(build, lanes.CLAUDE_DUET))


def idle_runners(db, user_id, now, builds=None):
    """Builds queued over WAITING_AFTER that a runner with room could take. Codex counts the slots a check-in could fill
    now (a second slot too), each judged on its own capabilities; a paused Codex has none. Only work that slot's
    reservation would accept counts, by the scheduler's own test (builds.codex_may_take).
    Duet wakes hourly, so its own queued work counts once it has waited past DUET_WAITING_AFTER."""
    if builds is None:
        return []  # the hourly tick passes the scheduler; without it there is nothing to judge eligibility by
    conn = db.connect()
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM dieter_chat_builds WHERE user_id=? AND status='queued' AND created_at<=? ORDER BY rank, id",
        (user_id, now - WAITING_AFTER)).fetchall()]
    if not rows:
        return []
    going = builds.running(user_id)
    rows = [b for b in rows if not builds._blocked(b, going)]
    found = []
    # The scheduler's own read-only tests (ChatGPT's reviews of PRs #526 and #531): only slots a check-in could fill
    # now, each judged on its own capabilities, and only builds that slot's reservation would accept.
    slots = builds.codex_free_slots(user_id)
    if slots:
        waiting = [b for b in rows if any(builds.codex_may_take(b, user_id, caps, going) for _, _, caps in slots)]
        if waiting:
            free = sum(1 for _, _, caps in slots if any(builds.codex_may_take(b, user_id, caps, going) for b in waiting))
            found.append(_finding("idle_runners", f"{_builds(len(waiting))} Codex could take queued over 30 min "
                                  f"while Codex has {free} free slot{'s' if free != 1 else ''}."))
    try:
        duet_ok = bool(builds.duet_available(user_id))
    except Exception:
        duet_ok = False
    duet_busy = conn.execute("SELECT count(*) FROM dieter_chat_builds WHERE user_id=? AND builder_lane="
                             "'claude_duet' AND status IN ('starting','working')", (user_id,)).fetchone()[0]
    if duet_ok and not duet_busy:
        waiting = [b for b in rows if b["created_at"] <= now - DUET_WAITING_AFTER and _duet_could_take(builds, b)]
        if waiting:
            found.append(_finding("idle_runners", f"{_builds(len(waiting))} for Claude Duet queued over "
                                  f"{DUET_WAITING_AFTER // 60} min while Claude Duet is idle."))
    return found


STALE_WORKER_MINUTES = 15  # setting runner_stale_minutes changes it (Studio #217)


def stale_worker(db, user_id, now, builds=None):
    """Studio #217 (the Dec 15 laptop outage): the Codex worker has stopped checking in while builds wait on its lane.
    Says how long it has been quiet, how many builds wait, and how many another runner could take: the Duet spill and
    the Claude drain move those once their report's lane isn't one Curtis chose. A paused Codex isn't silent."""
    if builds is None:
        return []
    from core.chat import lanes
    try:
        minutes = max(1, int(float(builds.setting(user_id, "runner_stale_minutes", "") or STALE_WORKER_MINUTES)))
    except ValueError:
        minutes = STALE_WORKER_MINUTES
    seen = float((builds.codex_status(user_id) or {}).get("last_checkin") or 0)
    if not seen or now - seen < minutes * 60 or builds.codex_paused_until(user_id):
        return []
    rows = [dict(r) for r in db.connect().execute(
        "SELECT * FROM dieter_chat_builds WHERE user_id=? AND status='queued' AND builder_lane=? ORDER BY rank, id",
        (user_id, lanes.CODEX)).fetchall()]
    if not rows:
        return []
    movable = 0
    for b in rows:
        if builds.pinned_lane(b.get("report_id")) == lanes.CODEX:
            continue
        try:
            if any(builds.can_run(b, runner, user_id) for runner in (lanes.CLAUDE_DUET, lanes.CLAUDE)):
                movable += 1
        except Exception:
            continue
    quiet = int((now - seen) // 60)
    text = (f"The Codex worker hasn't checked in for {quiet} min, and {_builds(len(rows))} wait on its lane.")
    if movable:
        text += f" {movable} of them can go to another runner."
    else:
        text += " None of them can go to another runner, so they wait for the laptop."
    return [_finding("stale_worker", text)]


def _builds(n):
    return f"{n} build{'s' if n != 1 else ''}"


CHECKS = (
    ("spend_pace", "Spend pace", spend_pace),
    ("quiet_meter", "Usage meters", quiet_meters),
    ("repeat_builds", "Repeat builds", repeat_builds),
    ("old_escalations", "Escalations", old_escalations),
    ("idle_runners", "Idle runners", idle_runners),
    ("stale_worker", "Silent workers", stale_worker),
)


def run(db, user_id, now=None, builds=None):
    """Run every check, store the run and return it. One check failing shows as its own line, never stops the rest."""
    now = time.time() if now is None else now
    user_id = int(user_id)
    findings = []
    for key, name, check in CHECKS:
        try:
            if check in (idle_runners, stale_worker):
                findings += check(db, user_id, now, builds=builds)
            else:
                findings += check(db, user_id, now)
        except Exception as exc:
            findings.append(_finding(key, f"{name} check could not run ({type(exc).__name__}).", "info"))
    conn = _conn(db)
    conn.execute("INSERT INTO studio_audit_runs (user_id, ran_at, findings) VALUES (?,?,?)",
                 (user_id, now, json.dumps(findings)))
    conn.execute("DELETE FROM studio_audit_runs WHERE user_id=? AND id NOT IN (SELECT id FROM studio_audit_runs "
                 "WHERE user_id=? ORDER BY ran_at DESC, id DESC LIMIT ?)", (user_id, user_id, KEEP_RUNS))
    db._commit()
    return {"ran_at": now, "ran_label": _label(now), "findings": findings,
            "checks": [name for _, name, _ in CHECKS]}


def latest(db, user_id):
    row = _conn(db).execute("SELECT ran_at, findings FROM studio_audit_runs WHERE user_id=? "
                            "ORDER BY ran_at DESC, id DESC LIMIT 1", (int(user_id),)).fetchone()
    if not row:
        return None
    return {"ran_at": row["ran_at"], "ran_label": _label(row["ran_at"]), "findings": json.loads(row["findings"]),
            "checks": [name for _, name, _ in CHECKS]}
