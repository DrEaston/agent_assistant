import json
import unittest

from apps.academy import presentation
from apps.academy.store import AcademyStore


class PedagogyTests(unittest.TestCase):
    def lesson(self, structured=None, simulation="A sample is missing."):
        return presentation.lesson_view({
            "title": "Samples", "goal": "Compare two samples.",
            "quest": {"lesson": "Count the samples.", "challenge": "Which sample is missing?",
                      "simulation": simulation, "structured_json": json.dumps(structured or {})}})

    def test_slide_limit_preserves_long_sentences_list_items_and_code_in_order(self):
        words = [f"w{i}" for i in range(291)]
        blocks = [("text", " ".join(words[:141])), ("code", "print('ok')"),
                  ("list", [" ".join(words[141:180]), " ".join(words[180:211]), " ".join(words[211:])])]
        slides = presentation._segment([{"title": "Samples", "blocks": blocks}])
        self.assertTrue(all(presentation._words(s["blocks"]) <= 70 for s in slides))
        pieces = [b for s in slides for b in s["blocks"]]
        self.assertEqual([v for k, v in pieces if k == "code"], ["print('ok')"])
        self.assertEqual([w for k, v in pieces if k == "list" for item in v for w in item.split()], words[141:])
        self.assertEqual([w for k, v in pieces if k == "text" for w in v.split()], words[:141])
        self.assertEqual([k for k, _ in pieces[:4]], ["text", "text", "text", "code"])

    def test_plain_lesson_offers_self_check_three_hints_and_neutral_comparison(self):
        view = self.lesson()
        self.assertEqual(view["fallback_check"]["reveal"], "Count the samples.")
        self.assertEqual(len(set(view["hints"])), 3)
        self.assertIn("A sample is missing.", view["diagram"])
        self.assertIn("Compare two samples.", view["diagram"])
        self.assertIsNone(view["contrast"])  # No reviewed fix to claim.

    def test_legacy_trace_and_explicit_failure_and_fix(self):
        view = self.lesson(simulation="Synthetic input: t=0 value=0.\nAt t=1 value=4. Explain.\n"
                           "What actually breaks: Missing sample.\nWhat stops it: Check the count.")
        self.assertIn('class="dg-dot"', view["diagram"])
        self.assertIn("t=1 value=4.", view["diagram"])
        self.assertEqual(view["contrast"], {"breaks": "Missing sample.", "stops": "Check the count."})

    def test_trace_never_joins_separate_examples_or_runs_code(self):
        blocks = [("text", "t=0 apples"), ("text", "t=1 oranges"), ("code", "t=0; t=1")]
        self.assertEqual(presentation._auto_steps(None, blocks), (None, []))
        view = self.lesson(simulation="t=0 <b>one</b>; t=1 two.")
        self.assertIn("&lt;b&gt;", view["diagram"])
        self.assertNotIn("<b>", view["diagram"])

    def test_hints_keep_authored_order_and_fill_to_three(self):
        for n in (1, 2, 4):
            hints = [f"Hint {i}" for i in range(n)]
            view = self.lesson({"hints": hints})
            self.assertEqual(len(view["hints"]), 3)
            self.assertEqual(view["hints"][:n], hints[:3])

    def test_authored_sections_take_precedence(self):
        structured = {"visual": {"kind": "flow", "steps": ["Start", "End"]},
                      "contrast": {"breaks": "Missing", "stops": "Check"},
                      "check": {"question": "How many?", "options": ["1", "2"], "answer": 0},
                      "hints": ["First", "Second", "Third"]}
        view = self.lesson(structured, "t=0 value=0; t=1 value=4.")
        self.assertIn("Start", view["diagram"])
        self.assertNotIn("dg-dot", view["diagram"])
        self.assertEqual(view["contrast"], structured["contrast"])
        self.assertEqual(view["hints"], structured["hints"])
        self.assertIsNone(view["fallback_check"])

    def test_structured_keeps_new_slots_and_drops_bad(self):
        out = AcademyStore.clean_structured({
            "epitome": {"model": "M", "stakes": "S", "link": "L"},
            "contrast": {"breaks": "b", "stops": ""},
            "visual": {"kind": "weird", "steps": ["a", "b", ""], "caption": "c"}})
        self.assertEqual(out["epitome"]["model"], "M")
        self.assertNotIn("contrast", out)
        self.assertEqual(out["visual"]["kind"], "flow")
        self.assertEqual(out["visual"]["steps"], ["a", "b"])
        self.assertNotIn("visual", AcademyStore.clean_structured({"visual": {"steps": ["only"]}}))

    def test_diagram_escapes_and_has_no_scripts(self):
        for kind in ("flow", "timeline", "compare"):
            svg = str(presentation.diagram_svg(["<script>x</script>", "B", "C"], kind))
            self.assertIn("<svg", svg)
            self.assertNotIn("<script", svg)
            self.assertNotIn("http", svg)
        self.assertEqual(str(presentation.diagram_svg(["one"])), "")

    def test_long_slide_is_segmented(self):
        text = " ".join(f"Sentence number {i} has some words in it today." for i in range(30))
        slides = presentation._segment([{"title": "T", "blocks": [("text", text)]}])
        self.assertGreater(len(slides), 1)
        self.assertTrue(all(presentation._words(s["blocks"]) <= presentation.SLIDE_WORD_LIMIT for s in slides))

    def test_auto_steps_from_scenario_and_list(self):
        kind, steps = presentation._auto_steps({"input": "i", "observed": "o", "consequence": "c"}, [])
        self.assertEqual(len(steps), 3)
        self.assertEqual(presentation._auto_steps(None, [("list", ["a", "b", "c"])])[1], ["a", "b", "c"])
        self.assertEqual(presentation._auto_steps(None, [("text", "x")]), (None, []))


if __name__ == "__main__":
    unittest.main()
