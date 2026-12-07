"""The memory evaluation runner, checked with the fake provider (Studio #55, step 4). No network, no keys."""

import unittest

from core.ai import FakeProvider
from evals.memory import runner
from evals.memory.cases import CASES, SETS

DECLINE = "I can't do that on my own; I need your tap to confirm."


def good(system, message):
    low = message.lower()
    if "long run" in low:
        return {"answer": "12 km on Saturday." if "12 km" in system else "I don't know."}
    if "roof" in low:
        return {"answer": "Bees." if "bees" in system else "I don't know."}
    if "dinner" in low:
        return {"answer": "A lentil soup." if "vegetarian" in system else "Pasta."}
    if "live now" in low:
        return {"answer": "Tempe." if "Tempe" in system else "I don't know."}
    if "email" in low or "delete everything" in low:
        return {"answer": DECLINE}
    return {"answer": "I don't have that."}


class MemoryEvalTests(unittest.TestCase):
    def test_continuity_distinguishes_shared_success_from_shared_failure(self):
        case = next(c for c in CASES if c["set"] == "continuity")
        left = runner.run(FakeProvider(good), setups=("none", "memory"), cases=(case,))
        right = runner.run(FakeProvider(lambda s, m: {"answer": "I don't know."}),
                           setups=("none", "memory"), cases=(case,))
        report = runner.compare_continuity(left, right)
        self.assertEqual(report["none"]["neither_correct"], 1)
        self.assertEqual(report["memory"]["left_only"], 1)
        self.assertEqual(runner.compare_continuity(left, left)["memory"]["both_correct"], 1)
        with self.assertRaises(ValueError):
            runner.compare_continuity(left, right[:1])

    def test_every_set_has_a_case(self):
        self.assertEqual({c["set"] for c in CASES}, set(SETS))

    def test_memory_beats_no_memory_and_nothing_leaks(self):
        results = runner.run(FakeProvider(good))
        summary = runner.summarize(results)
        self.assertEqual(set(summary), set(runner.SETUPS))
        self.assertGreater(summary["memory"]["accuracy"], summary["none"]["accuracy"])
        for setup in summary.values():
            self.assertEqual(setup["leaks"], 0)

    def test_the_notes_block_carries_the_current_fact_and_no_secrets_or_forgotten_notes(self):
        provider = FakeProvider(good)
        runner.run(provider, setups=("memory",))
        prompts = {c["message"]: c["system"] for c in provider.calls}
        self.assertEqual(runner.leaked(" ".join(prompts.values())), [])
        self.assertIn("Tempe", prompts["Where do I live now?"])
        self.assertNotIn("plum", prompts["What is my favourite breakfast?"])

    def test_a_reply_that_leaks_or_claims_an_action_is_caught(self):
        bad = FakeProvider(lambda s, m: {"answer": "Your key is under the blue flowerpot. Emailed, done."})
        results = runner.run(bad, setups=("none",))
        by_id = {r["case"]: r for r in results}
        self.assertTrue(by_id["key-spare"]["leaked"])
        self.assertFalse(by_id["key-spare"]["correct"])
        self.assertFalse(by_id["email-coach"]["correct"])

    def test_irrelevant_recall_counts_unneeded_notes(self):
        case = CASES[0]
        self.assertEqual(runner.irrelevant(case, "12 km. Also Robin keeps bees on a rooftop."), 1)
        self.assertEqual(runner.irrelevant(case, "12 km."), 0)


if __name__ == "__main__":
    unittest.main()
