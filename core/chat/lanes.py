"""Stable builder lane identities shared by Studio and scheduler runners."""

import re
import time

CLAUDE = "claude"
CODEX = "codex"
DEEPSEEK = "deepseek"
ANTIGRAVITY = "antigravity"
CLAUDE_DUET = "claude_duet"

LABELS = {
    CLAUDE: "Claude",
    CODEX: "Codex",
    DEEPSEEK: "DeepSeek",
    ANTIGRAVITY: "Antigravity",
    CLAUDE_DUET: "Claude Duet",
}
LANES = tuple(LABELS)

PROVIDERS = {
    CLAUDE: {
        "key": CLAUDE, "label": "Claude", "gets_work": "dispatched", "slots": 1, "switch": "on",
        "capabilities": ("dieter_repo",),
    },
    CODEX: {
        "key": CODEX, "label": "Codex", "gets_work": "claims", "slots": 2, "switch": "on",
        "capabilities": ("dieter_repo", "on_pc"),
    },
    DEEPSEEK: {
        "key": DEEPSEEK, "label": "DeepSeek", "gets_work": "claims", "slots": 1, "switch": "on",
        "capabilities": ("dieter_repo",),
    },
    ANTIGRAVITY: {
        "key": ANTIGRAVITY, "label": "Antigravity", "gets_work": "claims", "slots": 2, "switch": "on",
        "capabilities": ("dieter_repo",),
    },
    CLAUDE_DUET: {
        "key": CLAUDE_DUET, "label": "Claude Duet", "gets_work": "claims", "slots": 1, "switch": "on",
        "capabilities": ("dieter_repo", "dieter_connector"),
    },
}


def antigravity_company(model):
    """Match the standalone worker's CLI IDs. Never classify display or configured labels."""
    if not isinstance(model, str) or len(model) > 47 or not re.fullmatch(r"[a-z]+-[a-z0-9][a-z0-9.-]*", model):
        return ""
    return {"gemini": "google", "claude": "anthropic", "gpt": "openai"}.get(model.partition("-")[0], "")


def antigravity_review_limits(pr, attempts):
    """Exclude the lane plus all observed builder companies, including across retries."""
    companies = {CLAUDE: "anthropic", CLAUDE_DUET: "anthropic", CODEX: "openai", DEEPSEEK: "deepseek"}
    excluded = {ANTIGRAVITY}
    builders = set()
    unknown = False
    for lane, model in attempts:
        company = antigravity_company(model) if lane == ANTIGRAVITY else companies.get(lane)
        if not company:
            unknown = True
        else:
            builders.add(company)
    excluded.update(lane for lane, company in companies.items() if company in builders)
    return {"pull_request": pr, "excluded_lanes": sorted(excluded),
            "excluded_companies": sorted(builders), "identity_unknown": unknown}


def label(key):
    text = str(key or "").strip()
    if not text:
        return ""
    canonical = LABELS.get(text.lower())
    if canonical is not None:
        return canonical
    return text.replace("_", " ").title()


def _lane_of_build(build):
    lane = str(build.get("builder_lane") or "").strip().lower()
    if lane in PROVIDERS:
        return lane
    model = str(build.get("model") or "").strip().lower()
    if model in PROVIDERS:
        return model
    return CODEX if build.get("claimed_by_worker") else CLAUDE


def desktop_lanes_snapshot(pipeline, lab=None, now=None):
    """Build a compact, read-only snapshot of all build lanes, PC slots, queue items, and Lab GPU state."""
    ts = float(now if now is not None else time.time())
    active_builds = list((pipeline or {}).get("active_builds") or [])
    pauses = (pipeline or {}).get("pauses") or {}
    machines = list((pipeline or {}).get("machines") or [])

    working_by_lane = {k: [] for k in (CODEX, CLAUDE, ANTIGRAVITY, DEEPSEEK, CLAUDE_DUET)}
    queued = []
    for build in active_builds:
        status = str(build.get("status") or "")
        item = {
            "build_id": build.get("build_id"),
            "report_id": build.get("report_id"),
            "title": str(build.get("title") or "")[:90],
            "worker": str(build.get("claimed_by_worker") or ""),
            "status": status,
            "elapsed_min": max(0, int((ts - float(build.get("created_at") or ts)) // 60)),
        }
        if status == "queued":
            item["lane"] = str(build.get("builder_lane") or "") or "any"
            queued.append(item)
        else:
            lane_key = _lane_of_build(build)
            working_by_lane.setdefault(lane_key, []).append(item)

    codex_machine_slots = sum(int(m.get("capacity") or 0) for m in machines)
    lane_rows = []
    for key in (CODEX, CLAUDE, ANTIGRAVITY, DEEPSEEK, CLAUDE_DUET):
        info = PROVIDERS[key]
        active = working_by_lane.get(key, [])
        pause_info = pauses.get(key) or {}
        paused = bool(pause_info.get("paused_until"))
        slots_total = codex_machine_slots if (key == CODEX and codex_machine_slots > 0) else int(info["slots"])
        slots_busy = len(active)
        state = "running" if slots_busy > 0 else ("paused" if paused else "idle")
        lane_rows.append({
            "key": key,
            "label": info["label"],
            "slots_total": max(slots_total, slots_busy),
            "slots_busy": slots_busy,
            "paused": paused,
            "status": state,
            "active": active,
        })

    machine_rows = []
    for m in machines:
        slots = []
        for s in (m.get("slots") or []):
            slots.append({
                "worker_id": str(s.get("worker_id") or ""),
                "slot": int(s.get("slot") or 0),
                "build_id": s.get("build_id"),
                "idle_reason": str(s.get("idle_reason") or "")[:140],
            })
        machine_rows.append({
            "machine": str(m.get("machine") or ""),
            "capacity": int(m.get("capacity") or len(slots)),
            "slots": slots,
        })

    lab_summary = {
        "paired": False,
        "companion_version": 0,
        "busy": False,
        "active_recipe": "",
        "active_stage": "",
        "progress": 0,
        "queue_count": 0,
        "last_completed": "",
    }
    if isinstance(lab, dict):
        runs = list(lab.get("runs") or [])
        running = next((r for r in runs if str(r.get("state") or "") in ("running", "starting", "claimed")), None)
        last_done = next((r for r in runs if str(r.get("state") or "") == "completed"), None)
        lab_summary.update({
            "paired": bool(lab.get("paired")),
            "companion_version": int(lab.get("companion_version") or 0),
            "busy": bool(lab.get("busy") or running),
            "active_recipe": str((running or {}).get("recipe") or ""),
            "active_stage": str((running or {}).get("stage") or ""),
            "progress": int((running or {}).get("progress") or 0),
            "queue_count": len(lab.get("queued_campaigns") or []),
            "last_completed": str((last_done or {}).get("recipe") or ""),
        })

    return {
        "ok": True,
        "generated_at": ts,
        "lanes": lane_rows,
        "machines": machine_rows,
        "queued": queued,
        "lab": lab_summary,
    }
