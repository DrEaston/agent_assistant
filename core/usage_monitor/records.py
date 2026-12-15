"""Allowance and provider records (Studio #216, step 3 of docs/build_system_redesign_plan.md).

An allowance is something that can run out (the Claude plan, the Claude Duet credit, the ChatGPT pool Codex uses).
A provider is a runner that does builds (Claude Code, Codex on the PC, Claude Duet) and the allowances it draws on.
They are data: one row each per person, seeded from today's settings the first time they are read. Nothing here
decides who builds yet; step 4 (#217) makes the scheduler read these rows. Until then, values the scheduler still
reads from its own settings (slots, reserves, pauses) are shown live from those settings.

Also here: the silent-meter alert. A usage meter (a reading source that sends automatically) that has sent no good
reading for SILENT_AFTER seconds posts one push to For you, which shows on Now; its next good reading clears it.
"""

import json
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("America/Phoenix")
SILENT_AFTER = 3 * 3600
HOUR = 3600
DAY = 24 * HOUR


def _stamp(year, month, day, hour=0, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=ZONE).timestamp()


# Seed values, Dec 13 2026 (Curtis). Freshness: how old a reading may be and still count, per period; these were in
# capabilities.py, which now reads them from here. stale_budget: builds allowed while the reading is stale.
SEED_ALLOWANCES = (
    {"key": "claude_duet_credit", "label": "Claude Duet credit", "provider": "anthropic", "unit": "dollars",
     "windows": [{"period": "weekly", "weekday": 1, "time": "13:00", "amount": 500}],
     "ends_at": _stamp(2027, 1, 9, 0, 59), "ends_kind": "ends", "ends_approximate": False,
     "reserve": {"value": 25, "unit": "dollars"}, "spend_order": 1,
     "sources": [{"provider": "anthropic", "source_kind": "connector_agent", "product": "claude_duet",
                  "meter": True}],
     "freshness": {"credits": DAY}, "stale_budget": 2, "typical_cost": None,
     "note": "$500 a week; Curtis: use it up before it ends."},
    {"key": "claude_plan", "label": "Claude plan", "provider": "anthropic", "unit": "percent",
     "windows": [{"period": "rolling", "hours": 5}, {"period": "weekly", "weekday": 1, "time": "13:00"}],
     "ends_at": None, "ends_kind": "", "ends_approximate": False,
     "reserve": {"setting": "claude_minimum_reserve", "value": 10, "unit": "percent"}, "spend_order": 2,
     "sources": [{"provider": "anthropic", "source_kind": "claude_oauth_usage", "product": "claude_code",
                  "meter": True},
                 {"provider": "anthropic", "source_kind": "claude_statusline", "product": "claude_code",
                  "meter": False}],
     "freshness": {"rolling": 2 * HOUR, "daily": 2 * HOUR, "weekly": 2 * HOUR, "monthly": DAY, "credits": DAY},
     "stale_budget": 1, "typical_cost": None, "note": "Shared by Claude chat and Claude Code."},
    {"key": "chatgpt_pool", "label": "ChatGPT pool (Codex)", "provider": "openai", "unit": "percent",
     "windows": [{"period": "rolling", "hours": 5}, {"period": "weekly", "weekday": 4, "time": "21:00"}],
     "ends_at": _stamp(2027, 1, 9), "ends_kind": "tier_change", "ends_approximate": True,
     "reserve": {"setting": "codex_minimum_reserve", "value": 15, "unit": "percent"}, "spend_order": 3,
     "sources": [{"provider": "openai", "source_kind": "codex_session_log", "product": "shared_agent_pool",
                  "meter": True}],
     "freshness": {"rolling": 6 * HOUR, "weekly": DAY, "credits": DAY}, "stale_budget": 1, "typical_cost": None,
     "note": "Drops a tier about Jan 9, 2027 (Curtis, Dec 13)."},
)

SEED_PROVIDERS = (
    {"key": "claude", "label": "Claude Code", "gets_work": "dispatched",
     "capabilities": ["dieter_repo", "dieter_connector"], "slots": 1, "slots_setting": "",
     "wake_seconds": 0, "draws_on": ["claude_plan"], "active_from": None, "active_until": None, "switch": "on"},
    {"key": "codex", "label": "Codex on the PC", "gets_work": "claims",
     "capabilities": ["dieter_repo", "pc_repo", "local_files"], "slots": 1,
     "slots_setting": "codex_slots_per_machine", "wake_seconds": 60, "draws_on": ["chatgpt_pool"],
     "active_from": None, "active_until": None, "switch": "on"},
    {"key": "claude_duet", "label": "Claude Duet", "gets_work": "claims",
     "capabilities": ["dieter_repo", "dieter_connector"], "slots": 1, "slots_setting": "",
     "wake_seconds": HOUR, "draws_on": ["claude_duet_credit"], "active_from": None,
     "active_until": _stamp(2027, 1, 9, 0, 59), "switch": "on",
     "note": "What it draws on after Jan 9 is Curtis's open decision."},
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_allowances (
    user_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    label TEXT NOT NULL,
    provider TEXT NOT NULL,
    unit TEXT NOT NULL,
    record TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY(user_id, key)
);
CREATE TABLE IF NOT EXISTS usage_providers (
    user_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    label TEXT NOT NULL,
    record TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY(user_id, key)
);
CREATE TABLE IF NOT EXISTS usage_meter_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    silent_since REAL NOT NULL,
    alerted_at REAL NOT NULL,
    cleared_at REAL,
    notify_key TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_meter_alerts_open
    ON usage_meter_alerts (user_id, provider, source_kind, cleared_at);
"""


def freshness_for(provider):
    """Freshness limits per period for one provider, from the seeded allowances (the tightest when two share it)."""
    limits = {}
    for allowance in SEED_ALLOWANCES:
        if allowance["provider"] != provider:
            continue
        for period, seconds in allowance["freshness"].items():
            limits[period] = min(seconds, limits.get(period, seconds))
    return limits


def next_weekly(weekday, at, now):
    """The next weekday at HH:MM, Phoenix time, after now."""
    hour, minute = (int(part) for part in at.split(":"))
    current = datetime.fromtimestamp(now, ZONE)
    moment = current.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(
        days=(weekday - current.weekday()) % 7)
    if moment.timestamp() <= now:
        moment += timedelta(days=7)
    return moment.timestamp()


class UsageRecords:
    def __init__(self, db, clock=time.time):
        self.db, self.clock, self._ready = db, clock, False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            self.db._commit()
            self._ready = True
        return conn

    def _seed(self, user_id):
        conn, now = self._conn(), self.clock()
        for item in SEED_ALLOWANCES:
            conn.execute("INSERT OR IGNORE INTO usage_allowances (user_id,key,label,provider,unit,record,updated_at) "
                         "VALUES (?,?,?,?,?,?,?)", [user_id, item["key"], item["label"], item["provider"],
                                                    item["unit"], json.dumps(item, sort_keys=True), now])
        for item in SEED_PROVIDERS:
            conn.execute("INSERT OR IGNORE INTO usage_providers (user_id,key,label,record,updated_at) "
                         "VALUES (?,?,?,?,?)", [user_id, item["key"], item["label"], json.dumps(item, sort_keys=True),
                                                now])
        self.db._commit()

    def allowances(self, user_id):
        """Every allowance, in spend order (expiring credit first)."""
        user_id = int(user_id)
        self._seed(user_id)
        rows = self._conn().execute("SELECT record FROM usage_allowances WHERE user_id=?", [user_id]).fetchall()
        return sorted((json.loads(row["record"]) for row in rows), key=lambda r: (r.get("spend_order", 99), r["key"]))

    def providers(self, user_id):
        user_id = int(user_id)
        self._seed(user_id)
        rows = self._conn().execute("SELECT record FROM usage_providers WHERE user_id=?", [user_id]).fetchall()
        order = {item["key"]: i for i, item in enumerate(SEED_PROVIDERS)}
        return sorted((json.loads(row["record"]) for row in rows), key=lambda r: (order.get(r["key"], 99), r["key"]))

    # --- What Usage and Now show ---

    def view(self, user_id, builds=None, monitor=None):
        """Allowances and providers with their next reset, end date, reserve and switch, as today's code runs them.
        builds (core.chat.builds.Builds) supplies the settings the scheduler still reads itself; monitor supplies
        the latest readings' reset times. Either may be missing: the seeded values show instead."""
        now = self.clock()
        live = _live(builds, user_id)
        latest = _latest_resets(monitor, user_id)
        allowances = []
        for item in self.allowances(user_id):
            resets = []
            for window in item.get("windows", []):
                if window.get("weekday") is not None:
                    at = latest.get((item["key"], window["period"])) or next_weekly(window["weekday"], window["time"],
                                                                                   now)
                    resets.append({"period": window["period"], "at": at, "label": _label(at)})
                elif window.get("hours"):
                    at = latest.get((item["key"], window["period"]))
                    resets.append({"period": window["period"], "at": at,
                                   "label": _label(at) if at else f"every {window['hours']} hours"})
            reserve = dict(item.get("reserve") or {})
            if reserve.get("setting") and reserve["setting"] in live:
                reserve["value"] = live[reserve["setting"]]
            typical = item.get("typical_cost")
            if typical is None and item["key"] == "claude_plan":
                typical = live.get("claude_typical_build")
            allowances.append(dict(item, resets=resets, reserve=reserve, typical_cost=typical,
                                   ends_label=_day(item["ends_at"]) if item.get("ends_at") else ""))
        providers = []
        for item in self.providers(user_id):
            state = dict(item)
            switch, reason = item.get("switch", "on"), ""
            if switch == "on":
                paused = live.get(f"{item['key']}_paused_until") or 0
                if paused > now:
                    switch, reason = "paused", f"until {_label(paused)}"
                elif item.get("active_until") and item["active_until"] <= now:
                    switch, reason = "off", "its active dates have ended"
                elif item["key"] == "claude_duet" and live.get("duet_available") is False:
                    switch, reason = "paused", "no fresh Duet credit reading"
                elif item["key"] == "codex" and live.get("codex_alive") is False:
                    switch, reason = "paused", "no PC has checked in lately"
            if item.get("slots_setting") and item["slots_setting"] in live:
                state["slots"] = live[item["slots_setting"]]
            state.update(switch=switch, switch_reason=reason,
                         active_from_label=_day(item["active_from"]) if item.get("active_from") else "",
                         active_until_label=_day(item["active_until"]) if item.get("active_until") else "",
                         wake_label=_wake(item.get("wake_seconds") or 0))
            providers.append(state)
        return {"allowances": allowances, "providers": providers, "silent": self.open_alerts(user_id),
                "efficiency": self._efficiency(user_id, builds)}

    def _efficiency(self, user_id, builds):
        """A small, honest seven-day outcome view grouped by the allowance that paid for the run.

        This is descriptive only: it does not change admission or ranking. Builds know their runner, but Dieter
        does not yet record allowance debits per build, historical free-slot samples, or reviews done outside the
        merge gate. Those gaps are kept visible instead of turning estimates into precise-looking measurements.
        """
        if builds is None:
            return None
        now = self.clock()
        since = now - 7 * DAY
        try:
            runs = builds.timeline(int(user_id), since=since, now=now)["builds"]
        except Exception:
            return None
        groups = {item["key"]: {"key": item["key"], "label": item["label"], "runs": 0,
                                 "productive": 0, "failures": 0, "retries": 0, "reviews": 0,
                                 "idle_slots": None}
                  for item in self.allowances(user_id)}
        allowance_for = {"claude_code": "claude_plan", "claude_duet": "claude_duet_credit",
                         "codex": "chatgpt_pool"}
        seen = set()
        prs = {}
        for run in runs:
            key = allowance_for.get(run.get("builder"))
            if key not in groups:
                continue
            row = groups[key]
            row["runs"] += 1
            outcome = run.get("outcome")
            row["productive"] += outcome in {"shipped", "checked"}
            row["failures"] += outcome == "failed"
            identity = (("report", run["report_id"]) if run.get("report_id") else
                        ("project", run["project_id"]) if run.get("project_id") else
                        ("chat", run.get("chat_id")))
            identity = (key, identity)
            if identity in seen:
                row["retries"] += 1
            seen.add(identity)
            if run.get("pull_request"):
                prs[int(run["pull_request"])] = key
        try:
            placeholders = ",".join("?" for _ in prs)
            if placeholders and self._conn().execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='dieter_pr_reviews'").fetchone():
                for review in self._conn().execute(
                        f"SELECT pr, COUNT(*) AS total FROM dieter_pr_reviews WHERE pr IN ({placeholders}) "
                        "AND created_at>=? GROUP BY pr", [*prs, since]).fetchall():
                    group = groups[prs[int(review["pr"])]]
                    group["reviews"] += int(review["total"])
        except Exception:
            pass
        try:
            groups["chatgpt_pool"]["idle_slots"] = len(builds.codex_free_slots(int(user_id)))
        except Exception:
            pass
        for row in groups.values():
            row["outcome_note"] = "Medium confidence: runner and outcome are recorded; allowance use is inferred."
            row["retry_note"] = "Retries count repeat work started during this seven-day window."
            row["review_note"] = "Merge-gate reviews only; informal reviews are not recorded here."
            row["idle_note"] = ("Current eligible free Codex slots; historical idle capacity is not recorded."
                                if row["key"] == "chatgpt_pool" else
                                "Historical eligible idle capacity is not recorded for this runner yet.")
        return {"period": "Last 7 days", "allowances": list(groups.values())}

    # --- Silent meters ---

    def meters(self, user_id):
        """(provider, source_kind, allowance label) for every source marked as an automatic meter."""
        seen = []
        for allowance in self.allowances(user_id):
            for source in allowance.get("sources", []):
                key = (source["provider"], source["source_kind"], allowance["label"])
                if source.get("meter") and key not in seen:
                    seen.append(key)
        return seen

    def _meter_started_at(self, user_id, provider, source_kind):
        """When this expected meter became active, used as the grace-period start for a first reading."""
        self._seed(int(user_id))
        rows = self._conn().execute(
            "SELECT record,updated_at FROM usage_allowances WHERE user_id=? ORDER BY updated_at", [int(user_id)]
        ).fetchall()
        for row in rows:
            allowance = json.loads(row["record"])
            if any(source.get("meter") and source.get("provider") == provider
                   and source.get("source_kind") == source_kind for source in allowance.get("sources", [])):
                return float(row["updated_at"])
        return self.clock()

    def check_silent_meters(self, user_id, notifier=None):
        """Run hourly. A meter with no good reading for SILENT_AFTER posts one push (For you, so it shows on Now);
        a meter that has reported again clears its alert. A meter that attempts but never succeeds gets the same
        grace period from its allowance's activation, then reports that its first reading is still missing."""
        user_id, now = int(user_id), self.clock()
        conn = self._conn()
        posted, cleared = [], []
        for provider, source_kind, label in self.meters(user_id):
            try:
                row = conn.execute("SELECT last_success,last_attempt,unavailable_reason FROM usage_sources "
                                   "WHERE user_id=? AND provider=? AND source_kind=?",
                                   [user_id, provider, source_kind]).fetchone()
            except Exception:  # usage_sources is made by the monitor on its first reading
                row = None
            if not row or (not row["last_success"] and not row["last_attempt"]):
                continue
            alert = self._open_alert(user_id, provider, source_kind)
            first_missing = not row["last_success"]
            silent_since = (self._meter_started_at(user_id, provider, source_kind) if first_missing
                            else float(row["last_success"]))
            silent = now - silent_since >= SILENT_AFTER
            if silent and not alert:
                notifier = self._notifier(notifier)
                key = f"usage-silent:{provider}:{source_kind}:{int(silent_since)}"
                if first_missing:
                    body = f"The {label} meter has attempted to check in but has not sent its first reading."
                else:
                    body = (f"The {label} meter last sent a reading {_ago(now - silent_since)} ago"
                            f" ({_label(silent_since)}).")
                if row["unavailable_reason"]:
                    body += f" Last try: {row['unavailable_reason'][:160]}"
                notifier.post(user_id, "assistant", key, f"{label} meter has gone quiet",
                              url="/apps/assistant/usage", body=body, kind="usage_silent", push=True)
                conn.execute("INSERT INTO usage_meter_alerts (user_id,provider,source_kind,silent_since,alerted_at,"
                             "notify_key) VALUES (?,?,?,?,?,?)",
                             [user_id, provider, source_kind, silent_since, now, key])
                posted.append(key)
            elif alert and not silent:
                cleared.append(self._clear(user_id, alert, notifier, now))
        self.db._commit()
        return {"posted": posted, "cleared": cleared}

    def reading_arrived(self, user_id, provider, source_kind, notifier=None):
        """A good reading came in: clear that meter's alert straight away rather than at the next hourly check."""
        alert = self._open_alert(int(user_id), provider, source_kind)
        if alert:
            self._clear(int(user_id), alert, notifier, self.clock())
            self.db._commit()

    def open_alerts(self, user_id):
        rows = self._conn().execute("SELECT * FROM usage_meter_alerts WHERE user_id=? AND cleared_at IS NULL "
                                    "ORDER BY silent_since", [int(user_id)]).fetchall()
        labels = {(p, s): label for p, s, label in self.meters(user_id)}
        now = self.clock()
        return [dict(row, label=labels.get((row["provider"], row["source_kind"]), row["source_kind"]),
                     since_label=_label(row["silent_since"]), quiet_for=_ago(now - row["silent_since"]))
                for row in rows]

    def _open_alert(self, user_id, provider, source_kind):
        row = self._conn().execute("SELECT * FROM usage_meter_alerts WHERE user_id=? AND provider=? AND "
                                   "source_kind=? AND cleared_at IS NULL ORDER BY id DESC LIMIT 1",
                                   [user_id, provider, source_kind]).fetchone()
        return dict(row) if row else None

    def _notifier(self, notifier):
        """The notification list to post to and clear. A caller with none (the connector's usage reading, a script)
        still reaches Dieter's own list, so the alert row and its "meter has gone quiet" item never part ways
        (ChatGPT's review of PR #526: the row cleared and the notification stayed)."""
        if notifier is not None:
            return notifier
        from core.notify.store import NotifyStore
        return NotifyStore(self.db)

    def _clear(self, user_id, alert, notifier, now):
        self._conn().execute("UPDATE usage_meter_alerts SET cleared_at=? WHERE id=?", [now, alert["id"]])
        self._notifier(notifier).done(user_id, alert["notify_key"])
        return alert["notify_key"]


def _live(builds, user_id):
    """Settings today's scheduler reads itself. Each one is optional: a missing one leaves the seeded value."""
    live = {}
    if builds is None:
        return live
    for name, call in (("claude_minimum_reserve", lambda: builds.claude_minimum_reserve(user_id)),
                       ("codex_minimum_reserve", lambda: builds.codex_minimum_reserve(user_id)),
                       ("codex_slots_per_machine", lambda: builds.codex_slots_setting(user_id)),
                       ("claude_paused_until", lambda: builds.paused_until(user_id)),
                       ("codex_paused_until", lambda: builds.codex_paused_until(user_id)),
                       ("codex_alive", lambda: bool(builds.codex_alive(user_id))),
                       ("duet_available", lambda: bool(builds.duet_available(user_id))),
                       ("claude_typical_build", lambda: builds.claude_capacity(user_id).get("typical_build"))):
        try:
            live[name] = call()
        except Exception:
            pass
    return live


def _latest_resets(monitor, user_id):
    """(allowance key, period) -> the reset time a current reading reports, when it is in the future."""
    found = {}
    if monitor is None:
        return found
    for provider in ("anthropic", "openai"):
        try:
            rows = monitor.current(user_id, provider)
        except Exception:
            continue
        for row in rows:
            if row.get("freshness") != "current":
                continue
            if row["product"] == "claude_duet":
                key = "claude_duet_credit"
                at = row.get("weekly_reset_at")
                period = "weekly"
            else:
                key = "claude_plan" if provider == "anthropic" else "chatgpt_pool"
                at, period = row.get("reset_at"), row["period_kind"]
            if at and at > monitor.clock() and (key, period) not in found:
                found[(key, period)] = at
    return found


def _label(value):
    if not value:
        return ""
    moment = datetime.fromtimestamp(float(value), ZONE)
    return f"{moment.strftime('%a %b')} {moment.day}, {moment.strftime('%I:%M %p').lstrip('0')}"


def _day(value):
    moment = datetime.fromtimestamp(float(value), ZONE)
    return f"{moment.strftime('%b')} {moment.day}, {moment.year}"


def _ago(seconds):
    seconds = max(0, int(seconds))
    if seconds < 2 * HOUR:
        return f"{seconds // 60} min"
    if seconds < 2 * DAY:
        return f"{seconds // HOUR} hours"
    return f"{seconds // DAY} days"


def _wake(seconds):
    if not seconds:
        return "starts when work is sent"
    if seconds < HOUR:
        return f"checks every {seconds // 60 or 1} min"
    return f"checks every {seconds // HOUR} hour" + ("s" if seconds >= 2 * HOUR else "")
