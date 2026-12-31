"""Read-only status for Studio or another owner view via snapshot(builds, user_id)."""

import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import machine_lanes
from .builds import PICKER_ZONE, REPO, slot_identity


def _when(at):
    return datetime.fromtimestamp(at, ZoneInfo(PICKER_ZONE)).strftime("%b %d, %I:%M:%S %p %Z") if at else ""


def _seen(at, now):
    if not at:
        return "No check-in recorded"
    minutes, seconds = divmod(max(0, int(now - at)), 60)
    hours, minutes = divmod(minutes, 60)
    age = f"{hours}h " if hours else ""
    if hours or minutes:
        age += f"{minutes}m "
    return f"{age}{seconds}s ago · {_when(at)}"


def _health(host, paired, codex, companion):
    if not host or not paired:
        missing = []
        if not host:
            missing.append("No primary computer assigned.")
        if not paired:
            missing.append("Ask companion is not paired.")
        return "offline", " ".join(missing)
    if codex and companion:
        return "healthy", "Both tasks checked in recently."
    if codex:
        return "degraded", "Dieter Ask companion missed its check-in. Try br ask."
    if companion:
        return "degraded", "Dieter Codex worker missed its check-in. Try br codex."
    return "offline", "Neither task has checked in recently."


def _recent(builds, user_id, host):
    if not host:
        return []
    rows = builds._conn().execute(
        "SELECT b.id, b.report_id, r.title, b.claimed_by_worker, b.status, b.repo, b.pull_request, "
        "b.updated_at, b.stop_source, b.stopped_by, b.failure_reason, b.recovery_note FROM dieter_chat_builds b "
        "LEFT JOIN app_feedback_reports r ON r.id = b.report_id "
        "WHERE b.user_id = ? AND b.model = 'codex' AND b.claimed_by_worker != '' "
        "ORDER BY b.updated_at DESC, b.id DESC", (user_id,))
    recent = []
    for row in rows:
        if slot_identity(row["claimed_by_worker"])[0] != host:
            continue
        # Workers can append a private device identifier or restart evidence in parentheses.
        source = (row["stop_source"] or "").split(" (", 1)[0]
        reason = source or (row["failure_reason"] or "").replace("_", " ")
        if row["stopped_by"]:
            reason = " · ".join(filter(None, (reason, row["stopped_by"])))
        pr = row["pull_request"]
        recent.append({"id": row["id"], "report_id": row["report_id"], "title": row["title"],
                       "status": row["status"], "when": _when(row["updated_at"]), "reason": row["recovery_note"] or reason,
                       "pr": pr, "url": f"https://github.com/{row['repo'] or REPO}/pull/{pr}" if pr else ""})
        if len(recent) == 10:
            break
    return recent


def snapshot(builds, user_id, *, now=None):
    from . import routes

    now = time.time() if now is None else now
    host = machine_lanes.assignments()["primary"]
    primary = machine_lanes.snapshot(builds, user_id, now=now, primary_only=True)["computers"][0]
    slots = primary["lanes"][:2]
    latest = max(slot.get("last_seen_at", 0) for slot in slots)
    codex_fresh = bool(latest and now - latest <= machine_lanes.STALE_AFTER)
    for number, slot in enumerate(slots, 1):
        slot.update(number=number, seen=_seen(slot.get("last_seen_at"), now))
        if slot["report_id"]:
            row = builds._conn().execute("SELECT title FROM app_feedback_reports WHERE id = ?",
                                         (slot["report_id"],)).fetchone()
            slot["title"] = row["title"] if row else ""
    lab = routes.lab_view(user_id, monitor_only=True)
    companion = routes.bertha_companion_status(user_id)
    companion["seen"] = _seen(companion["checked_at"], now)
    health, message = _health(host, lab["paired"], codex_fresh, companion["fresh"])
    return {"health": health, "message": message, "codex_seen": _seen(latest, now),
            "slots": slots, "setting": builds.codex_slots_setting(user_id),
            "paused_until": _when(builds.provider_paused_until(user_id, "codex")),
            "companion": companion, "lab": lab, "recent": _recent(builds, user_id, host)}
