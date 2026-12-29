"""Synthetic local events only. No model, workstation inspection or live queue."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from apps.issues.research_jobs import Directive, Journal, LocalGPU, LocalProcess, Sample


class Lifecycle(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "local.db"
        self.spec = Directive(7, 3, 4, "fixture", "a"*40, 1, "paired", (4, 8, 6), (1, 2, 1), 12, 4, 2, 3)
        self.free = Sample(100, 4, 12, 15, LocalGPU("", 0, 0, 0, False))
        self.current = self.free
        self.identity = (1, "paired", "paired")
        self.approved = {7: self.spec}
        self.observed = None
        self.files = {}
        self.open()
        self.j.register(self.spec, authorized=self.spec)

    def journal(self):
        def measure(challenge):
            if self.current.gpu is None:
                return self.current
            return replace(self.current, gpu=replace(self.current.gpu, challenge=challenge))

        def inspect_process(build, stage, challenge):
            return replace(self.observed, challenge=challenge) if self.observed else None

        return Journal(self.path, binding=lambda: self.identity, measure=measure, clock=lambda: 100,
                       inspect_process=inspect_process,
                       artifact_digest=lambda *key: self.files.get(key),
                       clearance=lambda build, stage: self.approved.get(build))

    def open(self):
        self.j = self.journal()
        self.addCleanup(self.j.db.close)

    def claim(self, sample=None, spec=None):
        self.current = sample or self.free
        return self.j.claim(spec or self.spec, "fixture", "a"*40)

    def reconcile(self):
        return self.j.reconcile(self.spec, "fixture", self.spec.revision)

    def event(self, token, state, output="", pid="12:345", exited=None, **kw):
        if exited is None:
            exited = state != "running"
        if output:
            self.files[self.spec, self.j.summary(7)["stage"], token, output] = "c"*64
        self.observed = LocalProcess("", token, *map(int, pid.split(":")), state, exited, output=output, **kw)
        return self.reconcile()

    def launch(self, reservation):
        return self.j.begin_launch(self.spec, "fixture", self.spec.revision, reservation)

    def run_stage(self, expected):
        (name, _, _, output), reservation, _ = self.claim()
        token = self.launch(reservation)
        self.assertEqual(name, expected)
        self.assertTrue(self.event(token, "running"))
        self.assertFalse(self.event(token, "completed", "wrong"))
        self.assertTrue(self.event(token, "completed", output))

    def test_chain(self):
        imaging = replace(self.free, gpu=replace(self.free.gpu, imaging_active=True))
        self.assertEqual(self.j.summary(7)["state"], "queued")
        (_, resource, _, _), reservation, _ = self.claim(imaging)
        token = self.launch(reservation)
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
        _, reservation, _ = self.claim()
        token = self.launch(reservation)
        self.j.db.close()
        self.open()
        self.assertIsNone(self.claim())
        self.assertTrue(self.event(token, "running", progress=20))
        self.assertFalse(self.event(token, "running", progress=101))
        self.assertFalse(self.event(token, "unknown"))
        self.assertEqual(self.j.summary(7)["state"], "unknown")
        self.assertIsNone(self.claim())
        self.assertFalse(self.event(token, "cancelled", pid="12:346"))
        self.assertTrue(self.event(token, "running"))
        self.assertEqual(self.j.summary(7)["progress"], 20)
        self.assertTrue(self.event(token, "checkpointed", "checkpoint"))
        self.assertIsNone(self.claim(replace(self.free, gpu=replace(self.free.gpu, imaging_active=True))))
        _, reservation, resume = self.claim()
        self.assertEqual(resume, token)
        new = self.launch(reservation)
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
        reservation = winners[0][1]
        other = replace(self.spec, build=8)
        self.approved[8] = other
        self.j.register(other, authorized=other)
        self.assertIsNone(self.claim(spec=other))
        self.assertFalse(self.event(reservation, "running"))

        def launch(_):
            journal = self.journal()
            try:
                return journal.begin_launch(self.spec, "fixture", self.spec.revision, reservation)
            finally:
                journal.db.close()
        with ThreadPoolExecutor(2) as pool:
            attempts = [x for x in pool.map(launch, range(2)) if x]
        self.assertEqual(len(attempts), 1)
        token = attempts[0]
        self.assertFalse(self.event(reservation, "running"))
        self.assertTrue(self.event(token, "running"))
        self.assertFalse(self.j.reconcile(self.spec, "other", self.spec.revision))
        self.assertTrue(self.event(token, "cancelled"))
        self.assertIsNotNone(self.claim(spec=other))

    def test_launch_rechecks_stage_clearance_before_and_after_sample(self):
        self.run_stage("prepare")
        for invalid in (None, True, replace(self.spec, report=5), replace(self.spec, owner=True)):
            self.approved[7] = invalid
            self.assertIsNone(self.claim())
            self.approved[7] = self.spec
            _, reservation, _ = self.claim()
            self.approved[7] = invalid
            self.assertIsNone(self.launch(reservation))
            self.assertEqual(self.j.summary(7)["state"], "blocked")
        self.approved[7] = self.spec
        _, reservation, _ = self.claim()
        calls = []

        def revoke(build, stage):
            calls.append((build, stage))
            return self.spec if len(calls) == 1 else None
        self.j.clearance = revoke
        self.assertIsNone(self.launch(reservation))
        self.assertEqual(calls, [(7, "train"), (7, "train")])
        self.open()
        _, new, _ = self.claim()
        self.assertIsNone(self.launch(reservation))
        self.assertIsNotNone(self.launch(new))

    def test_launch_requires_fresh_resources_and_pairing(self):
        self.run_stage("prepare")
        for sample in (replace(self.free, gpu=replace(self.free.gpu, active_engines=1)),
                       replace(self.free, gpu=None), replace(self.free, free_vram=14),
                       replace(self.free, free_cpu=3), replace(self.free, free_ram=11)):
            _, reservation, _ = self.claim()
            self.current = sample
            self.assertIsNone(self.launch(reservation))
        _, reservation, _ = self.claim()
        self.j.binding = iter([self.identity, (1, "other", "other")]).__next__
        self.assertIsNone(self.launch(reservation))
        self.open()
        samples = []
        measure = self.j.measure

        def replay(challenge):
            samples.append(measure(challenge))
            return samples[0]
        self.j.measure = replay
        _, reservation, _ = self.claim()
        self.assertIsNone(self.launch(reservation))
        self.assertEqual(len(samples), 2)
        self.assertNotEqual(samples[0].gpu.challenge, samples[1].gpu.challenge)

    def test_restart_can_recover_reservation_but_never_repeat_intent(self):
        args = self.spec, "fixture", self.spec.revision
        pending = self.claim()
        reservation = pending[1]
        self.open()
        self.assertEqual(self.j.pending_reservation(*args), pending)
        self.assertIsNone(self.j.begin_launch(self.spec, "other", self.spec.revision, reservation))
        self.assertIsNone(self.j.begin_launch(self.spec, "fixture", "b"*40, reservation))
        self.assertIsNone(self.launch("wrong"))
        self.assertIsNotNone(self.launch(reservation))
        self.open()
        self.assertIsNone(self.j.pending_reservation(*args))
        self.assertIsNone(self.launch(reservation))
        self.assertFalse(self.j.cancel_reservation(*args, reservation))
        self.assertIsNone(self.claim())

    def test_cancellation_and_launch_have_only_one_winner(self):
        _, reservation, _ = self.claim()
        args = self.spec, "fixture", self.spec.revision, reservation
        self.assertFalse(self.j.cancel_reservation(*args[:-1], "wrong"))
        self.identity = (2, "paired", "paired")
        self.assertFalse(self.j.cancel_reservation(*args))
        self.assertIsNone(self.j.pending_reservation(*args[:-1]))
        self.identity = (1, "paired", "paired")

        def race(cancel):
            journal = self.journal()
            try:
                return journal.cancel_reservation(*args) if cancel else journal.begin_launch(*args)
            finally:
                journal.db.close()
        with ThreadPoolExecutor(2) as pool:
            cancelled, launched = pool.map(race, (True, False))
        self.assertNotEqual(cancelled, bool(launched))
        self.assertEqual(self.j.summary(7)["state"], "cancelled" if cancelled else "starting")
        self.assertIsNone(self.launch(reservation))
        self.assertIsNone(self.claim())

    def test_cancel_before_launch_is_terminal_across_restart(self):
        _, reservation, _ = self.claim()
        self.assertTrue(self.j.cancel_reservation(self.spec, "fixture", self.spec.revision, reservation))
        self.open()
        self.assertIsNone(self.launch(reservation))
        self.assertIsNone(self.claim())
        self.assertFalse(self.event(reservation, "running"))
        self.assertEqual(self.j.summary(7)["state"], "cancelled")

    def test_failed_launch_check_preserves_checkpoint_for_fresh_reservation(self):
        self.run_stage("prepare")
        token = self.launch(self.claim()[1])
        self.assertTrue(self.event(token, "running"))
        self.assertTrue(self.event(token, "checkpointed", "checkpoint"))
        _, reservation, _ = self.claim()
        self.j.clock = iter([100, 115]).__next__
        self.assertIsNone(self.launch(reservation))
        self.open()
        _, new, resume = self.claim()
        self.assertEqual(resume, token)
        self.assertIsNotNone(self.launch(new))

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
