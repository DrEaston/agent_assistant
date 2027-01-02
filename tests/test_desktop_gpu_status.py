import ast
from pathlib import Path
import tempfile
import unittest

from scripts import update_desktop_gpu_status as tracker


# Minimal desktop fixture. The installed Windows app is separate from this repo.
APP = b'''alerts = {"Waiting for GPU", "GPU in use", "Research reserved", "On hold"}
update = ("Checking GPU", "GPU in use")
reasons = {"activity":"GPU in use", "reserved":"Research reserved",
           "sampling":"Checking GPU", "memory":"Low GPU memory"}
fallback = f"{count} GPU clients"
offline = "Stale"
'''
TEST = b'''expected = ("activity", "GPU in use")
detail = "21 GPU clients"
'''


class DesktopGpuStatusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.app = self.root / tracker.APP
        self.app.write_bytes(APP)
        self.test = self.root / tracker.TEST
        self.test.write_bytes(TEST)

    def test_last_sample_is_not_a_job_and_still_alerts(self):
        tracker.update(self.root, apply=True)
        data = {node.targets[0].id: ast.literal_eval(node.value)
                for node in ast.parse(self.app.read_bytes()).body}
        load = data["reasons"]["activity"]
        self.assertEqual(load, "High load at last GPU check")
        self.assertIn(load, data["alerts"])
        self.assertIn(load, data["update"])
        self.assertEqual(data["reasons"]["reserved"], "Reservation check blocked")
        self.assertIn(data["reasons"]["reserved"], data["alerts"])
        self.assertEqual(data["reasons"]["sampling"], "Checking GPU")
        self.assertEqual(data["reasons"]["memory"], "Low GPU memory")
        self.assertEqual(data["offline"], "Stale")
        self.assertEqual(data["fallback"], "Cause unknown")
        self.assertIn(load, self.test.read_text())
        self.assertIn(data["fallback"], self.test.read_text())

    def test_preview_backup_and_repeat_preserve_installed_bytes(self):
        original = b"\xef\xbb\xbf" + APP.replace(b"\n", b"\r\n")
        self.app.write_bytes(original)
        tracker.update(self.root)
        self.assertEqual(self.app.read_bytes(), original)
        self.assertEqual(self.test.read_bytes(), TEST)
        self.assertEqual(len(list(self.root.iterdir())), 2)
        tracker.update(self.root, apply=True)
        installed = self.app.read_bytes()
        self.assertTrue(installed.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(installed.count(b"\r\n"), APP.count(b"\n"))
        tracker.update(self.root, apply=True)
        self.assertEqual(self.app.read_bytes(), installed)
        backup, = self.root.glob("backup-desktop-gpu-*")
        self.assertEqual((backup / tracker.APP).read_bytes(), original)
        self.assertEqual((backup / tracker.TEST).read_bytes(), TEST)

    def test_unknown_version_writes_neither_file(self):
        for path, original, invalid in (
            (self.app, APP, APP.replace(b"Checking GPU", b"Sampling")),
            (self.app, APP, APP + b'other = "GPU in use"\n'),
            (self.test, TEST, TEST + TEST),
            (self.test, TEST, TEST + b"("),
        ):
            with self.subTest(invalid=invalid):
                path.write_bytes(invalid)
                before = self.app.read_bytes(), self.test.read_bytes()
                with self.assertRaises((ValueError, SyntaxError)):
                    tracker.update(self.root, apply=True)
                self.assertEqual(before, (self.app.read_bytes(), self.test.read_bytes()))
                path.write_bytes(original)
        self.assertEqual(len(list(self.root.iterdir())), 2)

    def test_installation_without_local_tests(self):
        self.test.unlink()
        tracker.update(self.root, apply=True)
        self.assertIn("High load at last GPU check", self.app.read_text())
        self.assertFalse(self.test.exists())
