"""Build lanes grouped by computer, for Studio Now (Studio #394, docs/studio_machine_lanes_plan.md).

Read-only: this never changes routing, slots or claims. Which computer is the primary one and which is the
laptop is a private server-side assignment (``DIETER_MACHINE_LANES``, JSON such as
``{"primary": "<host>", "laptop": "<host>", "primary_name": "Bertha", "laptop_name": "Laptop"}``); nothing
about real machines is committed. A lane with no assignment stays "planned". Workers on any other computer
are listed as unmapped and never counted. Ask and GPU Research check-ins are not build workers.
"""

import json
import os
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


def _age(seen, now):
    return max(0, int(now - seen)) if seen else None


def snapshot(builds, user_id, now=None, raw_assignments=None):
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
            job = active.get(worker_id) if worker_id else None
            if job:
                lane.update(status=BUSY, build_id=job["id"], report_id=job["report_id"], reason="")
                if now - at > STALE_AFTER:
                    lane["reason"] = "Working, but its last check-in is old."
                busy += 1
                continue
            if role == "laptop":
                lane.update(status=STANDBY, reason="Waiting for you to tap Take one job.")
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
            "available": available, "busy": busy}
