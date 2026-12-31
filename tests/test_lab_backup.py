"""No real account, credentials or research files."""
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image

from scripts import lab_backup as backup
from scripts.research_artifacts import write_json


class FakeDrive:
    def __init__(self):
        self.space = 100000
        self.files = {}
        self.counter = 0
        self.interrupt = False
        self.corrupt = False

    def reserve(self):
        self.counter += 1
        return str(self.counter)

    def available(self):
        return self.space

    def find(self, name):
        if name in self.files:
            obj, data = self.files[name]
            return dict(id=obj, size=len(data), sha256Checksum=hashlib.sha256(data).hexdigest())

    def put(self, name, path, obj):
        assert name not in self.files
        self.files[name] = (obj, path.read_bytes())
        if self.interrupt:
            self.interrupt = False
            raise OSError("interrupted")
        return self.find(name)

    def download(self, obj, stream):
        data = next(data for key, data in self.files.values() if key == obj)
        stream.write(data + (b"bad" if self.corrupt else b""))


class Backup(TestCase):
    def setUp(self):
        self.parent = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.parent / "dieter-lab-example"
        out = self.root / "out"
        out.mkdir(parents=True)
        self.manifest = dict(run="a"*16, recipe="calcium_p4_cuda", version="b"*64, state="completed")
        write_json(self.root / "lab-manifest.json", self.manifest)
        self.model = out / "SUPPORT.pt"
        self.model.write_bytes(b"synthetic weights")
        (out / "arbitrary.pt").write_bytes(b"private")
        (out / "inputs.tif").write_bytes(b"private")
        (out / "SUPPORT.tmp").write_bytes(b"private")
        (self.root / "epochs.log").write_text("private\nSUPPORT epoch 1/2 loss 0.1\n")
        self.drive = FakeDrive()

    def test_retry_and_restore(self):
        self.drive.interrupt = True
        with self.assertRaises(OSError):
            backup.archive(self.root, self.manifest, self.drive)
        for _ in range(2):
            backup.archive(self.root, self.manifest, self.drive)
        self.assertEqual(3, len(self.drive.files))
        self.assertNotIn("private", str(self.drive.files))
        args = (self.drive, "calcium", self.manifest["run"], "out-SUPPORT.pt")
        path = backup.restore(*args, self.parent / "fresh")
        self.assertEqual(self.model.read_bytes(), path.read_bytes())
        with self.assertRaises(FileExistsError):
            backup.restore(*args, path.parent)
        self.drive.corrupt = True
        with self.assertRaises(backup.Pause):
            backup.restore(*args, self.parent / "corrupt")
        self.assertFalse((self.parent / "corrupt/out-SUPPORT.pt").exists())
        self.model.unlink()
        with self.assertRaises(backup.Pause):
            backup.archive(self.root, self.manifest, self.drive)

    def test_no_permission_or_space(self):
        self.drive.space = 1
        with self.assertRaises(backup.Pause) as stopped:
            backup.archive(self.root, self.manifest, self.drive)
        self.assertGreater(stopped.exception.shortfall, 0)
        self.assertFalse(self.drive.files)
        backup.reconcile(self.parent)
        notice, = (self.parent / "backup-status").glob("*.json")
        self.assertIn("authorization", notice.read_text())
        self.assertNotIn("path", notice.read_text())

    def test_only_bound_comparison_joins_private_restore(self):
        path = self.root / "out" / backup.CLIP
        Image.new("L", (8, 8)).save(path, save_all=True, append_images=[Image.new("L", (8, 8), 255)])
        (path.parent / "other.png").write_bytes(b"private")
        self.assertNotIn(backup.CLIP, dict(backup.outputs(self.root, self.manifest)))
        for change in (dict(state="failed"), dict(recipe="calcium_synthetic_cuda")):
            self.assertIsNone(backup.clip_digest(self.root, self.manifest | change))
        self.manifest["clip_sha256"] = backup.clip_digest(self.root, self.manifest)
        self.assertTrue(self.manifest["clip_sha256"])
        write_json(self.root / "lab-manifest.json", self.manifest)
        write_json(self.parent / "drive.json", {"enabled": True})
        with patch.object(backup, "authorized", return_value=self.drive):
            backup.reconcile(self.parent)
        notice, = (self.parent / "backup-status").glob("*.json")
        self.assertIn('"clip": true', notice.read_text())
        self.assertIn("verified", notice.read_text())
        self.assertNotIn(self.manifest["clip_sha256"], notice.read_text())
        self.assertNotIn("private", str(self.drive.files))
        restored = backup.restore(self.drive, "calcium", self.manifest["run"], backup.CLIP, self.parent / "fresh")
        self.assertEqual(restored.read_bytes(), path.read_bytes())
        path.write_bytes(b"replacement")
        with self.assertRaises(backup.Pause):
            backup.archive(self.root, self.manifest, self.drive)

    def test_verified_requires_real_download_then_reuses_receipt(self):
        write_json(self.parent / "drive.json", {"enabled": True})
        status = self.parent / "backup-status" / (self.manifest["run"] + ".json")
        receipt = self.root / "restore-check.json"
        original = self.drive.download

        def damaged_file(obj, stream):
            original(obj, stream)
            if hasattr(stream, "name"):  # Damage the recovered file, not the in-memory manifest.
                stream.write(b"damage")

        with patch.object(backup, "authorized", return_value=self.drive):
            with patch.object(self.drive, "download", side_effect=damaged_file):
                backup.reconcile(self.parent)
            self.assertIn("corrupt", status.read_text())
            self.assertFalse(receipt.exists())
            self.assertFalse(list(self.root.glob("*/sample")))
            with patch.object(self.drive, "download", wraps=original) as download:
                backup.reconcile(self.parent)
                self.assertEqual(2, download.call_count)
                self.assertIn("verified", status.read_text())
                self.assertIn(backup.digest(self.model), receipt.read_text())
                self.assertNotIn(backup.digest(self.model), status.read_text())
                backup.reconcile(self.parent)
                self.assertEqual(2, download.call_count)
                self.assertEqual(3, len(self.drive.files))
                self.assertEqual(b"synthetic weights", self.model.read_bytes())

    def test_private_destination(self):
        api = Mock()
        api.about.return_value.get.return_value.execute.return_value = dict(user=dict(emailAddress="another"))
        with self.assertRaises(backup.Pause):
            backup.Drive(api, "expected").available()
        item = dict(ownedByMe=True, shared=False, trashed=False, permissions=[dict(type="user", role="owner")])
        backup.private(item)
        for change in (dict(shared=True), dict(permissions=[]), dict(driveId="shared"),
                       dict(permissions=item["permissions"]+[dict(type="user", role="reader", inherited=True)])):
            with self.assertRaises(backup.Pause):
                backup.private(item | change)

    def test_local_setup_uses_google_only_and_requires_confirmation(self):
        path = self.parent / "desktop.json"
        write_json(path, {"installed": dict(client_id="fake.apps.googleusercontent.com", client_secret="test",
                                            token_uri="https://example.invalid", auth_uri="https://example.invalid")})
        flow, build = Mock(), Mock()
        credentials = flow.from_client_config.return_value.run_local_server.return_value
        credentials.granted_scopes = [backup.SCOPE]
        credentials.to_json.return_value = "{}"
        api = build.return_value
        api.about.return_value.get.return_value.execute.return_value = dict(
            user=dict(emailAddress="owner"), storageQuota=dict(limit=100, usage=10))
        api.files.return_value.get.return_value.execute.return_value = dict(
            id="root", ownedByMe=True, shared=False, trashed=False, permissions=[dict(type="user", role="owner")])
        settings = self.parent / "drive.json"
        token = self.parent / "drive-credentials.json"
        with patch.object(backup, "choose_client", return_value=None), patch("builtins.print"):
            backup.connect_drive(self.parent, None, flow, build)
        flow.from_client_config.assert_not_called()
        with patch.object(backup, "choose_client", return_value=path), patch("builtins.print"):
            with patch("builtins.input", side_effect=["owner", "no"]):
                backup.connect_drive(self.parent, None, flow, build)
            self.assertFalse(settings.exists() or token.exists())
            config = flow.from_client_config.call_args.args[0]["installed"]
            self.assertEqual(config["token_uri"], "https://oauth2.googleapis.com/token")
            self.assertEqual(config["auth_uri"], "https://accounts.google.com/o/oauth2/v2/auth")
            self.assertEqual(flow.from_client_config.call_args.kwargs["scopes"], [backup.SCOPE])
            with patch("builtins.input", side_effect=["owner", "ENABLE"]):
                backup.connect_drive(self.parent, path, flow, build)
            self.assertTrue(settings.exists() and token.exists())
            api.files.return_value.create.assert_not_called()
            with self.assertRaises(SystemExit):
                backup.connect_drive(self.parent, path, flow, build)

    def test_wrong_client_type_stops_before_browser_sign_in(self):
        path = self.parent / "web.json"
        write_json(path, {"web": {}})
        flow = Mock()
        with self.assertRaises(SystemExit):
            backup.connect_drive(self.parent, path, flow, Mock())
        flow.from_client_config.assert_not_called()

    def test_linked_checkpoint_is_skipped(self):
        self.model.unlink()
        self.model.hardlink_to(self.root / "out/inputs.tif")
        backup.archive(self.root, self.manifest, self.drive)
        self.assertNotIn("private", str(self.drive.files))
        self.assertNotIn("SUPPORT.pt", str(self.drive.files))
