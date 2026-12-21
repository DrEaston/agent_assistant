"""Provider-neutral, source-first creation of Social Studio's weekly drafts."""

from dataclasses import dataclass

from core.ai import get_provider
from core.sourced_drafts import Claim, DraftValidationError

from .store import KINDS


@dataclass(frozen=True)
class Candidate:
    kind: str
    text: str
    source_kind: str
    source_url: str
    source_label: str


SCHEMA = {
    "type": "object",
    "properties": {
        "caption": {"type": "string"},
        "claim_indexes": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["caption", "claim_indexes"],
    "additionalProperties": False,
}


class WeeklyDraftService:
    def __init__(self, store, provider=None, candidates=None, notify=None):
        self.store = store
        self.provider = provider
        self.candidates = candidates or (lambda _user_id, _week: [])
        self.notify = notify

    def run(self, user_id, week=None):
        week = week or self.store.week_key()
        candidates = list(self.candidates(user_id, week))
        made = []
        for kind in KINDS:
            existing = self.store.by_slot(user_id, week, kind)
            if existing:
                self.store.clear_skip(user_id, week, kind)
                made.append(existing)
                continue
            safe = [candidate for candidate in candidates if candidate.kind == kind]
            if not safe:
                self.store.skip(user_id, week, kind,
                                "Waiting for an eligible recent source; this will retry automatically.")
                continue
            claims = [Claim(c.text, c.source_kind, c.source_url, c.source_label) for c in safe[:3]]
            styles = self.store.style_preferences(user_id)
            prompt = "\n".join(f"[{i}] {c.text} — {c.source_label} ({c.source_url})" for i, c in enumerate(safe[:3]))
            answer, _usage = (self.provider or get_provider("social")).structured(
                "Draft a concise personal Instagram caption using only the numbered facts. "
                "Return the indexes of every fact used. Never add achievements, health, location, or private details. "
                f"Explicit style preferences: {styles or ['none']}", prompt, SCHEMA,
                name="social_draft", description="A caption and the exact sourced facts it uses")
            indexes = answer.get("claim_indexes") or []
            try:
                selected = [claims[int(index)] for index in indexes]
                if not selected or len(selected) != len(set(indexes)):
                    raise ValueError
                draft = self.store.create(user_id, week, kind, answer.get("caption"), selected)
            except (DraftValidationError, IndexError, TypeError, ValueError):
                self.store.skip(user_id, week, kind, "The draft provider returned prose without a valid source mapping.")
                continue
            self.store.clear_skip(user_id, week, kind)
            made.append(draft)
        if made and self.notify:
            key = f"social-week:{week}"
            # Every weekly alert leads to the same outstanding review queue. Keep the newest representation and
            # retain older rows as dismissed history rather than inflating the actionable count.
            self.notify.dismiss_prefix(user_id, "social-week:", keep_key=key)
            self.notify.post(user_id, "social", key, "Social Studio drafts are ready",
                             url="/apps/social", body="Review, edit, or reject them; nothing is published automatically.",
                             kind="review", push=True)
        return made
