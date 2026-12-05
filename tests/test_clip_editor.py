"""The clip editor (/media/lab/editor): order, timing and presets. Preview only, nothing saved."""

import unittest
from pathlib import Path

from core import ui
from core.mascot import editor
from core.mascot import routes as mascot_routes


def frame(i, part, what, master=False, flags=()):
    return {"id": i, "label": f"sit_{part}-{what}", "file": f"/f/{i}", "part": part, "what": what,
            "is_master": master, "flags": list(flags)}


LIBRARY = {"poses": [{"pose": "sit", "master": 1, "groups": {
    "other": [frame(1, "other", "master", True)],
    "eyes": [frame(2, "eyes", "half"), frame(3, "eyes", "shut")],
    "mouth": [frame(4, "mouth", "ah", flags=["paws"])]}}]}


class SequenceTests(unittest.TestCase):
    def test_parse_keeps_order_and_limits_times(self):
        self.assertEqual(editor.parse_steps("3:30, 5:99999,x:1,7,8:1"), [(3, 30), (5, 5000), (7, 100), (8, 20)])
        self.assertEqual(editor.parse_steps(""), [])

    def test_pingpong_doesnt_repeat_the_ends(self):
        steps = [(1, 10), (2, 20), (3, 30)]
        self.assertEqual([i for i, _ in editor.sequence(steps, "pingpong")], [1, 2, 3, 2])
        self.assertEqual(editor.sequence(steps, "once"), steps)
        self.assertEqual(editor.sequence([(1, 10), (2, 10)], "pingpong"), [(1, 10), (2, 10)])

    def test_plan_totals_and_loops(self):
        p = editor.plan([(1, 30), (2, 40)], "loop")
        self.assertEqual((p["total_ms"], p["loops"]), (70, True))
        self.assertEqual(editor.plan([(1, 30)], "nonsense")["mode"], "once")
        self.assertFalse(editor.plan([(1, 30)], "once")["loops"])


class PresetTests(unittest.TestCase):
    def test_blink_is_150ms_and_uses_the_shut_frame(self):
        p = editor.preset("blink", LIBRARY)
        self.assertEqual([i for i, _ in p["steps"]], [1, 2, 3, 2, 1])
        self.assertEqual(sum(ms for _, ms in p["steps"]), 150)
        self.assertEqual(p["missing"], [])

    def test_missing_slots_are_named(self):
        p = editor.preset("talk", LIBRARY)
        self.assertEqual([i for i, _ in p["steps"]], [1, 4])
        self.assertEqual(p["missing"], ["mouth:slight", "mouth:oo"])
        self.assertIsNone(editor.preset("nope", LIBRARY))


class PageTests(unittest.TestCase):
    def render(self, frames):
        env = ui.templates(Path(editor.__file__).parent / "templates")
        return env.get_template("mascot_editor.html").render(
            app=mascot_routes.APP, page_url="/media/lab/editor", frames=frames, presets={}, modes=editor.MODES)

    def test_page_renders_with_and_without_frames(self):
        self.assertIn("No frames yet", self.render([]))
        self.assertIn("sit_eyes-half", self.render(editor.frames_of(LIBRARY)))


if __name__ == "__main__":
    unittest.main()
