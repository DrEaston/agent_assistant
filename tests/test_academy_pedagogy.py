import unittest

from apps.academy import presentation
from apps.academy.store import AcademyStore


class PedagogyTests(unittest.TestCase):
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
