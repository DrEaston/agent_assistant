"""Exercise the companion on a disposable, synthetic Git tree only."""

import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from apps.issues.research_jobs import Clearance, Directive, Journal, MAX_FIXTURE_BYTES, Sample
from scripts import research_inputs as local


class ResearchInputs(unittest.TestCase):
    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "core.autocrlf=false", *args], cwd=self.root, env=env).decode().strip()

    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = temp / "fixture"
        self.root.mkdir()
        self.db = temp / "journal.db"
        self.git("init", "-q")
        (self.root / "steps").mkdir()
        names = ("steps/prep.py", "steps/train.py", "steps/eval.py")
        for name in names:
            (self.root / name).write_bytes(name.encode())
        self.source = self.root / "seed"
        self.source.write_bytes(b"private fixture")
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        rev = self.git("rev-parse", "HEAD")
        slug = "dieter-research"
        self.inspect = local.LocalInputs(7, slug, self.root, rev, names, "seed")
        self.enterContext(patch.dict(os.environ, DIETER_LOCAL_REPOS=json.dumps({slug: str(self.root)})))
        if os.name != "nt":
            # Only the handle implementation is Windows-specific.
            self.enterContext(patch.object(local, "local_root", lambda root: root))
            self.enterContext(patch.object(local, "_open_local", lambda root, name: (root / name).open("rb")))

    def test_read_only_and_stage_specific(self):
        index = self.root / ".git" / "index"
        before = index.stat().st_mtime_ns
        with patch.dict(os.environ, GIT_DIR="missing", GIT_INDEX_FILE="wrong"):
            for stage, name in zip(("prepare", "train", "evaluate"), self.inspect.recipes):
                result = self.inspect(7, stage)
                self.assertIsNotNone(result)
                self.assertEqual(result.recipe, name.encode())
                self.assertEqual(result.source, b"private fixture" if stage == "prepare" else None)
                self.assertNotIn("private", repr(result))
        self.assertEqual(index.stat().st_mtime_ns, before)
        self.assertNotIn(str(self.root), repr(self.inspect))

    def test_only_matching_configured_root_build_and_stage(self):
        with patch.object(local, "_git") as git:
            for build, stage in ((True, "prepare"), (8, "prepare"), (7, "../seed")):
                self.assertIsNone(self.inspect(build, stage))
            with patch.dict(os.environ, DIETER_LOCAL_REPOS=json.dumps({"other": str(self.root)})):
                self.assertIsNone(replace(self.inspect, slug="other")(7, "prepare"))
                self.assertIsNone(self.inspect(7, "prepare"))
            self.assertIsNone(replace(self.inspect, root=self.root / "steps")(7, "prepare"))
            git.assert_not_called()

    def test_dirty_worktree_index_hidden_edits_and_new_commit(self):
        self.source.write_bytes(b"changed fixture")
        self.assertIsNone(self.inspect(7, "prepare"))
        self.git("add", "seed")
        self.source.write_bytes(b"private fixture")
        self.assertIsNone(self.inspect(7, "prepare"))
        self.git("add", "seed")
        for flag in ("assume-unchanged", "skip-worktree"):
            self.git("update-index", "--" + flag, "seed")
            self.assertIsNone(self.inspect(7, "prepare"))
            self.git("update-index", "--no-" + flag, "seed")
        self.git("commit", "--allow-empty", "-qm", "same inputs")
        self.assertIsNone(self.inspect(7, "prepare"))

    def test_ignored_extras_links_and_oversize(self):
        (self.root / ".git/info/exclude").write_text("ignored\n")
        extra = self.root / "ignored"
        extra.write_bytes(b"extra")
        self.assertIsNone(self.inspect(7, "train"))
        extra.unlink()
        alias = self.db.parent / "alias"
        os.link(self.source, alias)
        self.assertIsNone(self.inspect(7, "prepare"))
        alias.unlink()
        self.source.write_bytes(b"x" * (MAX_FIXTURE_BYTES + 1))
        self.git("add", "seed")
        self.git("commit", "-qm", "large")
        large = replace(self.inspect, revision=self.git("rev-parse", "HEAD"))
        self.assertIsNone(large(7, "prepare"))

    def test_unavailable_or_changed_during_verification(self):
        for error in (OSError(), subprocess.TimeoutExpired("private", 1)):
            with patch.object(local, "_git", side_effect=error):
                self.assertIsNone(self.inspect(7, "prepare"))
        with patch.object(local, "local_repos", side_effect=[{self.inspect.slug: self.root}, {}]):
            self.assertIsNone(self.inspect(7, "prepare"))
        with patch.object(local, "time") as clock:
            clock.monotonic.side_effect = [10, 16]
            self.assertIsNone(self.inspect(7, "prepare"))

    def test_index_change_while_reading_blocks_snapshot(self):
        read = local._snapshot

        def stage_change(*args):
            data = read(*args)
            if os.name == "nt":
                with self.assertRaises(OSError):
                    self.source.write_bytes(b"changed")
            self.git("update-index", "--force-remove", "seed")
            return data

        with patch.object(local, "_snapshot", side_effect=stage_change):
            self.assertIsNone(self.inspect(7, "prepare"))
        self.assertEqual(self.git("ls-files", "seed"), "")

    def test_reservation_rechecks_after_restart_and_consumes_exact_bytes(self):
        def digest(data):
            return hashlib.sha256(data).hexdigest()

        spec = Directive(7, 3, 4, "fixture", self.inspect.revision, 1, "paired",
                         (4, 8, 6), (1, 2, 1), 12, 4, 2, 3,
                         tuple(digest(name.encode()) for name in self.inspect.recipes),
                         digest(b"private fixture"))

        def journal():
            j = Journal(self.db, inspect_checkout=self.inspect, inspect_process=None,
                        inspect_artifact=None, clock=lambda: 100, binding=lambda: (1, "paired", "paired"),
                        measure=lambda *_: Sample(100, 50, 100, None, None),
                        clearance=lambda build, stage, token: Clearance(spec, stage, token, 99, 114))
            self.addCleanup(j.db.close)
            return j

        j = journal()
        j.register(spec, authorized=spec)
        args = spec, spec.worker, spec.revision
        reservation = j.claim(*args)[1]
        j.db.close()
        self.source.write_bytes(b"changed fixture")
        j = journal()
        self.assertIsNone(j.begin_launch(*args, reservation))
        self.assertEqual(j.summary(7)["state"], "blocked")
        self.assertNotIn(str(self.root), repr(j.summary(7)))
        self.source.write_bytes(b"private fixture")
        token = j.claim(*args)[1]
        launch = j.begin_launch(*args, token)
        self.source.write_bytes(b"later")
        self.assertEqual(launch.inputs.source, b"private fixture")
        self.assertEqual(launch.inputs.recipe, b"steps/prep.py")
        self.assertIsNone(j.begin_launch(*args, token))
