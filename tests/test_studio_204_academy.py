import tempfile, unittest
from database import Database
from database import reset_current_user_id, set_current_user_id
from apps.academy import connector
from apps.academy.store import AcademyStore


class Studio204AcademyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False); self.tmp.close()
        self.db = Database(self.tmp.name); self.db.init(); self.store = AcademyStore(self.db)
        self.campaign = self.store.create_campaign(1, "porsche", "Porsche systems")
        self.first = self.store.add_skill(self.campaign["id"], "feedback", "Feedback", "Explain feedback")
        self.second = self.store.add_skill(self.campaign["id"], "roof", "Roof diagnosis", "Diagnose safely", ["feedback"])

    def tearDown(self):
        if hasattr(self, "user_token"):
            reset_current_user_id(self.user_token)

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

    def test_studio_204_connector_requires_accepted_same_project_research(self):
        self.db.create_user("academy@example.test", "Academy", "test-hash", role="admin")
        user = self.db.get_user_by_email("academy@example.test")
        self.user_token = set_current_user_id(user["id"])
        project_id = self.db.add_project("Porsche")

        class Research:
            status = "in_review"

            def read(inner, task_id):
                return {"task": {"id": task_id, "project_id": project_id, "status": inner.status},
                        "findings": [{"id": 7, "claims": [{"source": "https://example.test/reviewed"}]}]}

        research = Research()
        connector.configure(self.db, research)
        campaign = connector.create_campaign({"project_id": project_id, "title": "Porsche pilot"})["campaign"]
        args = {"campaign_id": campaign["id"], "research_task_id": 7, "skill_key": "feedback",
                "title": "Feedback", "goal": "Explain feedback", "lesson": "Read a synthetic trace.",
                "challenge": "Explain the response.", "simulation": "Synthetic input: t=0 command=0 output=0; t=1 command=10 output=4. Explain the error, likely response, and next safe observation.",
                "worker_id": "researcher"}
        with self.assertRaisesRegex(Exception, "has not passed independent review"):
            connector.propose_quest(args)
        research.status = "accepted"
        proposed = connector.propose_quest(args)
        self.assertIn("https://example.test/reviewed", proposed["quest"]["sources"])
        with self.assertRaisesRegex(Exception, "different reviewer"):
            connector.review_quest({"campaign_id": campaign["id"], "quest_id": proposed["quest"]["id"],
                                    "worker_id": "researcher"})
        connector.review_quest({"campaign_id": campaign["id"], "quest_id": proposed["quest"]["id"],
                                "worker_id": "safety-reviewer"})

    def test_studio_204_connector_records_agent_work_without_mastery(self):
        self.db.create_user("academy-agent@example.test", "Academy", "test-hash", role="admin")
        user = self.db.get_user_by_email("academy-agent@example.test")
        self.user_token = set_current_user_id(user["id"])
        project_id = self.db.add_project("Porsche")
        connector.configure(self.db, None)
        campaign = connector.create_campaign({"project_id": project_id, "title": "Porsche pilot"})["campaign"]
        skill = self.store.add_skill(campaign["id"], "feedback", "Feedback", "Explain feedback")
        connector.record_agent_work({"campaign_id": campaign["id"], "skill_id": skill["id"],
                                     "worker_id": "codex", "summary": "Checked a synthetic trace."})
        after = self.store.campaign(user["id"], campaign["id"])["skills"][0]
        self.assertEqual((0, 0), (after["mastery"], after["xp"]))

    def test_studio_204_connector_direct_quest_still_requires_other_reviewer(self):
        self.db.create_user("academy-direct@example.test", "Academy", "test-hash", role="admin")
        user = self.db.get_user_by_email("academy-direct@example.test")
        self.user_token = set_current_user_id(user["id"])
        project_id = self.db.add_project("Porsche")
        connector.configure(self.db, None)
        campaign = connector.create_campaign({"project_id": project_id, "title": "Porsche pilot"})["campaign"]
        args = {"campaign_id": campaign["id"], "skill_key": "feedback", "title": "Feedback",
                "goal": "Explain feedback", "lesson": "Read a synthetic trace.",
                "challenge": "Explain the response.", "simulation": "Synthetic input: t=0 command=0 output=0; t=1 command=10 output=4. Explain the error, likely response, and next safe observation.",
                "sources": ["https://example.test/control"], "worker_id": "teacher"}
        proposed = connector.propose_quest(args)
        self.assertEqual("proposed", proposed["quest"]["disposition"])
        self.assertIsNone(self.store.campaign(user["id"], campaign["id"])["skills"][0]["quest"])
        queue = connector.read_review_queue({"campaign_id": campaign["id"]})
        self.assertEqual([proposed["quest"]["id"]], [quest["id"] for quest in queue["quests"]])
        self.assertEqual(["https://example.test/control"], queue["quests"][0]["sources"])
        self.assertIn("t=1 command=10", queue["quests"][0]["simulation"])
        with self.assertRaisesRegex(Exception, "different reviewer"):
            connector.review_quest({"campaign_id": campaign["id"], "quest_id": proposed["quest"]["id"],
                                    "worker_id": "teacher"})
        connector.review_quest({"campaign_id": campaign["id"], "quest_id": proposed["quest"]["id"],
                                "worker_id": "safety-reviewer"})
        active = self.store.campaign(user["id"], campaign["id"])["skills"][0]["quest"]
        self.assertEqual("accepted", active["disposition"])
        self.assertEqual([], connector.read_review_queue({"campaign_id": campaign["id"]})["quests"])

    def test_studio_204_review_queue_is_read_only_and_campaign_scoped(self):
        quest = self.store.propose_quest(self.first["id"], {"id": "one", "review_status": "accepted",
            "lesson": "Lesson", "challenge": "Challenge", "simulation": "Simulation"}, "teacher")
        other = self.store.create_campaign(1, "other", "Other")
        other_skill = self.store.add_skill(other["id"], "other", "Other", "Other")
        self.store.propose_quest(other_skill["id"], {"id": "two", "review_status": "accepted",
            "lesson": "Private other lesson", "challenge": "Other", "simulation": "Other"}, "teacher")
        rows = self.store.proposed_quests(self.campaign["id"])
        self.assertEqual([quest["id"]], [row["id"] for row in rows])
        self.assertEqual("proposed", rows[0]["disposition"])

    def test_studio_204_direct_tool_schema_does_not_require_retired_research_task(self):
        quest = connector.tools().tools["academy_quest_propose"]
        self.assertNotIn("research_task_id", quest.required)
        self.assertIn("sources", quest.params)
        self.assertNotIn("independent research", quest.description.lower())
        review_queue = connector.tools().tools["academy_quest_review_queue"]
        self.assertTrue(review_queue.read_only)

    def test_studio_204_campaign_read_serializes_accepted_quest_content(self):
        quest = self.store.propose_quest(self.first["id"], {
            "id": "serialized", "review_status": "accepted", "lesson": "Lesson",
            "challenge": "Challenge", "simulation": "Synthetic input: t=0, command=0, output=0.\n"
            "At t=1, command=10 and output=4. Explain the error and the next safe observation.",
            "sources": ["https://example.test/control"]}, "teacher")
        self.store.review_quest(quest["id"], "reviewer")
        skill = self.store.campaign(1, self.campaign["id"])["skills"][0]
        self.assertIsInstance(skill["quest"], dict)
        self.assertEqual("Lesson", skill["quest"]["lesson"])
        self.assertEqual(["https://example.test/control"], skill["quest"]["sources"])
        self.assertEqual([], skill["prerequisites"])

    def test_studio_204_connector_rejects_instruction_only_simulation(self):
        self.db.create_user("academy-simulation@example.test", "Academy", "test-hash", role="admin")
        user = self.db.get_user_by_email("academy-simulation@example.test")
        self.user_token = set_current_user_id(user["id"])
        project_id = self.db.add_project("Porsche")
        connector.configure(self.db, None)
        campaign = connector.create_campaign({"project_id": project_id, "title": "Porsche pilot"})["campaign"]
        args = {"campaign_id": campaign["id"], "skill_key": "feedback", "title": "Feedback",
                "goal": "Explain feedback", "lesson": "Lesson", "challenge": "Challenge",
                "simulation": "Use the supplied synthetic trace.", "worker_id": "teacher"}
        with self.assertRaisesRegex(Exception, "complete synthetic exercise"):
            connector.propose_quest(args)

    def test_studio_204_independent_evidence_queue_and_assessment(self):
        self.db.create_user("academy-review@example.test", "Academy", "test-hash", role="admin")
        user = self.db.get_user_by_email("academy-review@example.test")
        self.user_token = set_current_user_id(user["id"])
        project_id = self.db.add_project("Porsche")
        connector.configure(self.db, None)
        campaign = connector.create_campaign({"project_id": project_id, "title": "Porsche pilot"})["campaign"]
        skill = self.store.add_skill(campaign["id"], "feedback", "Feedback", "Explain feedback")
        evidence_id = self.store.record_evidence(skill["id"], "learner", str(user["id"]),
                                                 "challenge", "The output lags the command.")
        queue = connector.read_evidence_queue({"campaign_id": campaign["id"]})
        self.assertEqual([evidence_id], [item["evidence_id"] for item in queue["evidence"]])
        result = connector.assess_evidence({
            "campaign_id": campaign["id"], "evidence_id": evidence_id, "worker_id": "independent-reviewer",
            "mastery": 2, "reason": "Explains the observed error independently.",
            "rubric_results": {"observes_error": True}, "misconceptions": ["No stopping rule"],
            "review_on": "2027-01-15"})
        self.assertEqual((2, 10), (result["mastery"], result["xp"]))
        self.assertEqual([], connector.read_evidence_queue({"campaign_id": campaign["id"]})["evidence"])
        with self.assertRaisesRegex(Exception, "already been assessed"):
            connector.assess_evidence({"campaign_id": campaign["id"], "evidence_id": evidence_id,
                                       "worker_id": "another-reviewer", "mastery": 3, "reason": "Again"})

    def test_studio_204_evidence_tools_are_scoped_and_review_only(self):
        academy_tools = connector.tools().tools
        self.assertTrue(academy_tools["academy_evidence_review_queue"].read_only)
        self.assertIn("rubric_results", academy_tools["academy_evidence_assess"].params)
        self.assertNotIn("answer", academy_tools["academy_evidence_assess"].params)
