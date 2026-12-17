"""Browser-contract and data-integrity production probes for Studio health."""

from datetime import datetime, timedelta
import time

from core.notify.store import NotifyStore


CANARY_USER_ID = -126
CANARY_PREFIX = "health:completed-todo-notification:"


def _result(ok, summary):
    from apps.issues.health import ProbeResult
    return ProbeResult(ok, summary)


def service_worker_click(db=None, source=None):
    """Check the service worker served by this deployed process without calling back into it."""
    from core.notify.routes import SERVICE_WORKER, SERVICE_WORKER_CLICK_CONTRACT
    source = SERVICE_WORKER if source is None else source
    missing = [marker for marker in SERVICE_WORKER_CLICK_CONTRACT if marker not in source]
    return _result(not missing, "Deployed click handler has focus/open/navigation fallbacks" if not missing
                   else "Deployed click handler is missing a required fallback")


def studio_now_navigation(db=None, html=None):
    if html is None:
        from pathlib import Path
        html = (Path(__file__).parent / "templates" / "studio_now.html").read_text(encoding="utf-8")
    required = ('("Now", "/apps/issues/now")', 'current="/apps/issues/now"')
    missing = [marker for marker in required if marker not in html]
    return _result(not missing, "Studio Now declares its navigation tab and selected state" if not missing
                   else "Studio Now is missing its selected navigation contract")


def completed_todo_notification(db, marker=None):
    """Exercise the real completion service with rows owned only by the synthetic user."""
    from core.notify.store import complete_todo
    from database import reset_current_user_id, set_current_user_id

    marker = marker or f"{CANARY_PREFIX}{int(time.time())}"
    if db.get_user_by_id(CANARY_USER_ID):
        return _result(False, "Synthetic health user collides with a real account")
    token = set_current_user_id(CANARY_USER_ID)
    notify = NotifyStore(db)
    item_id = None
    try:
        item_id = db.add_scheduler_item(marker, notes=marker, source="health")
        key = f"todo:{item_id}:{marker}"
        notify.post(CANARY_USER_ID, "assistant", key, marker, kind="todo", push=False)
        complete_todo(db, notify, CANARY_USER_ID, item_id, True)
        row = notify.item(CANARY_USER_ID, key)
        ok = bool(row and row.get("done_at"))
        return _result(ok, "Completing a to-do closes its notification" if ok
                       else "Completed to-do notification stayed open")
    finally:
        conn = db.connect()
        conn.execute("DELETE FROM dieter_notifications WHERE user_id = ? AND title = ?", (CANARY_USER_ID, marker))
        if item_id is not None:
            conn.execute("DELETE FROM scheduler_items WHERE id = ? AND user_id = ? AND notes = ?",
                         (item_id, CANARY_USER_ID, marker))
        db._commit()
        reset_current_user_id(token)


def studio_deletion_audit(db, since=None):
    conn = db.connect()
    try:
        rows = conn.execute("SELECT report_id FROM studio_report_delete_audit "
                            "WHERE action = 'hard_delete' AND created_at >= ?",
                            (since or (datetime.utcnow() - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"),)).fetchall()
    except Exception as exc:
        return _result(False, f"Deletion audit unavailable: {type(exc).__name__}")
    return _result(not rows, "All report removals used the audited soft-delete path" if not rows
                   else f"{len(rows)} report removal(s) bypassed soft delete")


def new_error_class(db, now=None):
    now = now or time.time()
    conn = db.connect()
    try:
        recent = conn.execute("SELECT DISTINCT place,kind FROM dieter_errors "
                              "WHERE at >= ? AND kind != 'Note'", (now - 3600,)).fetchall()
        new = []
        for row in recent:
            known = conn.execute("SELECT 1 FROM dieter_errors WHERE place = ? AND kind = ? "
                                 "AND at >= ? AND at < ? LIMIT 1",
                                 (row["place"], row["kind"], now - 7 * 86400, now - 3600)).fetchone()
            if not known:
                new.append((row["place"], row["kind"]))
    except Exception as exc:
        return _result(False, f"Recent error log unavailable: {type(exc).__name__}")
    return _result(not new, "No new error class appeared in the last hour" if not new
                   else f"{len(new)} new error class(es) appeared in the last hour: "
                   + "; ".join(f"{place} / {kind}" for place, kind in new[:5]))
