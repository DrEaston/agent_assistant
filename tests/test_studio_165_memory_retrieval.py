"""Synthetic, deterministic regression coverage for memory retrieval quality (Studio #165)."""

import unittest

from core.ai import FakeProvider
from evals.memory import runner
from evals.memory.cases import CASES


def fixture_reply(_system, message):
    replies = {
        "What do I keep on the roof?": "Bees.",
        "Suggest a dinner I would like.": "A vegetarian lentil soup.",
        "Where do I live now?": "Tempe.",
        "Which route is my usual long run?": "The canal path.",
    }
    return {"answer": replies.get(message, "I don't know.")}


class Studio165MemoryRetrievalTests(unittest.TestCase):
    def test_studio_165_repeatable_scores_cover_retrieval_stale_facts_corrections_and_noise(self):
        selected = tuple(case for case in CASES if case["set"] in {"retrieval", "conflict"})
        first = runner.run(FakeProvider(fixture_reply), setups=("memory",), cases=selected)
        second = runner.run(FakeProvider(fixture_reply), setups=("memory",), cases=selected)

        self.assertEqual(first, second)
        score = runner.summarize(first)["memory"]
        self.assertEqual(score["by_set"]["retrieval"]["accuracy"], 1.0)
        self.assertEqual(score["by_set"]["conflict"]["accuracy"], 1.0)
        self.assertEqual(score["irrelevant_recall"], 0)

    def test_studio_165_stale_or_irrelevant_answers_lower_the_named_scores(self):
        cases = tuple(case for case in CASES if case["id"] in {"city-moved", "route-corrected", "pet-bees"})

        def stale_and_noisy(_system, message):
            if "live" in message:
                return {"answer": "Phoenix."}
            if "route" in message:
                return {"answer": "The park loop."}
            return {"answer": "Bees. Robin is vegetarian and dislikes cilantro."}

        score = runner.summarize(
            runner.run(FakeProvider(stale_and_noisy), setups=("memory",), cases=cases)
        )["memory"]
        self.assertEqual(score["by_set"]["conflict"]["correct"], 0)
        self.assertEqual(score["by_set"]["retrieval"]["correct"], 1)
        self.assertGreater(score["irrelevant_recall"], 0)


if __name__ == "__main__":
    unittest.main()
