import json
import unittest
from unittest.mock import Mock, patch

from apps.academy import grader
from apps.academy.store import AcademyStore
from core.chat import routes
from scripts.academy_security_campaign import CONTENT


class RubricTests(unittest.TestCase):
    def test_invalid_rubric_dropped_as_a_unit(self):
        for model, checks in [
            (" ", ["a", "b"]), (1, ["a", "b"]), ("x"*1201, ["a", "b"]),
            ("ok", "ab"), ("ok", ["a"]), ("ok", ["a", " "]), ("ok", ["a", 2]),
            ("ok", ["a", "a "]), ("ok", ["a", "b"*241]), ("ok", list("abcdefg")),
        ]:
            data = dict(hints=["h"], rubric=dict(model_answer=model, criteria=checks))
            self.assertEqual({"hints": ["h"]}, AcademyStore.clean_structured(data))

    def test_bundled_answers_match_only_accepted_security_questions(self):
        for chapter in json.loads(CONTENT.read_text(encoding="utf8")):
            quest = dict(chapter, lesson="Legacy", structured_json="{}", disposition="accepted")
            rubric = chapter["structured"]["rubric"]
            self.assertIn(len(rubric["criteria"]), (3, 4))
            self.assertEqual(rubric, grader.material(2, quest)["rubric"])
            self.assertNotIn("rubric", grader.material(1, quest))
            self.assertNotIn("rubric", grader.material(2, dict(quest, challenge="Changed")))
            self.assertFalse(grader.material(2, dict(quest, disposition="proposed")))
            own = dict(rubric, model_answer="New version")
            quest["structured_json"] = json.dumps({"rubric": own})
            self.assertEqual(own, grader.material(2, quest)["rubric"])

    def test_verdict_needs_evidence(self):
        for value in ("Met", "Partial:  ", "Yes: ok", 4):
            data = dict(mastery=2, reason="Clear", misconceptions=[], rubric_results={"check": value})
            self.assertFalse(grader.validate(data, ["check"], 2))

    def test_isolated_subscription_only(self):
        with patch.object(routes, "_ask_companion") as broker, patch.object(routes, "_companion_enabled") as enabled:
            enabled.return_value = False
            self.assertIsNone(routes.subscription_turn(1, "grade"))
            enabled.return_value = True
            broker.capability.return_value = None
            self.assertIsNone(routes.subscription_turn(1, "grade"))
            broker.submit.assert_not_called()
            broker.capability.return_value = dict(models=["test"], worker_id="device")
            routes.subscription_turn(1, "grade")
            broker.submit.assert_called_once_with(1, "chatgpt", "test", [{"role": "user", "text": "grade"}],
                                                  worker_id="device")

    def test_practical_safety_and_review_gates(self):
        store = Mock()
        store.evidence_for.return_value = dict(assessor="", skill_id=2, evidence_type="practical",
                                                answer="example", hints=0)
        prerequisite = dict(id=1, skill_key="safe", safety=True, mastery=2)
        skill = dict(id=2, safety=False, available=True, prerequisites=["safe"], goal="Goal", target_mastery=3)
        store.campaign.return_value = dict(skills=[prerequisite, skill])
        quest = dict(reviewer="reviewer", proposer="author", disposition="accepted", lesson="lesson",
                     challenge="challenge", simulation="simulation", structured_json="{}")
        store.attempt_quest.return_value = quest
        with patch.object(grader, "subscription_turn", return_value=None) as turn:
            grader.grade(store, 1, 1, 1)
            turn.assert_not_called()
            prerequisite["mastery"] = 3
            quest["reviewer"] = "author"
            grader.grade(store, 1, 1, 1)
            turn.assert_not_called()
            quest["reviewer"] = "reviewer"
            grader.grade(store, 1, 1, 1)
            turn.assert_called_once()
        store.assess.assert_not_called()
