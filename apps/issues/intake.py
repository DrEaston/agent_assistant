"""Policy boundary for work filed by assistants through Studio (Studio #139).

Studio #167: duplicate matching compares what each request is about, not the request template ("Sent by ... for
Curtis", the section headings) or a constraints paragraph an assistant repeats on every request, and common English
words never count as shared terms. New reports no longer go after every active report in their area: an order needs
a concrete prerequisite, given with `after`. Two builds in one area still never run at once (the scheduler's area
check and file claims), so that safety stays where it is enforced.
"""

import re
from difflib import SequenceMatcher

from core.studio_areas import area_lock_key

from .store import Invalid

APPROVAL_CLASSES = ("money", "delete", "looks")
EXPENSE_FIELDS = ("purpose", "amount", "currency", "cadence", "alternatives", "necessity")

# Words that say nothing about what a request is for: common English, and the words every request is written with.
STOP_WORDS = frozenset("""
a about above after again all also am an and any are as at be because been before being below between both but by
can could did do does doing done down during each either else even every few for from further get gets had has
have having he her here hers him his how i if in into is it its itself just let like may me might more most must
my no nor not now of off on once only or other our out over own per same she should so some such than that the
their them then there these they this those through to too under until up upon us use used using very via was we
were what when where whether which while who whom why will with within without would yet you your
curtis dieter deeter want wants know works sent request requests please
""".split())

# Lines that are the request template itself, not its content.
TEMPLATE_LINE = re.compile(r"^\s*(?:sent by .{1,40} for curtis\.?|##.*)\s*$", re.IGNORECASE)
DETAILS_HEADING = re.compile(r"^\s*##\s*details\b", re.IGNORECASE)


def _words(value):
    return set(re.findall(r"[a-z0-9]+", str(value or "").lower()))


def _terms(value):
    """The words that can say what a request is about: no common English, no template words, no 1-2 letter bits."""
    return {w for w in _words(value) if len(w) > 2 and w not in STOP_WORDS}


def _core(text):
    """What a request asks for: its text without the template lines. For a templated request (one with a Details
    section), the Details section is left out too: it is where assistants put the same constraints on every request,
    and two requests that only share constraints are not the same work."""
    lines, kept, templated = str(text or "").splitlines(), [], False
    in_details = False
    for line in lines:
        if DETAILS_HEADING.match(line):
            in_details, templated = True, True
            continue
        if line.strip().startswith("##"):
            in_details = False
            templated = True
            continue
        if TEMPLATE_LINE.match(line):
            templated = True
            continue
        if not in_details:
            kept.append(line)
    return "\n".join(kept) if templated else str(text or "")


def _match_reason(title, detail, report):
    proposed_title = re.sub(r"^\[[^]]+\]\s*", "", str(title or "")).lower()
    existing_title = re.sub(r"^\[[^]]+\]\s*", "", str(report.get("title") or "")).lower()
    title_score = SequenceMatcher(None, proposed_title, existing_title).ratio()
    proposed_title_terms = _terms(proposed_title)
    existing_title_terms = _terms(existing_title)
    shared_title_terms = proposed_title_terms & existing_title_terms
    title_overlap = len(shared_title_terms) / max(1, min(len(proposed_title_terms), len(existing_title_terms)))
    proposed_title_parts = re.findall(r"[a-z0-9]+", proposed_title)
    existing_title_parts = re.findall(r"[a-z0-9]+", existing_title)
    title_phrase = SequenceMatcher(None, proposed_title_parts, existing_title_parts).find_longest_match().size
    title_phrase_overlap = title_phrase / max(1, min(len(proposed_title_parts), len(existing_title_parts)))
    proposed = _terms(f"{proposed_title} {_core(detail)}")
    existing = _terms(f"{existing_title} {_core(report.get('raw_feedback', ''))}")
    shared = proposed & existing
    overlap = len(shared) / max(1, min(len(proposed), len(existing)))
    if title_score >= .72:
        return "The titles describe the same change."
    if len(shared_title_terms) >= 3 and title_overlap >= .72:
        return "The titles describe the same change."
    if title_phrase >= 5 and title_phrase_overlap >= .65:
        return "The titles describe the same change."
    if len(shared) >= 5 and overlap >= .6:
        return "The requests use the same distinctive terms: " + ", ".join(sorted(shared)[:8]) + "."
    return ""


def candidates(store, title, detail):
    matches = []
    for report in store.reports("active"):
        reason = _match_reason(title, detail, report)
        if reason:
            matches.append({k: report.get(k) for k in ("id", "title", "area", "status")} | {"reason": reason})
    return matches


def _expense_proposal(value):
    """Validate an incremental expense before Studio can create an approval question."""
    if not isinstance(value, dict):
        raise Invalid("Incremental spending needs an expense_proposal.")
    proposal = {name: str(value.get(name) or "").strip() for name in EXPENSE_FIELDS}
    missing = [name for name, item in proposal.items() if not item]
    if missing:
        raise Invalid("expense_proposal is missing: " + ", ".join(missing) + ".")
    if proposal["cadence"] not in {"one-time", "recurring"}:
        raise Invalid("expense_proposal cadence is one-time or recurring.")
    return proposal


def file_request(store, *, title, detail, area, source, create, add_to=None, new_anyway="",
                 parallel_ok="", needs_ok=(), expense_proposal=None):
    """Classify and atomically create, merge, or reject an assistant-filed request."""
    if isinstance(needs_ok, str):
        needs_ok = [needs_ok]
    needs_ok = list(dict.fromkeys(needs_ok or []))
    unknown = [value for value in needs_ok if value not in APPROVAL_CLASSES]
    if unknown:
        raise Invalid("needs_ok is one or more of: money, delete, looks.")
    expense_proposal = _expense_proposal(expense_proposal) if "money" in needs_ok else None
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
        approvals = store.require_approvals(int(add_to), needs_ok, asked_by=source,
                                            expense_proposal=expense_proposal) if needs_ok else []
        return {"created": False, "merged_into": int(add_to), "matches": matches,
                "pending_approval": [a["approval_class"] for a in approvals],
                "message": f"Added to Studio report #{int(add_to)}; no new report was created."}
    if matches and not str(new_anyway or "").strip():
        return {"created": False, "matches": matches,
                "next_calls": {"add_to": sorted(match_ids), "new_anyway": "Give a one-line reason."},
                "message": "This likely overlaps active work, so Dieter did not create another report."}

    # Studio #167: active work in the same area is reported, not made a prerequisite. Being in the same area is not
    # a dependency: the scheduler already keeps two builds off one area at once, and an automatic order made every
    # new report wait for every unfinished one (including work blocked on a GPU or on Curtis). The filer passes
    # `after` (through the connector) when one report really needs another finished first.
    same_area = [r["id"] for r in store.reports("active")
                 if area_lock_key(r.get("area")) == area_lock_key(area)]

    report_id = create()
    store.save_intake_metadata(report_id, source, str(new_anyway or "").strip(), str(parallel_ok or "").strip())
    approvals = store.require_approvals(report_id, needs_ok, asked_by=source,
                                        expense_proposal=expense_proposal) if needs_ok else []
    return {"created": True, "report_id": report_id, "matches": matches, "after": [],
            "same_area": sorted(same_area),
            "pending_approval": [a["approval_class"] for a in approvals],
            "message": "Sent to Dieter Studio."}
