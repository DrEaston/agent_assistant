"""The frame library (/media/lab/frames): frames named like sit_eyes-half.png, lined up on the master pose."""

import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from core.mascot import library
from core.mascot import routes as mascot_routes
from core.media.store import Blobs, MediaStore
from database import Database, reset_current_user_id, set_current_user_id


def still(size=(400, 400), shift=0, scale=1.0, eyes=0):
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse((80 * scale + shift, 140 * scale, 320 * scale + shift, 360 * scale), fill=(230, 110, 30, 255))
    d.ellipse((170 * scale + shift, 60 * scale, 270 * scale + shift, 170 * scale), fill=(240, 130, 40, 255))
    d.ellipse((220 * scale + shift, 100 * scale, 240 * scale + shift, (100 + eyes) * scale), fill=(255, 190, 0, 255))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


class ParseTests(unittest.TestCase):
    def test_names(self):
        self.assertEqual(library.parse("sit_eyes-half.png")["part"], "eyes")
        self.assertEqual(library.parse("Sit_Mouth-ah.PNG")["what"], "ah")
        self.assertEqual(library.parse("wake_03.png")["what"], "03")
        self.assertIsNone(library.parse("Dieter, eyes half closed"))


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "lib.db"))
        self.db.init()
        self.store = MediaStore(self.db, Blobs(Path(self.tmp.name) / "media"))
        self.token = set_current_user_id(1)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def add(self, name, data, keep=True):
        item = self.store.add(data, name, "chatgpt", file_name=name)
        if keep:
            self.store.keep(item["id"])
        return item["id"]

    def test_frames_group_by_pose_and_part_and_bad_ones_are_flagged(self):
        self.add("sit_master.png", still())
        self.add("sit_eyes-half.png", still(eyes=30))
        self.add("sit_mouth-ah.png", still(shift=60))                 # paws moved sideways
        self.add("sit_head-up.png", still(size=(800, 400)))           # a different canvas
        self.add("sit_eyes-shut.png", still(), keep=False)            # not kept: not listed
        self.add("notes.png", still(eyes=5))                              # not a frame
        built = library.build(self.store)
        self.assertEqual(built["count"], 4)
        sit = built["poses"][0]
        self.assertEqual(list(sit["groups"]), ["eyes", "mouth", "head", "other"])
        by = {f["label"]: f for g in sit["groups"].values() for f in g}
        self.assertTrue(by["sit_master"]["is_master"])
        self.assertEqual(by["sit_eyes-half"]["flags"], [])
        self.assertTrue(any("paws" in f for f in by["sit_mouth-ah"]["flags"]), by["sit_mouth-ah"])
        self.assertTrue(any("canvas" in f for f in by["sit_head-up"]["flags"]))
        self.assertEqual(built["flagged"], 2)

    def test_page_renders_with_report_links(self):
        self.add("sit_master.png", still())
        self.add("sit_mouth-ah.png", still(shift=60))
        built = library.build(self.store)
        from core import ui
        page = ui.templates(Path(library.__file__).parent / "templates").get_template("mascot_frames.html").render(
            app=mascot_routes.APP, page_url="/media/lab/frames", library=built, frame="")
        self.assertIn("sit_mouth-ah", page)
        self.assertIn("Report this", page)

    def test_empty_library_says_how_to_start(self):
        built = library.build(self.store)
        self.assertEqual(built["count"], 0)


if __name__ == "__main__":
    unittest.main()
