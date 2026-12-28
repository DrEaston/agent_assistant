"""Synthetic local events only. No model, workstation inspection or live queue."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from apps.issues.research_jobs import Directive, Journal, LocalGPU, Sample


class Lifecycle(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "local.db"
        self.spec = Directive(7, 3, 4, "fixture", "a"*40, 1, "paired", (4, 8, 6), (1, 2, 1), 12, 4, 2, 3)
        self.free = Sample(100, 4, 12, 15, LocalGPU("", 0, 0, 0, False))
        self.current = self.free
        self.identity = (1, "paired", "paired")
        self.open()
        self.j.register(self.spec, authorized=self.spec)

    def journal(self):
        def measure(challenge):
            if self.current.gpu is None:
                return self.current
            return replace(self.current, gpu=replace(self.current.gpu, challenge=challenge))

        return Journal(self.path, binding=lambda: self.identity, measure=measure, clock=lambda: 100)

    def open(self):
        self.j = self.journal()
        self.addCleanup(self.j.db.close)

    def claim(self, sample=None, spec=None):
        self.current = sample or self.free
        return self.j.claim(spec or self.spec, "fixture", "a"*40)

    def event(self, token, state, output="", pid="12:345", **kw):
        return self.j.observe(7, "fixture", token, pid, state, output=output, **kw)

    def run_stage(self, expected):
        (name, _, _, output), token, _ = self.claim()
        self.assertEqual(name, expected)
        self.assertTrue(self.event(token, "running"))
        self.assertFalse(self.event(token, "completed", "wrong"))
        self.assertTrue(self.event(token, "completed", output))

    def test_chain(self):
        imaging = replace(self.free, gpu=replace(self.free.gpu, imaging_active=True))
        self.assertEqual(self.j.summary(7)["state"], "queued")
        (_, resource, _, _), token, _ = self.claim(imaging)
        self.assertEqual(resource, "cpu")
        self.assertTrue(self.event(token, "running"))
        self.assertTrue(self.event(token, "completed", "dataset"))
        for sample in (imaging, replace(self.free, gpu=None), replace(self.free, free_vram=None),
                       replace(self.free, free_vram=14), replace(self.free, free_ram=11),
                       replace(self.free, free_cpu=3), replace(self.free, measured=84),
                       replace(self.free, measured=101)):
            self.assertIsNone(self.claim(sample))
            self.assertEqual(self.j.summary(7)["state"], "blocked")
        self.assertEqual(self.j.summary(7)["depends_on"], "prepare")
        self.run_stage("train")
        self.run_stage("evaluate")
        self.assertEqual(self.j.summary(7), dict(build=7, project=3, report=4, stage="evaluate",
                         resource="cpu", state="completed", depends_on="train", reason="",
                         progress=100, artifact="metrics"))
        self.j.register(self.spec, authorized=self.spec)
        self.assertIsNone(self.claim())

    def test_display_and_replay_never_admit(self):
        self.run_stage("prepare")
        seen = []

        def capture(challenge):
            seen.append(replace(self.free, gpu=replace(self.free.gpu, challenge=challenge)))
            return dict(gpu="clear", vram=999, lease=challenge)

        self.j.measure = capture
        self.assertIsNone(self.claim())
        self.j.measure = lambda challenge: seen[0]
        self.assertIsNone(self.claim())
        self.open()
        self.j.measure = lambda challenge: seen[0]
        self.assertIsNone(self.claim())

    def test_desktop_or_incomplete_visibility_blocks(self):
        self.run_stage("prepare")
        for field in ("compute_processes", "graphics_processes", "active_engines"):
            for value in (1, None, False, -1, 0.0):
                gpu = replace(self.free.gpu, **{field: value})
                self.assertIsNone(self.claim(replace(self.free, gpu=gpu)))
        for value in (None, 0, True):
            gpu = replace(self.free.gpu, imaging_active=value)
            self.assertIsNone(self.claim(replace(self.free, gpu=gpu)))
        self.run_stage("train")

    def test_binding_and_expiry_during_measurement(self):
        self.run_stage("prepare")
        for binding in ((True, "paired", "paired"), (2, "paired", "paired"), (1, "other", "paired"),
                        (1, "other", "other"), (1, "paired", None), None):
            self.j.binding = iter([self.identity, binding]).__next__
            self.assertIsNone(self.claim())
        self.open()
        self.j.clock = iter([100, 115]).__next__
        self.assertIsNone(self.claim())
        self.open()
        self.assertIsNone(self.claim(replace(self.free, measured=99)))
        self.j.measure = lambda challenge: None
        self.assertIsNone(self.claim())

    def test_restart_and_resume(self):
        self.run_stage("prepare")
        _, token, _ = self.claim()
        self.j.db.close()
        self.open()
        self.assertIsNone(self.claim())
        self.assertTrue(self.event(token, "running", progress=20))
        self.assertFalse(self.event(token, "running", progress=101))
        self.assertTrue(self.event(token, "unknown"))
        self.assertIsNone(self.claim())
        self.assertFalse(self.event(token, "cancelled", pid="12:346"))
        self.assertTrue(self.event(token, "running"))
        self.assertEqual(self.j.summary(7)["progress"], 20)
        self.assertTrue(self.event(token, "checkpointed", "checkpoint"))
        self.assertIsNone(self.claim(replace(self.free, gpu=replace(self.free.gpu, imaging_active=True))))
        _, new, resume = self.claim()
        self.assertEqual(resume, token)
        self.assertFalse(self.event(token, "running"))
        self.assertTrue(self.event(new, "running", pid="13:500"))
        self.assertTrue(self.event(new, "failed", pid="13:500"))
        self.assertIsNone(self.claim())

    def test_two_slots_one_launch(self):
        def race(_):
            journal = self.journal()
            try:
                return journal.claim(self.spec, "fixture", self.spec.revision)
            finally:
                journal.db.close()
        with ThreadPoolExecutor(2) as pool:
            winners = [x for x in pool.map(race, range(2)) if x]
        self.assertEqual(len(winners), 1)
        token = winners[0][1]
        other = replace(self.spec, build=8)
        self.j.register(other, authorized=other)
        self.assertIsNone(self.claim(spec=other))
        self.assertTrue(self.event(token, "running"))
        self.assertFalse(self.j.observe(7, "other", token, "12:345", "cancelled"))
        self.assertTrue(self.event(token, "cancelled"))
        self.assertIsNotNone(self.claim(spec=other))

    def test_scope(self):
        changed = replace(self.spec, project=8)
        for approval in (None, changed, self.spec):
            with self.assertRaises(PermissionError):
                self.j.register(changed, authorized=approval)
        with self.assertRaises(ValueError):
            self.claim(spec=replace(self.spec, cpu=(1, -1, 1)))
        self.assertIsNone(self.claim(spec=changed))
        self.assertIsNone(self.j.claim(self.spec, "other", self.spec.revision))
        self.assertIsNone(self.j.claim(self.spec, "fixture", "b"*40))
