"""Model-independent Academy service used by pages and future connectors."""

from .store import AcademyStore


class AcademyService:
    def __init__(self, database): self.store = AcademyStore(database)

    def propose_from_finding(self, skill_id, finding, worker_id):
        return self.store.propose_quest(skill_id, finding, worker_id)

    def submit_assessment(self, evidence_id, reviewer_id, level, reason, **details):
        return self.store.assess(evidence_id, reviewer_id, level, reason, **details)

    def reward_events(self, campaign_id, after_id=0):
        """Stable presentation seam for text today and optional animation later."""
        return self.store.reward_events(campaign_id, after_id)
