import tempfile
import unittest

from apps.academy import connector
from apps.academy.service import AcademyService
from apps.academy.store import AcademyStore
from database import Database, reset_current_user_id, set_current_user_id


class Studio205AcademyRewardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.db = Database(self.tmp.name)
        self.db.init()
        self.store = AcademyStore(self.db)
        self.campaign = self.store.create_campaign(1, "academy-rewards", "Academy rewards")
        self.first = self.store.add_skill(self.campaign["id"], "first", "First skill", "Explain it")
        self.second = self.store.add_skill(
            self.campaign["id"], "second", "Second skill", "Apply it", ["first"]
        )

    def tearDown(self):
        if hasattr(self, "user_token"):
            reset_current_user_id(self.user_token)

    def test_assessment_emits_persistent_xp_mastery_and_unlock_rewards(self):
        evidence = self.store.record_evidence(self.first["id"], "learner", "1", "challenge", "answer")
        self.store.assess(evidence, "reviewer", 2, "met rubric")

        rewards = self.store.reward_events(self.campaign["id"])
        self.assertEqual(["xp", "skill_mastered", "skill_unlocked"], [item["reward_type"] for item in rewards])
        self.assertEqual(10, rewards[0]["xp"])
        self.assertEqual("second", rewards[2]["skill_key"])
        self.assertEqual(rewards, AcademyService(self.db).reward_events(self.campaign["id"]))

    def test_reward_event_keys_deduplicate_and_support_animation_cursor(self):
        conn = self.store._conn()
        self.store._emit_reward(conn, self.campaign["id"], "milestone:one", "title", "Careful thinker", "Earned once")
        self.store._emit_reward(conn, self.campaign["id"], "milestone:one", "title", "Careful thinker", "Earned twice")
        self.db._commit()

        rewards = self.store.reward_events(self.campaign["id"])
        self.assertEqual(1, len(rewards))
        self.assertEqual([], self.store.reward_events(self.campaign["id"], rewards[0]["id"]))

    def test_connector_exposes_read_only_reward_stream(self):
        self.db.create_user("academy-rewards@example.test", "Academy", "hash", role="admin")
        user = self.db.get_user_by_email("academy-rewards@example.test")
        self.user_token = set_current_user_id(user["id"])
        campaign = self.store.create_campaign(user["id"], "connector-rewards", "Rewards")
        conn = self.store._conn()
        self.store._emit_reward(conn, campaign["id"], "title:first", "title", "Systems thinker", "Milestone")
        self.db._commit()
        connector.configure(self.db, None)

        result = connector.read_rewards({"campaign_id": campaign["id"]})
        self.assertEqual("Systems thinker", result["rewards"][0]["title"])
        self.assertTrue(connector.tools().tools["academy_reward_events_read"].read_only)


if __name__ == "__main__":
    unittest.main()
