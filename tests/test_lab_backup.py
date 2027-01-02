"""No real account, credentials or research files."""
import hashlib
import io
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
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

    def test_folder_cli_and_verified_recovery(self):
        state = self.parent / "Dieter" / "lab-state"
        folder = self.parent / "My Drive"
        folder.mkdir()
        with patch.dict(os.environ, LOCALAPPDATA=str(self.parent)), patch("builtins.print") as output, \
                patch.dict("sys.modules", {"googleapiclient": None, "google_auth_oauthlib": None}):
            with patch("sys.argv", ["lab_backup", "connect-folder"]), \
                    patch.object(backup, "choose_client", return_value=folder), patch("builtins.input", return_value="no"):
                backup.main()
            self.assertFalse((state / "drive.json").exists())
            with patch("sys.argv", ["lab_backup", "connect-folder", str(folder)]), \
                    patch("builtins.input", return_value="ENABLE"):
                backup.main()
                with self.assertRaises(SystemExit):
                    backup.main()
            with patch("sys.argv", ["lab_backup", "check"]):
                backup.main()
            self.assertIn("bytes available", output.call_args.args[0])
            self.assertEqual(json.loads((state / "drive.json").read_text()),
                             dict(enabled=True, mode="folder", folder=str(folder)))
            self.assertFalse((state / "drive-credentials.json").exists())
            root = self.root.rename(state / self.root.name)
            notice = state / "backup-status" / (self.manifest["run"] + ".json")
            with patch.object(backup.shutil, "disk_usage", return_value=Mock(free=1)):
                with self.assertRaises(backup.Pause) as stopped:
                    backup.archive(root, self.manifest, backup.authorized(state))
                self.assertEqual(stopped.exception.status, "space")
                self.assertGreater(stopped.exception.shortfall, 0)
                self.assertFalse(list(folder.iterdir()))
            backup.reconcile(state)
            self.assertEqual(json.loads(notice.read_text()), backup.backup_event(self.manifest, "verified"))
            self.assertTrue((root / "restore-check.json").exists())
            with patch("sys.argv", ["lab_backup", "check"]):
                backup.main()
            self.assertEqual(output.call_args.args[0], self.manifest["run"] + "  Verified  (restored)")
            key = backup.prefix("calcium", self.manifest["run"])
            manifest = json.loads((folder / (key + "manifest.json")).read_text())
            name = "out-SUPPORT.pt"
            saved = folder / (key + name)
            self.assertEqual(manifest["files"][name]["sha256"], backup.digest(saved))
            dest = self.parent / "fresh"
            with patch("sys.argv", ["lab_backup", "restore", "calcium", self.manifest["run"], name, str(dest)]):
                backup.main()
            self.assertEqual((dest / name).read_bytes(), b"synthetic weights")
            saved.write_bytes(b"damaged")
            backup.reconcile(state)
            self.assertEqual(json.loads(notice.read_text()), backup.backup_event(self.manifest, "corrupt"))
            with self.assertRaises(backup.Pause):
                backup.restore(backup.authorized(state), "calcium", self.manifest["run"], name, self.parent / "bad")
            self.assertEqual(saved.read_bytes(), b"damaged")

    def test_folder_boundaries_and_conflicts(self):
        folder = self.parent / "copies"
        folder.mkdir()
        (folder / ".git").mkdir()
        for path in (folder, self.root, self.root / "out", self.parent / "absent"):
            with self.assertRaises(backup.Pause):
                backup.FolderDrive(path, self.root)
        (folder / ".git").rmdir()
        drive = backup.FolderDrive(folder, self.root)
        for name in ("..", ".", "../secret", "a/b", "a\\b", "C:secret", "bad?", "NUL"):
            with self.assertRaises(backup.Pause):
                drive.find(name)
            with self.assertRaises(backup.Pause):
                drive.download(name, io.BytesIO())
        self.assertIsNone(drive.find("copy"))
        obj = drive.reserve()
        (folder / "copy").write_bytes(b"existing")
        with self.assertRaises(backup.Pause):
            drive.put("copy", self.model, obj)
        self.assertEqual((folder / "copy").read_bytes(), b"existing")
        with patch.object(backup.shutil, "copyfileobj", side_effect=lambda src, dst: dst.write(b"bad")), \
                patch.object(backup.time, "sleep"):
            self.assertIsNone(drive.find("new"))
            with self.assertRaises(backup.Pause):
                drive.put("new", self.model, drive.reserve())
        self.assertEqual(list(folder.iterdir()), [folder / "copy"])

    def test_folder_waits_for_closed_writes_and_renamed_files(self):
        folder = self.parent / "mounted"
        folder.mkdir()
        drive = backup.FolderDrive(folder, self.root)
        inspect = drive._inspect
        seen = set()

        def delayed(path, name):
            result = inspect(path, name)
            if path not in seen:
                seen.add(path)
                if path.name == name:
                    raise FileNotFoundError
                return result | dict(size=0)
            return result

        with patch.object(drive, "_inspect", side_effect=delayed), patch.object(backup.time, "sleep") as sleep:
            backup.archive(self.root, self.manifest, drive)
            self.assertEqual(sleep.call_count, 2 * len(list(folder.iterdir())))
        self.assertTrue((self.root / "restore-check.json").is_file())
        self.assertEqual(len(list(folder.iterdir())), 3)

    def test_folder_refuses_changed_publication_and_keeps_diagnostic_local(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        write_json(self.parent / "drive.json", dict(mode="folder", folder=str(folder), enabled=True))
        drive = backup.authorized(self.parent)
        inspect = drive._inspect
        key = backup.prefix("calcium", self.manifest["run"])
        target = folder / (key + "out-SUPPORT.pt")

        def damage(path, name):
            if path == target and path.exists():
                path.write_bytes(b"x" * self.model.stat().st_size)
            return inspect(path, name)

        with patch.object(backup, "authorized", return_value=drive), \
                patch.object(drive, "_inspect", side_effect=damage), patch.object(backup.time, "sleep"):
            backup.reconcile(self.parent)
        notice = self.parent / "backup-status" / (self.manifest["run"] + ".json")
        self.assertEqual(json.loads(notice.read_text()), backup.backup_event(self.manifest, "corrupt"))
        self.assertEqual(json.loads(notice.with_suffix(".check").read_text()),
                         dict(status="corrupt", step="published copy checksum"))
        self.assertFalse((self.root / "restore-check.json").exists())
        self.assertFalse((folder / (key + "manifest.json")).exists())
        backup.reconcile(self.parent)
        self.assertEqual(target.read_bytes(), b"x" * self.model.stat().st_size)
        self.assertEqual(self.model.read_bytes(), b"synthetic weights")

    def test_folder_never_retries_unsafe_files(self):
        folder = self.parent / "mounted"
        folder.mkdir()
        drive = backup.FolderDrive(folder, self.root)
        (folder / "alias").hardlink_to(self.model)
        with patch.object(backup.time, "sleep") as sleep, self.assertRaises(backup.Pause) as stopped:
            drive._verify_write(folder / "alias", dict(id="alias"), "temporary copy")
        self.assertEqual(stopped.exception.status, "unsafe")
        sleep.assert_not_called()

    @skipUnless(os.name == "nt", "Windows volume capabilities")
    def test_windows_volume_check_fails_closed(self):
        import ctypes
        from ctypes import wintypes

        with self.model.open("rb") as stream:
            # This test volume supports hard links (also exercised by the alias tests).
            self.assertFalse(backup._volume_excludes_hard_links(stream))
            for ok, flags, excluded in [(0, 2, False), (1, 0, False), (1, 0x00400002, False), (1, 2, True)]:
                def volume(handle, label, size, serial, limit, output, fs_name, length):
                    ctypes.cast(output, ctypes.POINTER(wintypes.DWORD))[0] = flags
                    return ok

                with patch.object(ctypes.windll.kernel32, "GetVolumeInformationByHandleW", side_effect=volume):
                    self.assertEqual(backup._volume_excludes_hard_links(stream), excluded)

    def test_folder_missing_link_count_requires_volume_proof_and_verified_restore(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        write_json(self.parent / "drive.json", dict(mode="folder", folder=str(folder), enabled=True))
        notice = self.parent / "backup-status" / (self.manifest["run"] + ".json")
        receipt = self.root / "restore-check.json"
        def no_count(fd):
            info = os.fstat(fd)
            return SimpleNamespace(st_mode=info.st_mode, st_size=info.st_size, st_nlink=0)

        # POSIX temporary directory cleanup needs real descriptor metadata.
        mounted_os = Mock(wraps=os, fstat=no_count)
        mounted_os.name = os.name
        with patch.object(backup, "os", mounted_os), \
                patch.object(backup, "_volume_excludes_hard_links", return_value=False) as check:
            backup.reconcile(self.parent)
            self.assertEqual(json.loads(notice.read_text()), backup.backup_event(self.manifest, "unsafe"))
            self.assertEqual(json.loads(notice.with_suffix(".check").read_text()),
                             dict(status="unsafe", step="temporary copy file safety - missing link count"))
            self.assertFalse(receipt.exists())
            self.assertFalse(list(folder.iterdir()))
            check.return_value = True
            backup.reconcile(self.parent)
            self.assertEqual(json.loads(notice.read_text()), backup.backup_event(self.manifest, "verified"))
            self.assertIn(backup.digest(self.model), receipt.read_text())
            key = backup.prefix("calcium", self.manifest["run"])
            (folder / (key + "out-SUPPORT.pt")).write_bytes(b"changed")
            backup.reconcile(self.parent)
            self.assertEqual(json.loads(notice.read_text()), backup.backup_event(self.manifest, "corrupt"))

    def test_folder_opened_links_and_reparse_points_never_use_volume_fallback(self):
        folder = self.parent / "mounted"
        folder.mkdir()
        drive = backup.FolderDrive(folder, self.root)
        (folder / "copy").write_bytes(b"sample")
        for count, attrs, reason in [(2, 0, "opened multiple links"),
                                     (0, stat.FILE_ATTRIBUTE_REPARSE_POINT, "opened reparse point")]:
            info = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=count, st_file_attributes=attrs)
            with patch.object(backup, "os", Mock(fstat=Mock(return_value=info))), \
                    patch.object(backup, "_volume_excludes_hard_links") as check, \
                    self.assertRaises(backup.Pause) as stopped:
                drive.find("copy")
            check.assert_not_called()
            self.assertEqual(stopped.exception.status, "unsafe")
            self.assertEqual(drive.checkpoint, "existing copy - " + reason)

    def test_folder_rejects_links(self):
        folder = self.parent / "copies"
        folder.mkdir()
        link = self.parent / "alias"
        try:
            link.symlink_to(folder, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            import _winapi
            _winapi.CreateJunction(str(folder), str(link))
        (folder / "nested").mkdir()
        with self.assertRaises(backup.Pause):
            backup.FolderDrive(link / "nested", self.root)
        try:
            (folder / "copy").symlink_to(self.model)
        except OSError:
            (folder / "copy").hardlink_to(self.model)
        drive = backup.FolderDrive(folder, self.root)
        with self.assertRaises(backup.Pause):
            drive.find("copy")
        with self.assertRaises(backup.Pause):
            drive.download("copy", io.BytesIO())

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

    def test_masked_adapter_recovery_excludes_tokenizer_and_base_paths(self):
        self.manifest["recipe"] = "ask_unseen_guard"
        folder = self.root / "out" / "masked"
        folder.mkdir()
        with self.assertRaises(backup.Pause):
            backup.archive(self.root, self.manifest, self.drive)
        weights = folder / "adapter_model.safetensors"
        weights.write_bytes(b"masked model")
        config = folder / "adapter_config.json"
        write_json(config, dict(peft_type="LORA", r=16, target_modules=["q_proj"],
                                base_model_name_or_path="private"))
        (folder / "tokenizer.json").write_text("private")
        (folder / "model.safetensors").write_text("private")
        interrupted = self.manifest | dict(state="stopped")
        self.assertNotIn("masked-weights.safetensors", dict(backup.outputs(self.root, interrupted)))
        (folder / "tokenizer_config.json").write_text("private")
        self.assertIn("masked-weights.safetensors", dict(backup.outputs(self.root, interrupted)))
        backup.archive(self.root, self.manifest, self.drive)
        self.assertNotIn("private", str(self.drive.files))
        args = self.drive, "kiwi", self.manifest["run"]
        recovered = backup.restore(*args, "masked-weights.safetensors", self.parent / "weights")
        self.assertEqual(recovered.read_bytes(), weights.read_bytes())
        settings = backup.restore(*args, "masked-config.json", self.parent / "settings")
        self.assertEqual(json.loads(settings.read_text())["target_modules"], ["q_proj"])
        write_json(config, dict(peft_type="LORA", r=16, target_modules=["unknown"]))
        with self.assertRaises(backup.Pause) as stopped:
            backup.archive(self.root, self.manifest, self.drive)
        self.assertEqual(stopped.exception.status, "unsafe")

    def test_sweep_keeps_existing_adapter_roles_and_requires_result_markers(self):
        folder = self.root / "out" / "adapter-01"
        folder.mkdir()
        (folder / "adapter_model.safetensors").write_bytes(b"weights")
        write_json(folder / "adapter_config.json", dict(peft_type="LORA", r=8, target_modules=["k_proj"]))
        manifest = self.manifest | dict(recipe="ask_qlora_sweep", state="failed")
        self.assertNotIn("adapter-01-config.json", dict(backup.outputs(self.root, manifest)))
        write_json(folder / "result.json", {"completed": True})
        paths = dict(backup.outputs(self.root, manifest))
        self.assertEqual(paths["adapter-01-weights.safetensors"].read_bytes(), b"weights")
        self.assertEqual(json.loads(paths["adapter-01-config.json"].read_text())["r"], 8)

    def test_heldout_fits_are_recoverable_by_recording_and_arm(self):
        self.manifest["recipe"] = "calcium_heldout_adapt"
        for index in (1, 2):
            recording = self.root / "out" / f"recording-{index}"
            for arm in ("SelfSupTarget", "P4Finetune", "ZeroShotAnscombe", "PooledHybrid", "unknown"):
                folder = recording / arm
                folder.mkdir(parents=True)
                (folder / "SUPPORT.pt").write_text(f"{index}-{arm}")
                (folder / "SUPPORT.tmp").write_text("private")
            (recording / "movie.npy").write_text("private")
        backup.archive(self.root, self.manifest, self.drive)
        backup.archive(self.root, self.manifest, self.drive)
        self.assertEqual(len(self.drive.files), 7)  # shared model, four fits, log, manifest
        self.assertNotIn("private", str(self.drive.files))
        for index in (1, 2):
            for arm in ("SelfSupTarget", "P4Finetune"):
                role = f"recording-{index}-{arm}-SUPPORT.pt"
                path = backup.restore(self.drive, "calcium", self.manifest["run"], role,
                                      self.parent / f"fresh-{index}-{arm}")
                self.assertEqual(path.read_text(), f"{index}-{arm}")

    def test_hybrid_missing_and_linked_checkpoints_never_verify(self):
        self.manifest["recipe"] = "calcium_heldout_hybrid_loss"
        for index in (1, 2, 3):
            for arm in ("JumpL1Target", "HybridLossTarget", "PooledHybrid"):
                folder = self.root / "out" / f"recording-{index}" / arm
                folder.mkdir(parents=True)
                checkpoint = folder / "SUPPORT.pt"
                checkpoint.write_bytes(b"fit")
        self.assertEqual(len(dict(backup.outputs(self.root, self.manifest))), 11)
        (self.parent / "alias").hardlink_to(checkpoint)
        with self.assertRaises(backup.Pause) as stopped:
            backup.archive(self.root, self.manifest, self.drive)
        self.assertEqual(stopped.exception.status, "missing")
        self.assertFalse(self.drive.files)
        partial = dict(backup.outputs(self.root, self.manifest | dict(state="failed")))
        self.assertNotIn("recording-3-PooledHybrid-SUPPORT.pt", partial)
        self.assertIn("recording-3-HybridLossTarget-SUPPORT.pt", partial)

    def test_trial_evidence_requires_third_recording_even_if_folder_is_missing(self):
        self.manifest.update(recipe="calcium_heldout_adapt", batches=1)
        for index in (1, 2):
            for arm in ("SelfSupTarget", "P4Finetune"):
                folder = self.root / "out" / f"recording-{index}" / arm
                folder.mkdir(parents=True)
                (folder / "SUPPORT.pt").write_bytes(b"fit")
        row = dict(ordinal=0, evaluation="recording", selected=False, metrics={"spike_correlation": 0.1},
                   settings=dict(recording=3, window=8, loss=4, method=backup.trials.METHODS.index("P4Finetune")))
        batch = dict(schema=1, run=self.manifest["run"], version=self.manifest["version"],
                     recipe=self.manifest["recipe"], revision="", complete=True, offset=0, total=1, rows=[row])
        self.assertTrue(backup.trials.valid(batch))
        write_json(self.parent / "trial-queue" / (batch["run"] + "-0000.sent"), batch)
        with self.assertRaises(backup.Pause) as stopped:
            dict(backup.outputs(self.root, self.manifest))
        self.assertEqual(stopped.exception.status, "missing")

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
