"""Studio's narrow, read-only conversation surface.

This adapter deliberately exposes no connector, build, or write callbacks.  Provider
entries remain fail-closed until a local worker supplies fresh eligibility evidence.
"""

from __future__ import annotations

import time

from core.conversation import Capability, ConversationError, ConversationService


PROVIDERS = (
    {"id": "codex", "label": "ChatGPT / Codex", "status": "unavailable",
     "model": "Not connected", "billing": "Subscription route not verified",
     "reason": "Local eligibility and no-incremental-billing evidence have not been confirmed."},
    {"id": "claude", "label": "Claude Code", "status": "unverified",
     "model": "Not connected", "billing": "Unverified",
     "reason": "The approved subscription invocation and hosting boundary are not verified."},
    {"id": "antigravity", "label": "Antigravity", "status": "unverified",
     "model": "Not connected", "billing": "Unverified",
     "reason": "The account-login route has not passed the read-only and no-overage gates."},
)


class UnavailableProvider:
    def __init__(self, name: str):
        self.name = name

    def capability(self):
        return Capability(self.name, "not-connected", "unknown", "", time.time(),
                          worker_healthy=False, allowance_available=False)

    def answer(self, request):  # pragma: no cover - admission must always stop first
        raise AssertionError("an unverified provider must never be invoked")


def _question_context(question_id: str) -> str:
    # Imported here to avoid making the shared kernel depend on Studio.
    from .routes import store

    question = store().question(int(question_id))
    if not question or not question.get("open"):
        raise ConversationError("unavailable", "That Studio question is no longer available.")
    options = "; ".join(question.get("options") or []) or "No preset options."
    steps = "; ".join(question.get("steps") or []) or "No separate steps."
    recommendation = question.get("recommended") or "No recommendation."
    why = question.get("recommended_why") or "No reason was supplied."
    return (f"Question: {question['question']}\nContext: {question.get('context') or 'No extra context.'}\n"
            f"Options: {options}\nRecommendation: {recommendation}\nWhy: {why}\nSteps: {steps}")


service = ConversationService(
    {item["id"]: UnavailableProvider(item["id"]) for item in PROVIDERS},
    {"issues": _question_context},
)


def provider_statuses():
    return [dict(item) for item in PROVIDERS]
