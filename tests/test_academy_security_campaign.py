import json
import re
import unittest
from unittest.mock import patch

from apps.academy import connector, presentation
from apps.academy.store import AcademyStore
from database import Database, reset_current_user_id, set_current_user_id
from scripts.academy_security_campaign import proposals


class SecurityCampaignTests(unittest.TestCase):
    def setUp(self):
        db = Database(":memory:")
        self.addCleanup(db.connect().close)
        self.addCleanup(reset_current_user_id, set_current_user_id(1))
        state = patch.dict(connector._state, db=db, research=None)
        state.start()
        self.addCleanup(state.stop)
        store = AcademyStore(db)
        store.create_campaign(1, "other", "Other")
        for i in range(6):
            store.add_skill(1, str(i), "Other", "Other")
        store.create_campaign(1, "security", "Security for AI-Coded Systems")
        for i in range(7, 12):
            store.add_skill(2, f"key-{i}", f"Chapter {i-6}", "Explain the risk",
                            [] if i == 7 else [f"key-{i-1}"], safety=True)
        db.connect().execute("UPDATE academy_skills SET xp=5, mastery=1 WHERE id=7")
        db._commit()
        self.campaign = connector.read_campaign({"campaign_id": 2})["campaign"]
        self.payloads = proposals(self.campaign, "author")

    def test_connected_story_and_glossary_before_first_use(self):
        required = [{"SSRF", "IAM"}, {"Prompt injection", "Lethal trifecta"},
                    {"IDOR", "RLS"}, {"OAuth"}, {"ZDR", "BAA"}]
        bridges = ["sleep article", "chart 42", "41", "troubleshooting file"]
        for index, payload in enumerate(self.payloads):
            data = payload["structured"]
            with self.subTest(chapter=index + 1):
                self.assertEqual(AcademyStore.clean_structured(data), data)
                terms = {entry["term"]: entry["plain"] for entry in data["terms"]}
                self.assertTrue(required[index] <= terms.keys())
                self.assertTrue(3 <= len(terms) <= presentation.MAX_CHIPS)
                for definition in terms.values():
                    self.assertRegex(definition, r"^[^.!?]+[.]$")
                    self.assertLessEqual(len(definition.split()), 25)
                for field in ("model", "stakes", "link"):
                    self.assertTrue(data["epitome"][field])
                if index:
                    bridge = bridges[index - 1]
                    self.assertIn(bridge, self.payloads[index - 1]["structured"]["slides"][-1]["body"])
                    self.assertIn(bridge, data["epitome"]["link"])
                for term in set.union(*required):
                    pattern = re.compile(rf"\b{term}\b", re.I)
                    self.assertNotRegex(" ".join(data["epitome"].values()), pattern)
                    if pattern.search(payload["lesson"]):
                        self.assertIn(term, terms)
                for term in required[index]:
                    self.assertIn(term.lower(), payload["lesson"].lower())

    def test_short_rendered_lessons_with_practice(self):
        for payload in self.payloads:
            data = payload["structured"]
            view = presentation.lesson_view({**payload, "quest": {
                **payload, "structured_json": json.dumps(data)}})
            self.assertEqual(view["terms"], data["terms"])
            self.assertEqual(len(view["slides"]), len(data["slides"]))
            for slide in data["slides"]:
                self.assertLessEqual(len((slide["title"] + " " + slide["body"]).split()), 70)
            self.assertIn("<svg", view["diagram"])
            self.assertEqual(data["visual"]["kind"], "flow")
            self.assertIn("Deeter", view["contrast"]["breaks"])
            self.assertTrue(view["contrast"]["stops"])
            self.assertTrue(view["check"]["explanation"])
            self.assertTrue(view["check"]["options"][view["check"]["answer"]])
            self.assertEqual(len(data["hints"]), 3)
            self.assertTrue(view["challenge_blocks"])
            self.assertGreaterEqual(len(payload["simulation"]), 100)

    def test_upgrade_is_repeatable_and_only_proposes(self):
        old = connector.propose_quest({**self.payloads[0], "quest_version": 1,
                                       "lesson": "Earlier draft", "structured": {}})
        before = connector.read_campaign({"campaign_id": 2})
        for _ in range(2):
            for payload in self.payloads:
                connector.propose_quest(payload)
        queue = connector.read_review_queue({"campaign_id": 2})["quests"]
        self.assertEqual(len(queue), 6)
        self.assertEqual(queue[0]["id"], old["quest"]["id"])
        self.assertEqual([q["skill_id"] for q in queue[1:]], list(range(7, 12)))
        for quest, payload in zip(queue[1:], self.payloads):
            self.assertEqual(json.loads(quest["structured_json"]), payload["structured"])
            self.assertEqual(quest["proposer"], "author")
            self.assertEqual(quest["disposition"], "proposed")
            self.assertEqual(quest["reviewer"], "")
        self.assertEqual(before, connector.read_campaign({"campaign_id": 2}))
        self.assertEqual(connector.read_review_queue({"campaign_id": 1})["quests"], [])

    def test_no_guessing_keys_or_author(self):
        for change in ({"id": 1}, {"title": "Other"}, {"skills": self.campaign["skills"][:-1]}):
            with self.assertRaises(ValueError):
                proposals({**self.campaign, **change}, "author")
        with self.assertRaises(ValueError):
            proposals(self.campaign, " ")
