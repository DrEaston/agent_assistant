"""Deterministic and optional structured-AI advice for Studio's held reports."""

import re

ACTIONS = {"queue", "close", "park", "keep"}
SHIPPED = re.compile(r"\b(merged|shipped|live|superseded|duplicate|replaced by|ready to check)\b", re.I)
CAPABILITY = re.compile(r"\b(gpu|local pc|pc_repo|missing runner|no runner|capabilit)\b", re.I)


def _recent(report):
    return " ".join(str(row.get("summary") or "") for row in (report.get("history") or [])[-5:])


def deterministic(reports, lookup):
    """Return review proposals without network calls or mutations."""
    proposals = []
    for report in reports:
        status = report.get("status") or "open"
        history = _recent(report)
        requirements = report.get("execution_requirements") or []
        after = [int(n) for n in report.get("after") or []]
        blockers = [lookup.get(n) for n in after]
        cleared = [r for r in blockers if r and r.get("status") in ("done", "watching")]

        if status == "watching":
            action, checked, reason = "keep", False, "Watching is a real-world check, so leave it parked."
        elif requirements and CAPABILITY.search(" ".join(requirements) + " " + history):
            action, checked, reason = "park", False, "Its recent work needs runner capabilities that are not currently available."
        elif status == "ready_for_review" and SHIPPED.search(history):
            action, checked, reason = "close", True, "Recent history says the change shipped or was superseded and it is ready to check."
        elif after and len(cleared) == len(after) and status in ("open", "triaged", "in_progress"):
            action, checked = "queue", True
            reason = "Every after-dependency is Done or Watching, so none needs to hold the queue."
        else:
            action, checked, reason = "keep", False, "There is not enough deterministic evidence to change it."
        proposals.append({"id": int(report["id"]), "title": report.get("title") or "Untitled",
                          "status": report.get("status_label") or status.replace("_", " ").title(),
                          "action": action, "checked": checked, "reason": reason, "source": "Pre-check"})
    return proposals


def ai_review(reports, provider):
    schema = {"type": "object", "additionalProperties": False, "properties": {"proposals": {
        "type": "array", "items": {"type": "object", "additionalProperties": False,
        "properties": {"report_id": {"type": "integer"},
                       "action": {"type": "string", "enum": sorted(ACTIONS)},
                       "reason": {"type": "string"}},
        "required": ["report_id", "action", "reason"]}}}, "required": ["proposals"]}
    allowed = {int(r["id"]): r for r in reports}
    payload = [{"id": int(r["id"]), "title": r.get("title") or "", "status": r.get("status") or "",
                "after": r.get("after") or [], "blocked_by": r.get("blocked_by") or [],
                "execution_requirements": r.get("execution_requirements") or [],
                "recent_history": [str(h.get("summary") or "")[:500] for h in (r.get("history") or [])[-5:]]}
               for r in reports]
    answer, usage = provider.structured(
        "Review held Studio reports. Be conservative. Keep means no change. Never infer approval or bypass a gate.",
        str(payload), schema, name="studio_triage", description="Propose held-report triage actions")
    out = []
    for item in answer.get("proposals") or []:
        report = allowed.get(item.get("report_id"))
        action = item.get("action")
        if not report or action not in ACTIONS:
            continue
        out.append({"id": int(report["id"]), "title": report.get("title") or "Untitled",
                    "status": report.get("status_label") or report.get("status", "").title(),
                    "action": action, "checked": False,
                    "reason": str(item.get("reason") or "AI review gave no reason.")[:500], "source": "AI review"})
    return out, usage
