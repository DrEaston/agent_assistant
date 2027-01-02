"""External prerequisites named by a project reply (Studio #521). Store only kinds and numbers."""

import re
import time

_WAIT = (r"\b(?:wait(?:s|ing)? (?:for|on|until)|blocked (?:by|on|until)|depends? on|"
         r"pending|after|once|when|until|await(?:s|ing)?)\s+(?:the |a )?")
_LAB = re.compile(
    r"\blab (?:is |remains )?(?:still )?(?:busy|occupied|declined|refused)\b|"
    r"\b(?:when|once|until|after) (?:the )?lab (?:is |becomes |gets )?(?:free|available|idle)\b|"
    r"\b(?:when|once|until|after) (?:the )?lab frees up\b|"
    r"\b(?:wait(?:s|ing)? (?:on|for)|blocked (?:by|on)) (?:the )?lab\b", re.I)
_DEPENDENCY = re.compile(
    _WAIT + r"(?:(?:review and )?(?:review|merge) (?:of )?)?"
    r"(?:(?:(?P<report>studio(?: report)?|report)|pr|pull request)\s*#?|#)\s*(?P<number>\d{1,6})\b",
    re.I)


def dependencies(reply, project=None):
    """Recognize a wait, not an incidental PR, completed action or report mentioned earlier in the reply."""
    project = project if isinstance(project, dict) else {}
    found = set()
    for value in (reply, project.get("waiting_note"), project.get("note")):
        text = " ".join(str(value or "").replace("*", "").split())
        if _LAB.search(text):
            found.add("lab")
        for match in _DEPENDENCY.finditer(text):
            # A bare "waits on #N" refers to a PR. Studio references name the report explicitly.
            kind = "report" if match["report"] else "pr"
            found.add(f"{kind}:{int(match['number'])}")
    return ",".join(sorted(found))


def lab_busy(conn, user_id):
    """Read the owner's reservations without expiring runs or starting a campaign on a status request."""
    from .lab_store import STALE_QUEUE_SECONDS

    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('lab_runs','lab_campaigns')")}
    if not tables:
        return True  # No Lab state available to confirm that the slot was released.
    if "lab_campaigns" in tables and conn.execute(
            "SELECT 1 FROM lab_campaigns WHERE user_id=? AND state IN ('running','paused','queued') LIMIT 1",
            (user_id,)).fetchone():
        return True
    return "lab_runs" in tables and bool(conn.execute(
        "SELECT 1 FROM lab_runs WHERE user_id=? AND (state='running' OR "
        "(state='queued' AND (campaign_id IS NOT NULL OR created_at IS NULL OR created_at>=?))) LIMIT 1",
        (user_id, time.time() - STALE_QUEUE_SECONDS)).fetchone())
