"""Studio Now: the shared backlog and the rolling forecast (Studio #209, docs/backlog_forecast_plan.md).

Pure functions over the same report and build records the scheduler uses, so this cannot disagree with what
dispatches. Lanes are a shared pool: nothing here is a reservation or a fixed assignment. Sparse history uses a
clearly marked typical estimate so the chart remains useful. The forecast is recomputed on every load.
"""

import math
from statistics import median

PRIORITY_RANK = {"high": 0, "normal": 1, "low": 2}
MIN_SAMPLES = 3
TYPICAL_MINUTES = 30
LANE_NAMES = {"claude": "Claude", "codex": "Codex", "antigravity": "Antigravity", "deepseek": "DeepSeek"}
REQUIREMENT_LABELS = {"dieter_connector": "Dieter access", "pc_repo": "a repo on your PC"}
KINDS = ("ready", "waiting", "blocked", "watching", "held")


def _durations(values):
    """Return usable completed-build durations; live history can include unfinished rows."""
    durations = []
    for value in values or ():
        try:
            duration = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(duration) and duration > 0:
            durations.append(duration)
    return durations


def lanes_for(report):
    """Which lanes could take this report (any eligible lane may; none is reserved)."""
    if report.get("execution_requirements"):
        return ["codex"]
    pinned = (report.get("builder_lane") or "").lower()
    if pinned in LANE_NAMES:
        return [pinned]
    # Antigravity is pull-only: unassigned work is eligible at claim time, but is not promised to that lane.
    return ["claude", "codex"]


def classify(reports, running_report_ids=(), waits=None):
    """Sort active reports into running / ready / waiting / blocked / watching / held, once each, with a reason.

    waits maps a report id to why the picker won't start it now (Builds.report_wait_reason). A report that would
    otherwise be ready but is held that way shows as held, with that reason, instead of being forecast as next
    (Studio #219): an open pull request, a build that found nothing to build, two failures in a row."""
    waits = {int(k): v for k, v in (waits or {}).items() if v}
    running_report_ids = {int(n) for n in running_report_ids if n}
    active_ids = {int(r["id"]) for r in reports}
    rows = []
    for report in reports:
        rid = int(report["id"])
        deps = [int(n) for n in report.get("blocked_by") or []]
        if rid in running_report_ids:
            kind, reason = "running", "running now"
        elif report.get("status") == "watching":
            kind, reason = "watching", "watching until it has run for a while"
        elif report.get("status") in ("waiting", "ready_for_review") or report.get("open_questions"):
            kind, reason = "blocked", "waiting on you"
        elif deps:
            kind = "waiting"
            reason = "waiting on " + ", ".join(f"#{n}" for n in deps)
            if not any(n in active_ids for n in deps):
                reason += " (not in the queue)"
        elif rid in waits:
            kind, reason = "held", waits[rid]
        else:
            kind, reason = "ready", "ready"
        requirements = [r for r in report.get("execution_requirements") or [] if r in REQUIREMENT_LABELS]
        rows.append({"id": rid, "title": report.get("title") or f"Report #{rid}", "kind": kind, "reason": reason,
                     "status": report.get("status_label") or str(report.get("status") or "open").replace("_", " ").title(),
                     "runner": "Codex on your PC" if requirements else "Claude or Codex",
                     "needs": " and ".join(REQUIREMENT_LABELS[r] for r in requirements),
                     "priority": report.get("priority") or "normal", "depends_on": deps,
                     "area": report.get("area") or "", "lanes": [LANE_NAMES[x] for x in lanes_for(report)],
                     "lane_keys": lanes_for(report), "url": f"/apps/issues/{rid}"})
    rows.sort(key=lambda r: (PRIORITY_RANK.get(r["priority"], 1), r["id"]))
    counts = {k: sum(1 for r in rows if r["kind"] == k) for k in ("running",) + KINDS}
    return {"items": rows, "counts": counts}


def estimates(samples):
    """Median minutes per runner, only from at least MIN_SAMPLES observed builds; otherwise None (unknown)."""
    out = {}
    for runner in LANE_NAMES:
        values = _durations((samples or {}).get(runner, []))
        out[runner] = round(median(values)) if len(values) >= MIN_SAMPLES else None
    return out


def forecast(backlog, samples=None, free_lanes=None):
    """A ranked expected dispatch order, with observed or clearly estimated times.

    Walks ready and waiting work in priority order; a build starts after the work it depends on, no two builds in
    one area run together (area lock), and each takes the earliest free eligible lane. free_lanes is how many lanes
    of each runner are free now ({"claude": 2, "codex": 1}).
    """
    est = estimates(samples)
    items = [i for i in backlog["items"] if i["kind"] in ("ready", "waiting")]
    ids = {i["id"] for i in items}
    done, order, pending = {}, [], list(items)
    typical = {}
    for runner in LANE_NAMES:
        observed = _durations((samples or {}).get(runner, []))
        typical[runner] = round(median(observed)) if observed else TYPICAL_MINUTES
    slots = {}
    for runner in LANE_NAMES:
        available = (free_lanes or {}).get(runner) if free_lanes is not None else 1
        if available is None:
            slots[runner] = []
        else:
            free = max(int(available), 0)
            slots[runner] = [0.0] * free or [float(typical[runner])]
    area_free = {}
    while pending:
        # the next item whose dependencies (inside the queue) are already placed, best priority first
        pick = next((i for i in pending if all(d in done for d in i["depends_on"] if d in ids)), None)
        if pick is None:  # a dependency loop: show the rest in order, with no times
            pick = pending[0]
        pending.remove(pick)
        after = max([done[d][1] for d in pick["depends_on"] if d in done] + [0.0])
        start = end = lane = None
        choices = [(max(min(slots[k]), after, area_free.get(pick["area"], 0.0) if pick["area"] else 0.0), k)
                   for k in pick["lane_keys"] if slots.get(k)]
        if choices:
            start, lane = min(choices)
            minutes = est[lane] or typical[lane]
            end = start + minutes
            slots[lane][slots[lane].index(min(slots[lane]))] = end
            if pick["area"]:
                area_free[pick["area"]] = end
        else:
            minutes = None
        done[pick["id"]] = (start, end)
        order.append({"position": len(order) + 1, "id": pick["id"], "title": pick["title"], "url": pick["url"],
                      "priority": pick["priority"], "lanes": pick["lanes"], "status": pick["status"],
                      "runner": pick["runner"], "needs": pick["needs"],
                      "start_minutes": None if start is None else round(start),
                      "minutes": minutes,
                      "lane": LANE_NAMES.get(lane), "estimate": "duration unknown" if not lane else
                      f"about {minutes} min (estimate)", "estimated": lane is None or est[lane] is None,
                      "critical": any(pick["id"] in i["depends_on"] for i in items)})
    return {"order": order, "label": "Forecast: a scenario that changes as work finishes, not a reservation.",
            "estimates_from": MIN_SAMPLES}


def chart(fc, width=600, label_w=60, row_h=26):
    """Dashed forecast bars per lane, from the Now line to the right."""
    bars = [o for o in fc["order"] if o.get("lane") and o.get("start_minutes") is not None and o.get("minutes")]
    if not bars:
        return None
    total = max(o["start_minutes"] + o["minutes"] for o in bars) or 1
    scale = (width - label_w - 8) / total
    lanes = []
    for i, name in enumerate(n for n in LANE_NAMES.values() if any(o["lane"] == n for o in bars)):
        y = i * row_h
        lanes.append({"name": name, "y": y, "bars": [
            {"id": o["id"], "url": o["url"], "x": round(label_w + o["start_minutes"] * scale, 1),
             "w": max(round(o["minutes"] * scale, 1), 6), "y": y + 4,
             "estimated": o.get("estimated", False),
             "title": f"#{o['id']} {o['title']}: {o['estimate']}"} for o in bars if o["lane"] == name]})
    return {"lanes": lanes, "width": width, "height": len(lanes) * row_h, "label_w": label_w, "row_h": row_h,
            "total_minutes": total}


def build(reports, running_report_ids, samples, free_lanes, waits=None):
    backlog = classify(reports, running_report_ids, waits)
    fc = forecast(backlog, samples, free_lanes)
    fc["chart"] = chart(fc)
    return {**backlog, "forecast": fc}
