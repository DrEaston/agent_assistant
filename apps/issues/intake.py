"""Policy boundary for work filed by assistants through Studio (Studio #139)."""

import re
from difflib import SequenceMatcher

from .store import Invalid

APPROVAL_CLASSES = ("money", "delete", "looks")


def _words(value):
    return set(re.findall(r"[a-z0-9]+", str(value or "").lower()))


def _match_reason(title, detail, report):
    proposed_title = re.sub(r"^\[[^]]+\]\s*", "", str(title or "")).lower()
    existing_title = re.sub(r"^\[[^]]+\]\s*", "", str(report.get("title") or "")).lower()
    title_score = SequenceMatcher(None, proposed_title, existing_title).ratio()
    proposed_title_words = _words(proposed_title)
    existing_title_words = _words(existing_title)
    shared_title_words = proposed_title_words & existing_title_words
    title_overlap = len(shared_title_words) / max(1, min(len(proposed_title_words), len(existing_title_words)))
    proposed_title_parts = re.findall(r"[a-z0-9]+", proposed_title)
    existing_title_parts = re.findall(r"[a-z0-9]+", existing_title)
    title_phrase = SequenceMatcher(None, proposed_title_parts, existing_title_parts).find_longest_match().size
    title_phrase_overlap = title_phrase / max(1, min(len(proposed_title_parts), len(existing_title_parts)))
    proposed = _words(f"{title} {detail}")
    existing = _words(f"{report.get('title', '')} {report.get('raw_feedback', '')}")
    overlap = len(proposed & existing) / max(1, min(len(proposed), len(existing)))
    if title_score >= .72:
        return "The titles describe the same change."
    if len(shared_title_words) >= 5 and title_overlap >= .72:
        return "The titles describe the same change."
    if title_phrase >= 5 and title_phrase_overlap >= .65:
        return "The titles describe the same change."
    if len(proposed & existing) >= 4 and overlap >= .68:
        return "The requests use the same distinctive terms."
    return ""


def candidates(store, title, detail):
    matches = []
    for report in store.reports("active"):
        reason = _match_reason(title, detail, report)
        if reason:
            matches.append({k: report.get(k) for k in ("id", "title", "area", "status")} | {"reason": reason})
    return matches


def file_request(store, *, title, detail, area, source, create, add_to=None, new_anyway="",
                 parallel_ok="", needs_ok=()):
    """Classify and atomically create, merge, or reject an assistant-filed request."""
    if isinstance(needs_ok, str):
        needs_ok = [needs_ok]
    needs_ok = list(dict.fromkeys(needs_ok or []))
    unknown = [value for value in needs_ok if value not in APPROVAL_CLASSES]
    if unknown:
        raise Invalid("needs_ok is one or more of: money, delete, looks.")
    if new_anyway and not str(new_anyway).strip():
        raise Invalid("new_anyway needs a one-line reason.")
    if parallel_ok is not None and parallel_ok != "" and not str(parallel_ok).strip():
        raise Invalid("parallel_ok needs a one-line reason.")

    matches = candidates(store, title, detail)
    match_ids = {m["id"] for m in matches}
    if add_to is not None:
        if int(add_to) not in match_ids:
            raise Invalid("add_to must name one of the active duplicate candidates.")
        store.db.append_app_feedback_report_action(int(add_to), "note", detail)
        approvals = store.require_approvals(int(add_to), needs_ok, asked_by=source) if needs_ok else []
        return {"created": False, "merged_into": int(add_to), "matches": matches,
                "pending_approval": [a["approval_class"] for a in approvals],
                "message": f"Added to Studio report #{int(add_to)}; no new report was created."}
    if matches and not str(new_anyway or "").strip():
        return {"created": False, "matches": matches,
                "next_calls": {"add_to": sorted(match_ids), "new_anyway": "Give a one-line reason."},
                "message": "This likely overlaps active work, so Dieter did not create another report."}

    same_area = [r for r in store.reports("active") if str(r.get("area") or "").casefold() == str(area).casefold()]
    after = [r["id"] for r in reversed(same_area)]
    if str(parallel_ok or "").strip():
        if same_area:
            raise Invalid("parallel_ok cannot bypass a shared-area collision; keep the automatic order.")
        after = []

    report_id = create()
    store.save_intake_metadata(report_id, source, str(new_anyway or "").strip(), str(parallel_ok or "").strip())
    if after:
        store.set_order(report_id, after=after)
    approvals = store.require_approvals(report_id, needs_ok, asked_by=source) if needs_ok else []
    return {"created": True, "report_id": report_id, "matches": matches, "after": after,
            "pending_approval": [a["approval_class"] for a in approvals],
            "message": "Sent to Dieter Studio."}
