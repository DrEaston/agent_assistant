import tempfile, unittest
from database import Database
from apps.academy.store import AcademyStore


class Studio204AcademyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False); self.tmp.close()
        self.db = Database(self.tmp.name); self.store = AcademyStore(self.db)
        self.campaign = self.store.create_campaign(1, "porsche", "Porsche systems")
        self.first = self.store.add_skill(self.campaign["id"], "feedback", "Feedback", "Explain feedback")
        self.second = self.store.add_skill(self.campaign["id"], "roof", "Roof diagnosis", "Diagnose safely", ["feedback"])

    def test_studio_204_reviewed_finding_deduplicates_and_requires_other_reviewer(self):
        finding = {"id": 8, "version": 1, "review_status": "accepted", "lesson": "Lesson", "challenge": "Case", "simulation": "Trace"}
        one = self.store.propose_quest(self.first["id"], finding, "researcher")
        two = self.store.propose_quest(self.first["id"], finding, "researcher")
        self.assertEqual(one["id"], two["id"])
        with self.assertRaises(ValueError): self.store.review_quest(one["id"], "researcher")
        self.store.review_quest(one["id"], "reviewer")
        with self.assertRaises(ValueError): self.store.propose_quest(self.first["id"], {**finding, "id": 9, "review_status": "draft"}, "researcher")

    def test_studio_204_prior_knowledge_unlocks_prerequisite_and_awards_small_xp(self):
        before = self.store.campaign(1, self.campaign["id"]); self.assertFalse(before["skills"][1]["available"])
        evidence = self.store.record_evidence(self.first["id"], "learner", "1", "explanation", "answer")
        self.store.assess(evidence, "independent-reviewer", 2, "Prior knowledge demonstrated", misconceptions=["one"], review_on="2027-01-15")
        after = self.store.campaign(1, self.campaign["id"])
        self.assertEqual((2, 5), (after["skills"][0]["mastery"], after["skills"][0]["xp"]))
        self.assertTrue(after["skills"][1]["available"])

    def test_studio_204_agent_work_never_changes_mastery_or_xp(self):
        evidence = self.store.record_evidence(self.first["id"], "agent", "worker", "practical", "agent result")
        with self.assertRaises(ValueError): self.store.assess(evidence, "reviewer", 4, "done")
        skill = self.store.campaign(1, self.campaign["id"])["skills"][0]
        self.assertEqual((0, 0), (skill["mastery"], skill["xp"]))

    def test_studio_204_pilot_simulation_has_no_purchase_or_vehicle_write(self):
        finding = {"id": "pilot-feedback", "review_status": "accepted", "lesson": "Read a synthetic response.",
                   "challenge": "Explain the trace.", "simulation": "Use the supplied synthetic trace.", "sources": ["reviewed:203"]}
        quest = self.store.propose_quest(self.first["id"], finding, "researcher"); self.store.review_quest(quest["id"], "safety-reviewer")
        active = self.store.campaign(1, self.campaign["id"])["skills"][0]["quest"]
        self.assertIn("synthetic", active["simulation"]); self.assertNotIn("purchase", active["simulation"].lower()); self.assertNotIn("flash", active["simulation"].lower())
