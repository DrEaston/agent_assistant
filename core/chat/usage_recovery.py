"""Immediate recovery of usage-blocked runners (Studio #245).

Two things live here, both built on the records (#216), the scheduler policy (#217) and the shared runner path (#218):

* ``diagnose``: read-only. For each runner, the allowance windows that apply, where each reading came from, how old it
  is, when it resets, the reserve, configured versus actual capacity, and the exact reason the runner is blocked.
* a small control-plane command queue for "read the provider's usage now". A command is a row, never a build: no model
  call, no spend. The PC worker (or any provider adapter) claims it, runs its own usage collector, and says how it went.
  Dieter only calls a refresh *succeeded* when a real new reading from that provider's sources arrived after the
  command was accepted, so a made-up number, or a collector that found nothing, never unblocks a lane.

Nothing here changes a limit, a reserve or an allowance, restarts a running build, or bypasses admission, file claims,
leases or approvals: after a verified refresh the scheduler is only asked to look again with the ordinary rules.
"""

import json
import time
import uuid

OPEN_STATES = ("queued", "accepted")
MAX_ATTEMPTS = 3
ACCEPT_TIMEOUT = 600          # a claimed command with no answer for 10 minutes counts as lost
RETRY_BACKOFF = (60, 180)     # seconds before attempt 2 and 3
AUTO_COOLDOWN = 30 * 60       # the automatic refresh asks at most this often per provider
AUTO_STALE_AFTER = 15 * 60    # a reading must be this stale (past its own limit) before it asks by itself

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_refresh_commands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    correlation_id TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    state TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    requests INTEGER NOT NULL DEFAULT 1,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    accepted_at REAL,
    next_attempt_at REAL NOT NULL,
    finished_at REAL,
    worker TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS usage_refresh_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    correlation_id TEXT NOT NULL,
    at REAL NOT NULL,
    actor TEXT NOT NULL,
    event TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
"""


class RecoveryError(ValueError):
    """A request the caller can fix (unknown runner, bad id)."""


def _short(value, length=200):
    return " ".join(str(value or "").split())[:length]


class UsageRecovery:
    def __init__(self, db, builds, clock=time.time):
        self.db, self.builds, self.clock = db, builds, clock
        self._ready = False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            self.db._commit()
            self._ready = True
        return conn

    # --- Records the diagnostics and the refresh both read ---

    def _records(self, user_id):
        from core.usage_monitor import UsageRecords
        records = UsageRecords(self.db, clock=self.clock)
        return ({a["key"]: a for a in records.allowances(user_id)},
                {p["key"]: p for p in records.providers(user_id)})

    def _runner(self, user_id, provider):
        allowances, providers = self._records(user_id)
        key = _short(provider, 60).lower()
        if key not in providers:
            raise RecoveryError(f"Unknown runner '{key}'. Known: {', '.join(sorted(providers))}.")
        return key, providers[key], allowances

    def _usage_providers(self, record, allowances):
        """The usage providers (anthropic, openai) this runner's allowances come from."""
        return sorted({allowances[k]["provider"] for k in record.get("draws_on", []) if k in allowances})

    # --- Read-only diagnostics ---

    def diagnose(self, user_id, provider=None):
        """Per runner: windows, sources, freshness, resets, reserve, capacity and the exact blocking reason."""
        from core.usage_monitor import UsageMonitor
        now = self.clock()
        allowances, providers = self._records(user_id)
        keys = [self._runner(user_id, provider)[0]] if provider else list(providers)
        monitor = UsageMonitor(self.db, clock=self.clock)
        options = {item["provider"]: item for item in
                   self.builds.provider_options({"automatic": True, "idle": True}, user_id, now)}
        runners = []
        for key in keys:
            record = providers[key]
            windows, sources = [], []
            for allowance_key in record.get("draws_on", []):
                allowance = allowances.get(allowance_key)
                if not allowance:
                    windows.append({"allowance": allowance_key, "state": "record_missing"})
                    continue
                try:
                    rows = [r for r in monitor.current(user_id, allowance["provider"])
                            if any(r.get("product") == s.get("product") for s in allowance.get("sources", []))]
                except Exception:
                    rows = []
                reserve = self._reserve(user_id, allowance)
                declared = {w.get("period") for w in allowance.get("windows", [])}
                seen = set()
                for row in rows:
                    period = row.get("period_kind") or "credits"
                    seen.add(period)
                    limit = float((allowance.get("freshness") or {}).get(period, 0))
                    age = now - float(row.get("observed_at") or 0)
                    current = row.get("freshness") == "current" and age <= limit
                    remaining = (row.get("remaining_percent") if allowance.get("unit") == "percent"
                                 else row.get("remaining_credits"))
                    windows.append({
                        "allowance": allowance_key, "window": period, "usage_kind": row.get("usage_kind"),
                        "applicable": True, "state": "current" if current else "stale",
                        "remaining": remaining, "unit": allowance.get("unit"), "reserve": reserve,
                        "above_reserve": (None if remaining is None else remaining > reserve),
                        "source": row.get("source_kind"), "observed_age_seconds": int(age),
                        "fresh_for_seconds": int(limit), "reset_at": row.get("reset_at")})
                for period in sorted(declared - seen):
                    # A window the plan declares but nothing has reported. A weekly-only plan simply never reports a
                    # five-hour row (the scheduler gates on the windows that exist), so it is not a blocker unless
                    # nothing at all is reported.
                    windows.append({"allowance": allowance_key, "window": period,
                                    "applicable": not rows, "state": "not_reported" if not rows else
                                    "not_applicable_to_plan", "source": None})
                sources.extend(self._source_health(user_id, allowance))
            option = options.get(key, {})
            capacity = self._capacity(user_id, key)
            runners.append({"runner": key, "label": record.get("label"), "gets_work": record.get("gets_work"),
                            "can_run_now": bool(option.get("can_run")), "blocking_reasons": option.get("reasons", []),
                            "windows": windows, "sources": sources, "capacity": capacity,
                            "refresh": self._latest_for(user_id, key)})
        return {"checked_at": now, "runners": runners}

    def _reserve(self, user_id, allowance):
        reserve = allowance.get("reserve") or {}
        value = float(reserve.get("value") or 0)
        if reserve.get("setting"):
            try:
                value = float(self.builds.setting(user_id, reserve["setting"], value))
            except (ValueError, TypeError):
                pass
        return value

    def _source_health(self, user_id, allowance):
        out = []
        try:
            from core.usage_monitor.store import UsageStore
            rows = {r["source_kind"]: r for r in UsageStore(self.db).sources(user_id, allowance["provider"])}
        except Exception:
            rows = {}
        for source in allowance.get("sources", []):
            row = rows.get(source["source_kind"], {})
            out.append({"source": source["source_kind"], "automatic_meter": bool(source.get("meter")),
                        "last_success": row.get("last_success"), "last_attempt": row.get("last_attempt"),
                        "unavailable_reason": row.get("unavailable_reason") or ""})
        return out

    def _capacity(self, user_id, key):
        if key != "codex":
            return {"configured": None, "actual": None}
        try:
            summary = self.builds.codex_slots_summary(user_id)
            machines = [{"machine": m.get("machine"), "capacity": m.get("capacity"),
                         "limit_reason": m.get("limit_reason")} for m in summary.get("machines", [])]
            return {"configured": summary.get("setting"), "actual": machines,
                    "second_slot_rule": summary.get("allowance", {}).get("reason")}
        except Exception as exc:
            return {"configured": None, "actual": None, "error": type(exc).__name__}

    # --- Refresh-now commands ---

    def request_refresh(self, user_id, provider, requested_by, reason="", auto=False):
        """Ask for a real usage reading. Idempotent: an unfinished command for this runner is joined, not repeated."""
        key, _, _ = self._runner(user_id, provider)
        conn, now = self._conn(), self.clock()
        row = conn.execute("SELECT * FROM usage_refresh_commands WHERE user_id=? AND provider=? AND state IN "
                           "('queued','accepted') ORDER BY id DESC LIMIT 1", [int(user_id), key]).fetchone()
        if row:
            conn.execute("UPDATE usage_refresh_commands SET requests=requests+1 WHERE id=?", [row["id"]])
            self._event(row["correlation_id"], requested_by, "joined", _short(reason))
            self.db._commit()
            return dict(self._view(conn.execute("SELECT * FROM usage_refresh_commands WHERE id=?",
                                                [row["id"]]).fetchone()), deduplicated=True)
        correlation = uuid.uuid4().hex[:12]
        conn.execute("INSERT INTO usage_refresh_commands (correlation_id,user_id,provider,state,requested_by,reason,"
                     "created_at,next_attempt_at) VALUES (?,?,?,?,?,?,?,?)",
                     [correlation, int(user_id), key, "queued", _short(requested_by, 60) or "unknown",
                      _short(reason), now, now])
        self._event(correlation, requested_by, "queued", "automatic" if auto else _short(reason))
        self.db._commit()
        return dict(self.status(correlation), deduplicated=False)

    def status(self, correlation_id):
        row = self._conn().execute("SELECT * FROM usage_refresh_commands WHERE correlation_id=?",
                                   [_short(correlation_id, 40)]).fetchone()
        if not row:
            raise RecoveryError("No refresh with that correlation id.")
        self.sweep(row["user_id"], _only=row["correlation_id"])
        row = self._conn().execute("SELECT * FROM usage_refresh_commands WHERE id=?", [row["id"]]).fetchone()
        view = self._view(row)
        view["events"] = [dict(e) for e in self._conn().execute(
            "SELECT at,actor,event,detail FROM usage_refresh_events WHERE correlation_id=? ORDER BY id",
            [row["correlation_id"]]).fetchall()]
        return view

    def _latest_for(self, user_id, key):
        row = self._conn().execute("SELECT * FROM usage_refresh_commands WHERE user_id=? AND provider=? "
                                   "ORDER BY id DESC LIMIT 1", [int(user_id), key]).fetchone()
        return self._view(row) if row else None

    def _view(self, row):
        keys = ("correlation_id", "provider", "state", "requested_by", "reason", "requests", "attempts",
                "created_at", "accepted_at", "finished_at", "detail", "outcome")
        view = {k: row[k] for k in keys}
        view["outcome"] = json.loads(row["outcome"]) if row["outcome"] else None
        return view

    def _event(self, correlation, actor, event, detail=""):
        self._conn().execute("INSERT INTO usage_refresh_events (correlation_id,at,actor,event,detail) "
                             "VALUES (?,?,?,?,?)", [correlation, self.clock(), _short(actor, 60), event, _short(detail)])

    # --- The worker's side ---

    def worker_claim(self, worker_id):
        """The oldest runnable command, marked accepted. One command per call; the same worker polls again."""
        conn, now = self._conn(), self.clock()
        self.sweep(None)
        row = conn.execute("SELECT * FROM usage_refresh_commands WHERE state='queued' AND next_attempt_at<=? "
                           "ORDER BY id LIMIT 1", [now]).fetchone()
        if not row:
            return None
        conn.execute("UPDATE usage_refresh_commands SET state='accepted', accepted_at=?, attempts=attempts+1, "
                     "worker=? WHERE id=?", [now, _short(worker_id, 100), row["id"]])
        self._event(row["correlation_id"], worker_id, "accepted", f"attempt {row['attempts'] + 1}")
        self.db._commit()
        return {"correlation_id": row["correlation_id"], "provider": row["provider"]}

    def worker_result(self, correlation_id, worker_id, ok, detail=""):
        """The worker says its collector ran (ok) or failed. Success still needs a real new reading."""
        conn, now = self._conn(), self.clock()
        row = conn.execute("SELECT * FROM usage_refresh_commands WHERE correlation_id=?",
                           [_short(correlation_id, 40)]).fetchone()
        if not row:
            raise RecoveryError("No refresh with that correlation id.")
        if row["state"] not in OPEN_STATES:
            return self._view(row)  # a late or repeated answer changes nothing
        detail = _short(detail)
        self._event(row["correlation_id"], worker_id, "worker_ok" if ok else "worker_failed", detail)
        if ok and self._reading_since(row):
            self._succeed(row, now)
        elif ok:
            self._retry_or_fail(row, now, "the collector ran but no new reading from the provider arrived")
        else:
            self._retry_or_fail(row, now, detail or "the collector failed")
        self.db._commit()
        return self._view(conn.execute("SELECT * FROM usage_refresh_commands WHERE id=?", [row["id"]]).fetchone())

    def _reading_since(self, row):
        """A good reading from one of this runner's sources arrived after the command was accepted."""
        allowances, providers = self._records(row["user_id"])
        record = providers.get(row["provider"], {})
        since = float(row["accepted_at"] or row["created_at"])
        try:
            from core.usage_monitor.store import UsageStore
            store = UsageStore(self.db)
            for key in record.get("draws_on", []):
                allowance = allowances.get(key)
                if not allowance:
                    continue
                kinds = {s["source_kind"] for s in allowance.get("sources", [])}
                for source in store.sources(row["user_id"], allowance["provider"]):
                    if source["source_kind"] in kinds and float(source.get("last_success") or 0) >= since:
                        return True
        except Exception:
            return False
        return False

    def _succeed(self, row, now):
        outcome = self.reconcile(row["user_id"], row["provider"])
        self._conn().execute("UPDATE usage_refresh_commands SET state='succeeded', finished_at=?, outcome=? "
                             "WHERE id=?", [now, json.dumps(outcome), row["id"]])
        self._event(row["correlation_id"], "dieter", "succeeded", outcome["summary"])

    def _retry_or_fail(self, row, now, cause):
        conn = self._conn()
        attempts = int(row["attempts"])
        if attempts < MAX_ATTEMPTS:
            wait = RETRY_BACKOFF[min(attempts - 1, len(RETRY_BACKOFF) - 1)] if attempts else 0
            conn.execute("UPDATE usage_refresh_commands SET state='queued', next_attempt_at=?, detail=? WHERE id=?",
                         [now + wait, _short(cause), row["id"]])
            self._event(row["correlation_id"], "dieter", "retry", f"{cause}; next try in {wait}s")
            return
        conn.execute("UPDATE usage_refresh_commands SET state='failed', finished_at=?, detail=? WHERE id=?",
                     [now, _short(cause), row["id"]])
        self._event(row["correlation_id"], "dieter", "failed", cause)
        self._escalate(row, cause)

    def _escalate(self, row, cause):
        """Tell Curtis once, with the cause: the lane stays blocked until a real reading arrives."""
        try:
            from core.notify.store import NotifyStore
            NotifyStore(self.db).post(
                row["user_id"], "studio", f"usage-refresh-failed:{row['correlation_id']}",
                f"Could not refresh {row['provider']} usage",
                url="/apps/assistant/usage",
                body=(f"{row['provider']} usage could not be read after {row['attempts']} tries: {cause}. "
                      "That runner stays blocked until a real reading arrives (is the PC worker running?)."),
                kind="usage_refresh", push=True)
            self._event(row["correlation_id"], "dieter", "escalated", "pushed to For you")
        except Exception as exc:
            self._event(row["correlation_id"], "dieter", "escalation_failed", type(exc).__name__)

    # --- Timeouts, automatic refresh, reconciliation ---

    def sweep(self, user_id, _only=None):
        """Time out claimed commands nobody answered, and (per user) ask for a reading a stale meter would block on."""
        conn, now = self._conn(), self.clock()
        lost = conn.execute("SELECT * FROM usage_refresh_commands WHERE state='accepted' AND accepted_at<?",
                            [now - ACCEPT_TIMEOUT]).fetchall()
        for row in lost:
            if _only and row["correlation_id"] != _only:
                continue
            self._retry_or_fail(row, now, "the worker did not answer in time")
        if lost:
            self.db._commit()
        if user_id is not None and not _only:
            self.auto_refresh(user_id)

    def auto_refresh(self, user_id):
        """Bounded automatic refresh: a runner blocked only because its reading is stale asks once per cooldown."""
        now, asked = self.clock(), []
        try:
            report = self.diagnose(user_id)
        except Exception:
            return asked
        for runner in report["runners"]:
            stale = [w for w in runner["windows"] if w.get("state") == "stale"
                     and w.get("observed_age_seconds", 0) - w.get("fresh_for_seconds", 0) >= AUTO_STALE_AFTER]
            if runner["can_run_now"] or not stale or not self._usage_provider_known(runner):
                continue
            last = self._latest_for(user_id, runner["runner"])
            if last and (now - last["created_at"] < AUTO_COOLDOWN):
                continue
            asked.append(self.request_refresh(user_id, runner["runner"], "dieter-auto",
                                              "stale reading is blocking this runner", auto=True))
        return asked

    def _usage_provider_known(self, runner):
        return runner["runner"] in ("codex", "claude")  # the runners a worker can collect for today

    def reconcile(self, user_id, provider=None):
        """Ask the scheduler to look again with its ordinary rules. Never forces a start: idle workers pick work up on
        their next check-in if admission, file claims and leases allow it. Returns what the scheduler now says."""
        report = self.diagnose(user_id, provider)
        runner = report["runners"][0] if provider and report["runners"] else None
        free = 0
        try:
            free = len(self.builds.codex_free_slots(user_id)) if (provider in (None, "codex")) else 0
        except Exception:
            pass
        if runner:
            state = "can run now" if runner["can_run_now"] else "still blocked: " + (
                "; ".join(runner["blocking_reasons"]) or "no reason reported")
            summary = f"{runner['runner']} {state}"
        else:
            summary = "re-evaluated all runners"
        return {"summary": summary, "free_codex_slots": free,
                "runners": [{"runner": r["runner"], "can_run_now": r["can_run_now"],
                             "blocking_reasons": r["blocking_reasons"], "capacity": r["capacity"]}
                            for r in report["runners"]]}
