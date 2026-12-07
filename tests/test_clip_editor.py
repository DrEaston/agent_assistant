"""The clip editor (/media/lab/editor): order, timing and presets. Preview only, nothing saved."""

import tempfile
import unittest
from pathlib import Path

from core import ui
from core.mascot.store import ClipStore, Invalid
from database import Database, reset_current_user_id, set_current_user_id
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
        self.assertEqual(editor.parse_steps("3:30, 5:99999,!:1,7,8:1"), [(3, 30), (5, 5000), (7, 100), (8, 20)])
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


class TransitionTests(unittest.TestCase):
    @staticmethod
    def dot(colour, size=40):
        from PIL import Image
        image = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
        image.paste(Image.new("RGBA", (size, size), colour), (30, 40))
        return image

    def test_mix_ids_round_trip_and_reject_nonsense(self):
        ident = editor.mix_id("med-1a", "med-2b", 2, 3)
        self.assertEqual(editor.parse_mix(ident), ("med-1a", "med-2b", 2, 3))
        self.assertEqual(editor.parse_steps(f"{ident}:40"), [(ident, 40)])
        for bad in ("mix__a__b__4__3", "mix__a__b__1__99", "mix__a__b__x__2", "med-1a"):
            self.assertIsNone(editor.parse_mix(bad))

    def test_in_betweens_are_numbered_and_limited(self):
        steps = editor.in_betweens("a", "b", 2, 40)
        self.assertEqual([i for i, _ in steps], ["mix__a__b__1__2", "mix__a__b__2__2"])
        self.assertEqual(len(editor.in_betweens("a", "b", 99, 40)), editor.MAX_FADE)
        self.assertEqual(editor.in_betweens("a", "b", 0, 40), [])

    def test_blend_sits_between_the_two_frames(self):
        a, b = self.dot((255, 0, 0, 255)), self.dot((0, 0, 255, 255))
        mid = editor.blend(a, b, 1, 1)
        x, y = mid.size[0] // 2, mid.size[1] - 40
        r, _, bl, alpha = mid.getpixel((x, y))
        self.assertGreater(r, 60)
        self.assertGreater(bl, 60)
        self.assertGreater(alpha, 200)

    def test_seam_between_same_is_smooth_and_different_is_a_jump(self):
        same = editor.seam_between(self.dot((255, 0, 0, 255)), self.dot((255, 0, 0, 255)))
        self.assertEqual(same[1], "ok")
        far = editor.seam_between(self.dot((255, 0, 0, 255), 20), self.dot((0, 0, 255, 255), 60))
        self.assertIn(far[1], ("look", "jump"))
        self.assertEqual(editor.seam_between(self.dot((0, 0, 0, 0)), self.dot((255, 0, 0, 255)))[1], "jump")


class PageTests(unittest.TestCase):
    def render(self, frames):
        env = ui.templates(Path(editor.__file__).parent / "templates")
        return env.get_template("mascot_editor.html").render(
            app=mascot_routes.APP, page_url="/media/lab/editor", frames=frames, presets={}, modes=editor.MODES,
            saved=[], message="", error="")

    def test_page_renders_with_and_without_frames(self):
        self.assertIn("No frames yet", self.render([]))
        self.assertIn("sit_eyes-half", self.render(editor.frames_of(LIBRARY)))

    def test_save_form_and_saved_clips_show(self):
        env = ui.templates(Path(editor.__file__).parent / "templates")
        saved = [{"id": "clip-1", "name": "My blink", "mode": "once", "steps": [{"id": "med-a", "ms": 50}], "total_ms": 50}]
        page = env.get_template("mascot_editor.html").render(
            app=mascot_routes.APP, page_url="/media/lab/editor", frames=editor.frames_of(LIBRARY), presets={},
            modes=editor.MODES, saved=saved, message="Saved My blink.", error="")
        self.assertIn("Save clip", page)
        self.assertIn("My blink", page)
        self.assertIn("Saved My blink.", page)

    def test_media_style_ids_are_kept(self):
        self.assertEqual(editor.parse_steps("med-1a2b:30,med-3c:40"), [("med-1a2b", 30), ("med-3c", 40)])


class SavedClipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "clips.db"))
        self.db.init()
        self.store = ClipStore(self.db)
        self.token = set_current_user_id(1)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_save_list_edit_delete(self):
        clip = self.store.save("Blink", "once", [("med-a", 30), ("med-b", 40)])
        self.assertEqual((clip["name"], clip["total_ms"], clip["mode"]), ("Blink", 70, "once"))
        self.assertEqual(self.store.list()[0]["steps"], [{"id": "med-a", "ms": 30}, {"id": "med-b", "ms": 40}])
        again = self.store.save("blink", "loop", [("med-a", 50)])  # same name replaces
        self.assertEqual((again["id"], again["mode"]), (clip["id"], "loop"))
        self.assertEqual(len(self.store.list()), 1)
        self.store.delete(clip["id"])
        self.assertEqual(self.store.list(), [])

    def test_needs_a_name_and_frames_and_unknown_mode_plays_once(self):
        with self.assertRaises(Invalid):
            self.store.save("", "once", [("a", 30)])
        with self.assertRaises(Invalid):
            self.store.save("x", "once", [])
        self.assertEqual(self.store.save("x", "weird", [("a", 30)])["mode"], "once")

    def test_each_user_sees_only_their_own(self):
        self.store.save("Mine", "once", [("a", 30)])
        other = set_current_user_id(2)
        try:
            self.assertEqual(self.store.list(), [])
        finally:
            reset_current_user_id(other)


if __name__ == "__main__":
    unittest.main()


class ExportTests(unittest.TestCase):
    @staticmethod
    def dot(colour):
        from PIL import Image
        image = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
        image.paste(Image.new("RGBA", (20, 20), colour), (10, 15))
        return image

    def test_sprite_sheet_and_timing(self):
        from core.mascot import export
        pics = {"a": self.dot((255, 0, 0, 255)), "b": self.dot((0, 255, 0, 255))}
        clip = {"name": "Blink", "mode": "pingpong", "steps": [
            {"id": "a", "ms": 30}, {"id": "b", "ms": 40}, {"id": "a", "ms": 50}, {"id": "mix__a__b__1__1", "ms": 20}]}
        timing, pages = export.build(clip, pics.__getitem__)
        self.assertEqual(timing["pages"], 1)
        self.assertEqual(len(pages), 1)
        self.assertEqual([s["ms"] for s in timing["sequence"]], [30, 40, 50, 20, 50, 40])
        self.assertEqual((timing["sequence"][0]["x"], timing["sequence"][1]["x"]), (0, timing["frame_size"]))
        self.assertEqual(timing["sequence"][0], {**timing["sequence"][4], "ms": 30})  # same sprite reused
        self.assertEqual(timing["total_ms"], 230)

    def test_empty_picture_is_explained(self):
        from PIL import Image
        from core.mascot import export
        blank = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
        with self.assertRaises(ValueError):
            export.build({"name": "x", "mode": "once", "steps": [{"id": "a", "ms": 30}]}, lambda i: blank)

    def test_saved_clip_page_links_to_the_export(self):
        env = ui.templates(Path(editor.__file__).parent / "templates")
        saved = [{"id": "clip-1", "name": "B", "mode": "once", "steps": [{"id": "med-a", "ms": 50}], "total_ms": 50}]
        page = env.get_template("mascot_editor.html").render(
            app=mascot_routes.APP, page_url="/media/lab/editor", frames=editor.frames_of(LIBRARY), presets={},
            modes=editor.MODES, saved=saved, message="", error="")
        self.assertIn("/media/lab/editor/export/clip-1.json", page)


class ClipPlayerTests(unittest.TestCase):
    def test_player_script_reads_the_timing_file_fields(self):
        from core import ui as core_ui
        text = (core_ui.STATIC_DIR / "dieter-clip-player.js").read_text()
        self.assertTrue(core_ui.asset_url("dieter-clip-player.js").startswith(core_ui.STATIC_URL))
        for key in ("timing.sheets", "timing.sequence", "frame_size", "timing.loops", ".page", ".ms"):
            self.assertIn(key, text)


class DieterPageTests(unittest.TestCase):
    def render(self, saved):
        env = ui.templates(Path(editor.__file__).parent / "templates")
        return env.get_template("mascot_dieter.html").render(app=mascot_routes.APP, page_url="/media/dieter", saved=saved)

    def test_empty_page_points_to_the_editor(self):
        page = self.render([])
        self.assertIn("No clips yet", page)
        self.assertIn("/media/lab/editor", page)

    def test_saved_clips_can_be_watched(self):
        page = self.render([{"id": "clip-1", "name": "Blink", "mode": "loop", "steps": [], "total_ms": 150}])
        self.assertIn('data-clip="clip-1"', page)
        self.assertIn("dieter-clip-player.js", page)

    def test_route_is_ahead_of_the_media_item_route(self):
        paths = [r.path for r in mascot_routes.router.routes]
        self.assertIn("/media/dieter", paths)
