import unittest

from core.memory import decisions
from core.memory.updates import UpdateStore
from tests.test_memory import StoreCase


class MemoryDecisionTests(StoreCase):
    def test_studio_083_records_memory_decisions_and_human_corrections(self):
        note = self.store.remember("Likes made-up ridge walks", source="chatgpt")
        self.store.remember("Likes made-up ridge walks", source="claude")
        self.store.search("ridge")
        with self.page():
            self.store.edit(note["id"], "Likes made-up hill walks")

        events = decisions.list_events(self.db)
        self.assertEqual([e["action"] for e in events], ["corrected", "retrieved", "merged", "saved"])
        self.assertEqual(events[-1]["source"], "chatgpt")
        self.assertEqual(events[0]["source"], "you")
        self.assertEqual(events[0]["corrects_decision_id"], events[2]["id"])
        self.assertNotIn("ridge", events[0]["details"])
        columns = [r[1] for r in self.db.connect().execute("PRAGMA table_info(dieter_memory_decisions)")]
        self.assertNotIn("text", columns)

    def test_studio_084_revision_links_to_the_decision_it_corrects(self):
        note = self.store.remember("A made-up earlier preference", source="chatgpt")
        original = decisions.list_events(self.db)[0]

        self.store.revise(note["id"], "A made-up corrected preference")

        correction = decisions.list_events(self.db)[0]
        self.assertEqual(correction["action"], "replaced")
        self.assertEqual(correction["corrects_decision_id"], original["id"])

    def test_existing_decision_table_is_upgraded_additively(self):
        conn = self.db.connect()
        conn.executescript(decisions.SCHEMA)
        self.assertNotIn("corrects_decision_id", [r[1] for r in conn.execute(
            "PRAGMA table_info(dieter_memory_decisions)")])

        decisions.record(self.db, "saved", 1)

        self.assertIn("corrects_decision_id", [r[1] for r in conn.execute(
            "PRAGMA table_info(dieter_memory_decisions)")])

    def test_model_and_conversation_provenance_are_kept_per_user(self):
        provider = decisions.MODEL_PROVIDER.set("anthropic")
        model = decisions.MODEL_NAME.set("example-model")
        provenance = decisions.PROVENANCE.set({"kind": "conversation", "conversation_ids": [41, 42]})
        try:
            self.store.learn("A made-up durable preference", "about", "standard")
        finally:
            decisions.PROVENANCE.reset(provenance)
            decisions.MODEL_NAME.reset(model)
            decisions.MODEL_PROVIDER.reset(provider)

        event = decisions.list_events(self.db)[0]
        self.assertEqual((event["model_provider"], event["model_name"]), ("anthropic", "example-model"))
        self.assertEqual(event["provenance"]["conversation_ids"], [41, 42])
        self.as_user(2)
        self.assertEqual(decisions.list_events(self.db), [])

    def test_external_chat_updates_record_source_and_routing_without_copying_text(self):
        self.store._conn()
        result = UpdateStore(self.db).submit("chatgpt", "2026-12-07", "Made-up update", [{
            "text": "A made-up future goal", "speaker": "user", "type": "goal", "certainty": "sure",
            "area": "general", "level": "standard", "expires": "",
        }])
        event = decisions.list_events(self.db)[0]
        self.assertEqual((event["action"], event["source"], event["model_provider"]),
                         ("saved", "chatgpt", "chatgpt"))
        self.assertEqual(event["details"]["item_id"], result["items"][0]["item_id"])
        self.assertNotIn("future goal", str(event))


if __name__ == "__main__":
    unittest.main()
