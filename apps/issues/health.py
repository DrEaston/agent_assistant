"""Hourly production-health runner and Studio incident lifecycle.

Probes live beside the behavior they inspect and register here.  This module owns
only scheduling, bounded results, and health-created Studio reports.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
import queue
import threading

from core.health import ProbeResult


MAX_DETAIL = 500
RUN_RETENTION_DAYS = 30


@dataclass(frozen=True)
class Check:
    key: str
    name: str
    protected_report: int
    probe: object = None


def _build_probe(name):
    def probe(store):
        from apps.issues import health_builds
        return getattr(health_builds, name)(store.db)
    return probe


def _integrity_probe(name):
    def probe(store):
        from apps.issues import health_integrity
        return getattr(health_integrity, name)(store.db)
    return probe


def _trainer_probe(name):
    def probe(store):
        # App probes register as import paths; Studio never imports another app.
        from importlib import import_module
        return getattr(import_module("apps." + "trainer.health"), name)(store.db)
    return probe

CHECKS = (
    Check("strava-run-intake", "Strava run intake", 120, _trainer_probe("strava_run_intake")),
    Check("held-build-callback", "Held build callback", 114, _build_probe("held_callback")),
    Check("closed-pr-merge-cleanup", "Closed PR merge cleanup", 111, _build_probe("closed_pr_cleanup")),
    Check("build-restart-loop", "Build restart loop", 118, _build_probe("restart_loop")),
    Check("codex-worker-identity", "Codex worker identity", 121, _build_probe("codex_worker")),
    Check("service-worker-click", "Service-worker click fallback", 101, _integrity_probe("service_worker_click")),
    Check("studio-now-navigation", "Studio Now navigation", 94, _integrity_probe("studio_now_navigation")),
    Check("completed-todo-notification", "Completed to-do notification", 99, _integrity_probe("completed_todo_notification")),
    Check("studio-deletion-audit", "Studio deletion audit", 60, _integrity_probe("studio_deletion_audit")),
    Check("new-error-class", "New error class", 126, _integrity_probe("new_error_class")),
)


def _stamp(value):
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _clean(value):
    return " ".join(str(value or "").split())[:MAX_DETAIL]


def _ensure(store, checks):
    conn = store._conn()
    for check in checks:
        conn.execute(
            "INSERT INTO studio_health_checks (check_key, enabled, protected_report) VALUES (?, 0, ?) "
            "ON CONFLICT(check_key) DO UPDATE SET protected_report = excluded.protected_report",
            (check.key, check.protected_report),
        )
    store._commit()


def status(store, checks=CHECKS, now=None):
    """Return every registered check plus the rolling seven-day incident count."""
    _ensure(store, checks)
    rows = {row["check_key"]: dict(row) for row in store._conn().execute("SELECT * FROM studio_health_checks")}
    items = []
    for check in checks:
        item = rows[check.key]
        item.update(name=check.name, protected_report=check.protected_report, enabled=bool(item["enabled"]))
        items.append(item)
    since = _stamp((now or datetime.utcnow()) - timedelta(days=7))
    caught = store._conn().execute(
        "SELECT count(DISTINCT incident_report) FROM studio_health_runs "
        "WHERE incident_report IS NOT NULL AND outcome = 'failed' AND finished_at >= ?", (since,)
    ).fetchone()[0]
    return {"checks": items, "caught": caught}


def set_enabled(store, key, enabled, checks=CHECKS):
    _ensure(store, checks)
    if key not in {check.key for check in checks}:
        raise ValueError("Unknown health check")
    store._conn().execute(
        "UPDATE studio_health_checks SET enabled = ?, lease_until = NULL, "
        "last_run = CASE WHEN ? THEN NULL ELSE last_run END, updated_at = CURRENT_TIMESTAMP WHERE check_key = ?",
        (int(bool(enabled)), int(bool(enabled)), key),
    )
    store._commit()


def _call(probe, timeout, store):
    results = queue.Queue(maxsize=1)

    def invoke():
        try:
            try: result = probe(store)
            except TypeError: result = probe()
            if not isinstance(result, ProbeResult):
                raise TypeError("probe did not return ProbeResult")
            results.put(result)
        except Exception as exc:
            results.put(ProbeResult(False, f"Probe error: {type(exc).__name__}"))

    threading.Thread(target=invoke, daemon=True).start()
    try:
        return results.get(timeout=timeout)
    except queue.Empty:
        return ProbeResult(False, "Probe timed out")


def _open_incident(store, check, started, detail):
    title = f"[Health] {check.name} failing since {started}"
    report_id = store.db.add_app_feedback_report(
        title=title, area="Assistant", page_url="/apps/issues/now", page_title="Studio Now",
        reporter_name="Dieter health", reporter_email="",
        raw_feedback=f"Health check: {check.name}\nProtected report: #{check.protected_report}\nEvidence: {detail}",
    )
    store.set_regression(report_id, True, caused_by_report=check.protected_report,
                         note=f"Opened automatically by health check {check.key}.", by="claude")
    store.set_status(report_id, "in_progress", "Health check opened this incident automatically.")
    return report_id


def _finish(store, check, result, started, finished):
    conn = store._conn()
    row = conn.execute("SELECT * FROM studio_health_checks WHERE check_key = ?", (check.key,)).fetchone()
    detail = _clean(result.summary)
    incident = row["incident_report"]
    failure_started = row["failure_started"]
    if not result.ok and not incident:
        failure_started = started
        incident = _open_incident(store, check, failure_started, detail)
    elif not result.ok and incident:
        store.db.append_app_feedback_report_action(incident, "health", f"Still failing: {detail}")
    elif result.ok and incident:
        report = store.report(incident)
        # Only close a still-active incident. Curtis closing or otherwise changing it wins.
        if report and report["status"] == "in_progress":
            store.db.append_app_feedback_report_action(incident, "health", f"Recovered: {detail}")
            store.set_status(incident, "done", "Health check passed again; incident closed automatically.")
        incident, failure_started = None, None
    state = "ok" if result.ok else "failing"
    conn = store._conn()
    conn.execute(
        "UPDATE studio_health_checks SET last_run = ?, last_ok = CASE WHEN ? THEN ? ELSE last_ok END, "
        "state = ?, failure_started = ?, detail = ?, incident_report = ?, lease_until = NULL, "
        "updated_at = ? WHERE check_key = ?",
        (finished, int(result.ok), finished, state, failure_started, detail, incident, finished, check.key),
    )
    conn.execute(
        "INSERT INTO studio_health_runs (check_key, started_at, finished_at, outcome, evidence, incident_report) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (check.key, started, finished, "ok" if result.ok else "failed", detail, incident),
    )
    conn.execute("DELETE FROM studio_health_runs WHERE finished_at < ?",
                 (_stamp(datetime.fromisoformat(finished) - timedelta(days=RUN_RETENTION_DAYS)),))
    store._commit()


def run_due_checks(store, checks=CHECKS, now=None, timeout=10, only=None):
    """Lease and run each due enabled probe. A failed probe cannot stop the rest."""
    now = now or datetime.utcnow()
    _ensure(store, checks)
    outcomes = []
    for check in checks:
        if only and check.key != only:
            continue
        stamp = _stamp(now)
        due_before = _stamp(now - timedelta(hours=1))
        lease_until = _stamp(now + timedelta(minutes=5))
        conn = store._conn()
        changed = conn.execute(
            "UPDATE studio_health_checks SET lease_until = ? WHERE check_key = ? AND enabled = 1 "
            "AND (last_run IS NULL OR last_run <= ?) AND (lease_until IS NULL OR lease_until < ?)",
            (lease_until, check.key, due_before, stamp),
        ).rowcount
        store._commit()
        if not changed:
            continue
        result = _call(check.probe, timeout, store) if check.probe else ProbeResult(False, "Probe not installed")
        finished = _stamp(datetime.utcnow() if now is None else now)
        _finish(store, check, result, stamp, finished)
        outcomes.append((check.key, result.ok))
    return outcomes


DIAGNOSTIC_CHECK = Check("diagnostic-incident-lifecycle", "Diagnostic incident lifecycle", 126)


def run_diagnostic(store, action, now=None):
    """Run an admin-requested live validation without exposing a page action."""
    now = now or datetime.utcnow()
    if action == "run_all":
        for check in CHECKS:
            set_enabled(store, check.key, True)
        outcomes = run_due_checks(store, now=now)
        return {"action": action, "outcomes": dict(outcomes), "health": status(store)}
    if action not in ("fake_fail", "fake_recover"):
        raise ValueError("action is run_all, fake_fail or fake_recover")

    result = ProbeResult(action == "fake_recover",
                         "Diagnostic recovery passed" if action == "fake_recover"
                         else "Deliberate diagnostic failure")
    check = Check(DIAGNOSTIC_CHECK.key, DIAGNOSTIC_CHECK.name,
                  DIAGNOSTIC_CHECK.protected_report, lambda: result)
    set_enabled(store, check.key, True, (check,))
    # An explicit diagnostic is due immediately, even seconds after its prior run.
    store._conn().execute(
        "UPDATE studio_health_checks SET last_run = NULL, lease_until = NULL WHERE check_key = ?",
        (check.key,),
    )
    store._commit()
    run_due_checks(store, (check,), now=now)
    row = store._conn().execute(
        "SELECT state, detail, failure_started, incident_report, last_run FROM studio_health_checks "
        "WHERE check_key = ?", (check.key,),
    ).fetchone()
    return {"action": action, "check": dict(row)}
