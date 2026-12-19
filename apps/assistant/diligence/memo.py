"""One-page Markdown diligence memo, rendered on the server from saved owner data only."""

from __future__ import annotations

from .adapter import research_links, runway_months

SCOPE_NOTE = ("Scope: this memo uses public information (ClinicalTrials.gov and the linked public sources) and is a "
              "paper diligence exercise. It is not investment advice, and no trades are placed.")

NOTE_HEADINGS = (
    ("biology", "Biological mechanism and target validation"),
    ("design_stats", "Trial design, endpoints and statistical red flags"),
    ("financial_context", "Financial, dilution and catalyst context"),
    ("falsification", "Falsification criteria: what would prove me wrong"),
)


def _list(items):
    return "\n".join(f"- {item}" for item in items) if items else "- Not listed"


def _outcome(value):
    return "Met" if value == 1 else "Missed"


def render_memo(trial, notes, calibration):
    """Markdown for one trial. Inputs come from the store for the signed-in owner; nothing else is read."""
    p = trial["protocol"]
    title = p.get("title") or trial["nct_id"]
    heading = f"# {trial['nct_id']}: {title}"
    lines = [heading, ""]
    who = p.get("sponsor") or "Sponsor not listed"
    if trial.get("ticker"):
        who += f" ({trial['ticker']})"
    facts = [who, p.get("status") or "Status not listed", p.get("phase") or "Phase not listed"]
    if p.get("enrollment"):
        facts.append(f"N={p['enrollment']}")
    facts.append(f"Primary completion {p.get('primary_completion') or 'not listed'}")
    lines += ["**" + facts[0] + "** · " + " · ".join(facts[1:]), ""]
    if trial.get("mechanism"):
        lines += [f"Mechanism: {trial['mechanism']}", ""]
    lines += ["## Protocol", "", "Conditions:", _list(p.get("conditions")), "",
              "Interventions:", _list(p.get("interventions")), "",
              "Primary endpoints:", _list(p.get("primary_endpoints")), "",
              "Key secondary endpoints:", _list(p.get("secondary_endpoints")[:5] if p.get("secondary_endpoints") else []), ""]

    lines += ["## Prediction", ""]
    lock, resolution = calibration.get("lock"), calibration.get("resolution")
    if lock:
        size = f", paper size {lock['paper_size']:g}%" if lock.get("paper_size") is not None else ""
        thesis = f", paper thesis {lock['thesis']}" if lock.get("thesis") else ""
        lines += [f"- Locked pre-readout on {lock['locked_at']} UTC: **{lock['verdict']}**, "
                  f"{lock['probability']:g}% probability the primary endpoint is met{thesis}{size}.",
                  f"- Protocol fingerprint at lock: {lock['protocol_hash'][:12]}."]
    else:
        draft = calibration.get("draft") or {}
        if draft.get("verdict") or draft.get("probability") is not None:
            prob = f"{draft['probability']:g}%" if draft.get("probability") is not None else "no probability"
            lines += [f"- Working draft (not locked): {draft.get('verdict') or 'no verdict'}, {prob}."]
        else:
            lines += ["- No prediction recorded yet."]
    if resolution:
        lines += [f"- Outcome: primary endpoint **{_outcome(resolution['outcome'])}**, recorded {resolution['resolved_at']} UTC"
                  f"{' (correction)' if resolution.get('correction_of') else ''}; Brier score {resolution['brier_score']:.3f}."]
        if resolution.get("source_note"):
            lines += [f"- Source: {resolution['source_note']}"]
    lines.append("")

    runway = runway_months(notes.get("cash_m"), notes.get("quarterly_burn_m"))
    if notes.get("cash_m") is not None or notes.get("quarterly_burn_m") is not None:
        parts = []
        if notes.get("cash_m") is not None:
            parts.append(f"cash ${notes['cash_m']:g}M")
        if notes.get("quarterly_burn_m") is not None:
            parts.append(f"quarterly burn ${notes['quarterly_burn_m']:g}M")
        if runway is not None:
            parts.append(f"runway about {runway:.1f} months")
        lines += ["## Financial snapshot", "", "- " + ", ".join(parts), ""]

    for key, label in NOTE_HEADINGS:
        text = (notes.get(key) or "").strip()
        lines += [f"## {label}", "", text or "_No notes yet._", ""]

    lines += ["## Sources", ""] + [f"- [{link['label']}]({link['url']})" for link in research_links(p)]
    lines += ["", "---", "", SCOPE_NOTE, ""]
    return "\n".join(lines)
