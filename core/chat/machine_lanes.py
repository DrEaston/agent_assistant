"""Build lanes grouped by computer, for Studio Now (Studio #394, docs/studio_machine_lanes_plan.md).

Read-only: this never changes routing, slots or claims. Which computer is the primary one and which is the
laptop is a private server-side assignment (``DIETER_MACHINE_LANES``, JSON such as
``{"primary": "<host>", "laptop": "<host>", "primary_name": "Bertha", "laptop_name": "Laptop"}``); nothing
about real machines is committed. A lane with no assignment stays "planned". Workers on any other computer
are listed as unmapped and never counted. Ask and GPU Research check-ins are not build workers.
"""

import json
import os
import re
import time

PLANNED, DISABLED, OFFLINE, STANDBY, BLOCKED, READY, BUSY = (
    "planned", "disabled", "offline", "standby", "blocked", "ready", "busy")
LABELS = {PLANNED: "Planned", DISABLED: "Disabled", OFFLINE: "Offline", STANDBY: "Standby",
          BLOCKED: "Blocked", READY: "Ready", BUSY: "Busy"}
STALE_AFTER = 300  # seconds without a check-in before a lane counts as offline

# (computer role, lane name, provider, slot)
TARGETS = (("primary", "Codex 1", "codex", 1), ("primary", "Codex 2", "codex", 2),
           ("primary", "Claude 1", "claude", 1), ("laptop", "Overflow 1", "codex", 1))
OTHER_SERVICES = (("primary", "Ask"), ("primary", "GPU Research"), ("laptop", "Ask"))


def assignments(raw=None):
    """The private roles: {"primary": host, "laptop": host, "primary_name": ..., "laptop_name": ...}."""
    raw = os.environ.get("DIETER_MACHINE_LANES", "") if raw is None else raw
    try:
        data = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    out = {}
    for role, default in (("primary", "Bertha"), ("laptop", "Laptop")):
        host = data.get(role)
        out[role] = str(host)[:100] if isinstance(host, str) and host.strip() else ""
        name = data.get(role + "_name")
        out[role + "_name"] = str(name)[:40] if isinstance(name, str) and name.strip() else default
    if out["primary"] and out["primary"] == out["laptop"]:
        out["primary"] = out["laptop"] = ""  # a conflicting assignment is never trusted
    return out


def validated_requirements(conn, requirements, invalid):
    """A PC may be offline. Accept configured hosts and previously registered workers."""
    tokens = sorted(set(requirements or ()))
    extra = set(tokens) - {"pc_repo", "dieter_connector", "needs_gpu"}
    if not extra:
        return tokens
    if len(extra) == 1:
        match = re.fullmatch(r"machine:([a-z0-9_-][a-z0-9_.-]{0,99})", extra.pop())
        if match and match[1] != "legacy":
            host = match[1]
            roles = assignments()
            if host in (roles["primary"].lower(), roles["laptop"].lower()):
                return tokens
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dieter_codex_workers'").fetchone():
                if conn.execute("SELECT 1 FROM dieter_codex_workers WHERE lower(machine_id)=? LIMIT 1",
                                (host,)).fetchone():
                    return tokens
    raise invalid("Use pc_repo, dieter_connector, needs_gpu and at most one machine:<known PC>.")


def setting_permit(builds, user_id, now):
    return current_permit(builds, user_id, now) is not None


def _age(seen, now):
    return max(0, int(now - seen)) if seen else None


def snapshot(builds, user_id, now=None, raw_assignments=None, *, primary_only=False):
    """{"computers": [...], "unmapped": [...], "services": [...], "available": n, "busy": n}."""
    now = float(now or time.time())
    roles = assignments(raw_assignments)
    conn = builds._conn()
    seen = {}
    for row in conn.execute("SELECT worker_id, seen_at FROM dieter_codex_workers").fetchall():
        seen[row["worker_id"]] = max(float(row["seen_at"] or 0), seen.get(row["worker_id"], 0))
    from core.chat.builds import slot_identity
    by_slot = {}  # (host, slot) -> newest worker id, so duplicate heartbeats count once
    for worker_id, at in seen.items():
        host, slot = slot_identity(worker_id)
        key = (host, slot)
        if key not in by_slot or at > seen[by_slot[key]]:
            by_slot[key] = worker_id
    summary = {}  # worker_id -> {build_id, idle_reason}
    capacity = {}
    for machine in builds.codex_slots(user_id):
        capacity[machine["machine"]] = machine["capacity"]
        for entry in machine["slots"]:
            summary[entry["worker_id"]] = entry
    setting = builds.codex_slots_setting(user_id)
    codex_paused = bool(builds.codex_paused_until(user_id))
    active = {}
    for row in conn.execute(
            "SELECT id, report_id, claimed_by_worker FROM dieter_chat_builds WHERE user_id = ? AND model = 'codex' "
            "AND status IN ('starting', 'working') AND claimed_by_worker != ''", (user_id,)).fetchall():
        active[row["claimed_by_worker"]] = row

    computers, available, busy = [], 0, 0
    for role in ("primary", "laptop"):
        if primary_only and role == "laptop":
            break  # Don't check or expire laptop permits on a primary status read.
        host = roles[role]
        lanes = []
        for target_role, name, provider, slot in TARGETS:
            if target_role != role:
                continue
            lane = {"name": f"{roles[role + '_name']} · {name}", "status": PLANNED, "last_seen_age": None,
                    "build_id": None, "report_id": None, "reason": "No trusted computer assignment yet."}
            lanes.append(lane)
            if not host:
                continue
            if provider != "codex":
                lane["reason"] = "Claude runs through its own check-in; this display does not infer it."
                continue
            worker_id = by_slot.get((host, slot))
            at = seen.get(worker_id, 0) if worker_id else 0
            lane["last_seen_age"] = _age(at, now)
            lane["last_seen_at"] = at
            job = active.get(worker_id) if worker_id else None
            if job:
                lane.update(status=BUSY, build_id=job["id"], report_id=job["report_id"], reason="")
                if now - at > STALE_AFTER:
                    lane["reason"] = "Working, but its last check-in is old."
                busy += 1
                continue
            if role == "laptop":
                if setting_permit(builds, user_id, now):
                    if at and now - at <= STALE_AFTER:
                        lane.update(status=READY, reason="Will check once for a job, then go back to standby.")
                        available += 1
                    else:
                        lane.update(status=OFFLINE, reason="Requested, but the laptop isn't checking in.")
                else:
                    last = {"empty": " Last time nothing was ready.", "expired": " The last request ran out of time.",
                            "taken": ""}.get(last_result(builds, user_id), "")
                    lane.update(status=STANDBY, reason="Waiting for you to tap Take one job." + last)
                continue
            if slot > min(setting, 2):
                lane.update(status=DISABLED, reason="Switched off by the slots setting.")
            elif not at or now - at > STALE_AFTER:
                lane.update(status=OFFLINE, reason="No recent check-in.")
            elif codex_paused:
                lane.update(status=BLOCKED, reason="Codex is paused.")
            else:
                entry = summary.get(worker_id) or {}
                reason = entry.get("idle_reason") or ""
                if reason and not reason.startswith(("no eligible", "nothing queued")):
                    lane.update(status=BLOCKED, reason=reason)
                else:
                    lane.update(status=READY, reason=reason or "Waiting for work.")
                    available += 1
        computers.append({"role": role, "name": roles[role + "_name"], "assigned": bool(host), "lanes": lanes})

    mapped = {h for h in (roles["primary"], roles["laptop"]) if h}
    unmapped = []
    for (host, slot), worker_id in sorted(by_slot.items()):
        if host in mapped or now - seen[worker_id] > STALE_AFTER:
            continue
        job = active.get(worker_id)
        unmapped.append({"worker": worker_id, "age": _age(seen[worker_id], now),
                         "build_id": job["id"] if job else None})
    services = [{"name": f"{roles[r + '_name']} · {n}", "status": "Not reported here"} for r, n in OTHER_SERVICES]
    return {"computers": computers, "unmapped": unmapped, "services": services,
            "available": available, "busy": busy,
            "laptop_pending": not primary_only and setting_permit(builds, user_id, now)}


# --- Take one job (laptop overflow) -----------------------------------------------------------------------
# The laptop is never a general polling worker. A tap on Take one job writes one short-lived permit; the laptop's
# next check-in may use it exactly once (check the queue once, reserve at most one eligible build), after which the
# laptop is back on standby. Everything else (eligibility, ordering, file claims, quota, pauses) is the normal
# check-in path in core/chat/builds.py. Nothing here changes slots, credentials or routing.
PERMIT_SECONDS = 600


def is_laptop_worker(machine):
    host = assignments()["laptop"]
    return bool(host) and machine == host


def _laptop_active(builds, user_id, host):
    from core.chat.builds import slot_identity
    rows = builds._conn().execute(
        "SELECT claimed_by_worker FROM dieter_chat_builds WHERE user_id = ? AND status IN ('starting', 'working') "
        "AND claimed_by_worker != ''", (user_id,)).fetchall()
    return sum(1 for r in rows if slot_identity(r["claimed_by_worker"])[0] == host)


def _expire(builds, now):
    builds._conn().execute(
        "UPDATE dieter_laptop_permits SET status = 'expired', ended_at = ? WHERE status = 'pending' AND expires_at <= ?",
        (now, now))


def current_permit(builds, user_id, now=None):
    now = float(now or time.time())
    with builds._reservation_lock:
        _expire(builds, now)
        row = builds._conn().execute(
            "SELECT * FROM dieter_laptop_permits WHERE user_id = ? AND status = 'pending'", (user_id,)).fetchone()
        builds.db._commit()
        return dict(row) if row else None


def last_result(builds, user_id):
    row = builds._conn().execute(
        "SELECT status FROM dieter_laptop_permits WHERE user_id = ? AND status != 'pending' ORDER BY id DESC LIMIT 1",
        (user_id,)).fetchone()
    return row["status"] if row else ""


def take_one(builds, user_id, now=None, raw_assignments=None):
    """Owner action. Returns (ok, message). Rejects a second tap while one is pending or the laptop is busy."""
    now = float(now or time.time())
    host = assignments(raw_assignments)["laptop"]
    if not host:
        return False, "The laptop has not been assigned yet."
    with builds._reservation_lock:
        if current_permit(builds, user_id, now):
            return False, "A request is already waiting for the laptop."
        if _laptop_active(builds, user_id, host):
            return False, "The laptop is already working on a job."
        builds._conn().execute(
            "INSERT INTO dieter_laptop_permits (user_id, created_at, expires_at) VALUES (?, ?, ?)",
            (user_id, now, now + PERMIT_SECONDS))
        builds.db._commit()
    return True, "The laptop will check once for a job, then go back to standby."


def cancel(builds, user_id, now=None):
    now = float(now or time.time())
    with builds._reservation_lock:
        n = builds._conn().execute(
            "UPDATE dieter_laptop_permits SET status = 'cancelled', ended_at = ? WHERE user_id = ? AND status = 'pending'",
            (now, user_id)).rowcount
        builds.db._commit()
    return bool(n)


def consume_permit(builds, machine, now=None):
    """Called from a laptop check-in. Atomically spends the one pending permit (None when there is none, it has
    expired, the laptop already holds a job, or another check-in spent it first). Spending it ends the request
    whether or not a job is found, so a second check-in cannot reuse it."""
    now = float(now or time.time())
    with builds._reservation_lock:
        _expire(builds, now)
        row = builds._conn().execute(
            "SELECT * FROM dieter_laptop_permits WHERE status = 'pending' ORDER BY id LIMIT 1").fetchone()
        if not row or _laptop_active(builds, row["user_id"], machine):
            builds.db._commit()
            return None
        n = builds._conn().execute(
            "UPDATE dieter_laptop_permits SET status = 'empty', ended_at = ? WHERE id = ? AND status = 'pending'",
            (now, row["id"])).rowcount
        builds.db._commit()
        return dict(row) if n == 1 else None


def record_permit_build(builds, permit_id, build_id):
    builds._conn().execute(
        "UPDATE dieter_laptop_permits SET status = 'taken', build_id = ? WHERE id = ?", (int(build_id), int(permit_id)))
    builds.db._commit()
