"""Synthetic local events only. No model, workstation inspection or live queue."""
import hashlib
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from apps.issues import research_files
from apps.issues.research_jobs import (
    MAX_FIXTURE_BYTES, Artifact, Checkout, Clearance, Directive, Journal, LocalGPU, ProcessEvidence, Sample,
)


class Lifecycle(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "local.db"
        self.checkouts = {
            name: Checkout("a"*40, True, name, name.encode(), b"seed" if name == "prepare" else None)
            for name in ("prepare", "train", "evaluate")
        }
        self.outputs = {}
        self.spec = Directive(7, 3, 4, "fixture", "a"*40, 1, "paired", (4, 8, 6), (1, 2, 1), 12, 4, 2, 3,
                              tuple(hashlib.sha256(c.recipe).hexdigest() for c in self.checkouts.values()),
                              hashlib.sha256(b"seed").hexdigest())
        self.free = Sample(100, 4, 12, 15, LocalGPU("", 0, 0, 0, False))
        self.current = self.free
        self.identity = (1, "paired", "paired")
        self.approved = {7: self.spec}
        self.evidence = None
        self.open()
        self.j.register(self.spec, authorized=self.spec)

    def journal(self):
        def measure(challenge, resource):
            if self.current.gpu is None:
                return self.current
            return replace(self.current, gpu=replace(self.current.gpu, challenge=challenge))

        return Journal(self.path, inspect_process=lambda token: self.evidence,
                       inspect_checkout=lambda build, stage: self.checkouts[stage],
                       inspect_artifact=lambda build, token, kind: self.outputs.get(token),
                       binding=lambda: self.identity, measure=measure, clock=lambda: 100,
                       clearance=self.clearance)

    def clearance(self, build, stage, reservation):
        return Clearance(self.approved.get(build), stage, reservation, 99, 114)

    def open(self):
        self.j = self.journal()
        self.addCleanup(self.j.db.close)

    def claim(self, sample=None, spec=None):
        self.current = sample or self.free
        return self.j.claim(spec or self.spec, "fixture", "a"*40)

    def event(self, token, state, output="", pid="12:345", **kw):
        self.evidence = ProcessEvidence(token, pid, state != "running")
        if state in ("completed", "checkpointed"):
            self.outputs[token] = Artifact(7, token, pid, output, state, b"synthetic output")
        return self.j.observe(7, "fixture", token, pid, state, output=output, **kw)

    def launch(self, reservation):
        launch = self.j.begin_launch(self.spec, "fixture", self.spec.revision, reservation)
        return launch.attempt if launch else None

    def run_stage(self, expected):
        (name, _, _, output), reservation, _ = self.claim()
        token = self.launch(reservation)
        self.assertEqual(name, expected)
        self.assertTrue(self.event(token, "running"))
        self.assertFalse(self.event(token, "completed", "wrong"))
        self.assertTrue(self.event(token, "completed", output))

    def test_launch_keeps_exact_verified_inputs_across_lookup_changes(self):
        def start():
            reservation = self.claim()[1]
            launch = self.j.begin_launch(self.spec, "fixture", self.spec.revision, reservation)
            self.assertFalse(self.j.db.in_transaction)
            self.assertNotIn(launch.attempt, repr(launch))
            self.assertNotIn("seed", repr(launch.inputs))
            self.assertTrue(self.event(launch.attempt, "running"))
            return launch

        prepare = start()
        self.checkouts.clear()
        self.assertEqual((prepare.inputs.recipe, prepare.inputs.source), (b"prepare", b"seed"))
        self.assertTrue(self.event(prepare.attempt, "completed", "dataset"))
        self.checkouts["train"] = Checkout(self.spec.revision, True, "train", b"train")
        training = start()
        self.assertIsNone(training.inputs.resume)
        self.evidence = ProcessEvidence(training.attempt, "12:345", True)
        self.outputs[training.attempt] = Artifact(
            7, training.attempt, "12:345", "checkpoint", "checkpointed", b"resume here")
        self.assertTrue(self.j.observe(7, "fixture", training.attempt, "12:345",
                                       "checkpointed", output="checkpoint"))
        self.open()
        resumed = start()
        self.assertIs(resumed.inputs.source, self.outputs[prepare.attempt].content)
        self.assertIs(resumed.inputs.resume, self.outputs[training.attempt].content)
        self.outputs.clear()
        self.assertTrue(self.event(resumed.attempt, "completed", "checkpoint"))
        self.checkouts["evaluate"] = Checkout(self.spec.revision, True, "evaluate", b"evaluate")
        evaluation = start()
        self.assertIs(evaluation.inputs.source, self.outputs[resumed.attempt].content)
        self.assertIsNone(evaluation.inputs.resume)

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

        def capture(challenge, resource):
            seen.append(replace(self.free, gpu=replace(self.free.gpu, challenge=challenge)))
            return dict(gpu="clear", vram=999, lease=challenge)

        self.j.measure = capture
        self.assertIsNone(self.claim())
        self.j.measure = lambda challenge, resource: seen[0]
        self.assertIsNone(self.claim())
        self.open()
        self.j.measure = lambda challenge, resource: seen[0]
        self.assertIsNone(self.claim())

    def test_local_measurements_recheck_cpu_then_block_unverified_gpu(self):
        from scripts import research_admission as local

        self.j.measure = local.measure
        with patch.object(local.time, "monotonic", return_value=100), \
                patch.object(local, "cpu_ram", return_value=(4, 12)) as available, \
                patch.object(local, "imaging_activity", return_value=True) as imaging, \
                patch.object(local, "_gpu_usage", return_value=(15, 0)) as gpu:
            for reading in (None, (101, 12), (2, 12), (4, 7)):
                available.return_value = (4, 12)
                reservation = self.claim()[1]
                available.return_value = reading
                self.assertIsNone(self.launch(reservation))
                self.assertEqual(self.j.summary(7)["state"], "blocked")
            available.return_value = (4, 12)
            self.run_stage("prepare")
            imaging.assert_not_called()
            gpu.assert_not_called()
            self.assertIsNone(self.claim())
            self.assertEqual(self.j.summary(7)["reason"], "imaging process detected")
            imaging.return_value = None
            self.assertIsNone(self.claim())
            self.assertEqual(self.j.summary(7)["reason"], "GPU busy or unknown")
            self.assertEqual(gpu.call_count, 2)
            self.assertEqual(imaging.call_count, 2)

    def test_only_approved_checkout_and_source_at_claim_and_launch(self):
        original = self.checkouts["prepare"]
        for invalid in (None, replace(original, clean=False), replace(original, clean=1),
                        replace(original, stage="train"), replace(original, revision="b"*40),
                        replace(original, recipe=b"changed"), replace(original, source=b"changed"),
                        replace(original, source=None), replace(original, source=b"")):
            self.checkouts["prepare"] = invalid
            self.assertIsNone(self.claim())
            self.checkouts["prepare"] = original
            reservation = self.claim()[1]
            self.checkouts["prepare"] = invalid
            self.assertIsNone(self.launch(reservation))
            self.assertEqual(self.j.summary(7)["state"], "blocked")
        self.checkouts["prepare"] = original
        self.run_stage("prepare")
        self.checkouts["train"] = replace(self.checkouts["train"], recipe=original.recipe)
        self.assertIsNone(self.claim())

    def test_directive_binds_all_recipe_and_source_digests(self):
        for invalid in (replace(self.spec, recipe_digests=()), replace(self.spec, source_digest=""),
                        replace(self.spec, recipe_digests=("g"*64,)*3)):
            with self.assertRaises(ValueError):
                self.j.register(invalid, authorized=invalid)
        for changed in (replace(self.spec, source_digest="c"*64),
                        replace(self.spec, recipe_digests=("c"*64,)*3)):
            with self.assertRaises(PermissionError):
                self.j.register(changed, authorized=changed)

    def test_output_label_or_foreign_artifact_cannot_release_job(self):
        token = self.launch(self.claim()[1])
        self.assertTrue(self.event(token, "running"))
        self.evidence = ProcessEvidence(token, "12:345", True)
        good = Artifact(7, token, "12:345", "dataset", "completed", b"private data")
        args = 7, "fixture", token, "12:345", "completed"
        for invalid in (None, replace(good, build=8), replace(good, attempt="other"),
                        replace(good, process="12:346"), replace(good, kind="metrics"),
                        replace(good, outcome="checkpointed"), replace(good, content=b""),
                        replace(good, content=b"x"*(MAX_FIXTURE_BYTES + 1))):
            self.outputs[token] = invalid
            self.assertFalse(self.j.observe(*args, output="dataset"))
            self.assertIsNone(self.claim())
        self.outputs[token] = good
        self.assertFalse(self.j.observe(*args, output="../dataset"))
        self.assertTrue(self.j.observe(*args, output="dataset"))
        self.assertNotIn(good.content, self.path.read_bytes())
        for value in (token, good.process, hashlib.sha256(good.content).hexdigest()):
            self.assertNotIn(value, str(self.j.summary(7)))

    def test_resume_rechecks_both_dataset_and_exact_checkpoint_after_restart(self):
        self.run_stage("prepare")
        dataset, = self.outputs.values()
        token = self.launch(self.claim()[1])
        self.assertTrue(self.event(token, "running"))
        self.assertTrue(self.event(token, "checkpointed", "checkpoint"))
        checkpoint = self.outputs[token]
        self.open()
        for item in (dataset, checkpoint):
            for invalid in (None, replace(item, content=b"modified"), replace(item, attempt="other")):
                self.outputs[item.attempt] = invalid
                self.assertIsNone(self.claim())
                self.outputs[item.attempt] = item
                _, reservation, resume = self.claim()
                self.assertEqual(token, resume)
                self.outputs[item.attempt] = invalid
                self.assertIsNone(self.launch(reservation))
                self.outputs[item.attempt] = item
        self.run_stage("train")
        final = list(self.outputs.values())[-1]
        self.outputs[final.attempt] = checkpoint
        self.assertIsNone(self.claim())
        self.outputs[final.attempt] = final
        self.run_stage("evaluate")

    def test_failed_output_lookup_or_pairing_change_keeps_reservation(self):
        token = self.launch(self.claim()[1])
        self.assertTrue(self.event(token, "running"))

        def missing(*args):
            raise OSError("local lookup failed")

        self.j.inspect_artifact = missing
        self.assertFalse(self.event(token, "completed", "dataset"))
        self.open()
        self.j.binding = iter([self.identity, self.identity, None]).__next__
        self.assertFalse(self.event(token, "completed", "dataset"))
        self.open()
        self.assertIsNone(self.claim())
        self.assertTrue(self.event(token, "completed", "dataset"))

    def test_large_output_verified_outside_transaction_and_rechecked_on_launch(self):
        token = self.launch(self.claim()[1])
        self.assertTrue(self.event(token, "running"))
        self.evidence = ProcessEvidence(token, "12:345", True)
        data = b"x" * (MAX_FIXTURE_BYTES + 1)
        path = self.path.parent.resolve() / research_files._filename(7, token, "dataset")
        path.write_bytes(data)
        if os.name != "nt":
            # CI still exercises streaming and the journal. Only Windows can test sharing.
            self.enterContext(patch.object(research_files, "_open_local",
                                           lambda root, name: (root / name).open("rb")))
        original = research_files._hash_stream

        def checked(*args):
            self.assertFalse(self.j.db.in_transaction)
            return original(*args)

        def verify():
            return research_files.verify_output(path.parent, 7, token, "dataset",
                                                max_bytes=len(data), timeout_seconds=10)

        def supply(verified):
            self.outputs[token] = Artifact(7, token, "12:345", "dataset", "completed", verified)

        with patch.object(research_files, "_hash_stream", checked):
            with verify() as verified:
                supply(verified)
                self.assertTrue(self.j.observe(7, "fixture", token, "12:345", "completed", output="dataset"))
            self.open()
            self.assertIsNone(self.claim())  # closed handle
            with verify() as verified:
                supply(verified)
                reservation = self.claim()[1]
            path.write_bytes(b"y" * len(data))
            with verify() as verified:
                supply(verified)
                self.assertIsNone(self.launch(reservation))
            path.write_bytes(data)
            with verify() as verified:
                supply(verified)
                reservation = self.claim()[1]
                calls = []

                def release(build, stage, reservation):
                    calls.append(stage)
                    if len(calls) == 2:
                        verified._stream.close()
                    return self.clearance(build, stage, reservation)

                with patch.object(self.j, "clearance", release):
                    self.assertIsNone(self.launch(reservation))
                self.assertEqual(calls, ["train", "train"])
                self.assertEqual(self.j.summary(7)["state"], "blocked")
            with verify() as verified:
                supply(verified)
                reservation = self.claim()[1]
                launch = self.j.begin_launch(self.spec, "fixture", self.spec.revision, reservation)
                self.outputs.clear()
                self.assertIs(launch.inputs.source, verified)
                self.assertEqual(b"".join(launch.inputs.source.chunks()), data)
            with self.assertRaises(ValueError):
                next(launch.inputs.source.chunks())
        self.assertNotIn(str(path), str(self.j.summary(7)))

    def test_only_latest_verified_training_checkpoint_can_resume(self):
        self.run_stage("prepare")
        first = self.launch(self.claim()[1])
        self.assertTrue(self.event(first, "running"))
        self.assertTrue(self.event(first, "checkpointed", "checkpoint"))
        second = self.launch(self.claim()[1])
        self.assertTrue(self.event(second, "running"))
        self.evidence = ProcessEvidence(second, "12:345", True)
        self.outputs[second] = self.outputs[first]
        self.assertFalse(self.j.observe(7, "fixture", second, "12:345", "checkpointed",
                                        output="checkpoint"))
        self.assertTrue(self.event(second, "checkpointed", "checkpoint"))
        self.open()
        self.outputs.pop(first)
        self.assertEqual(self.claim()[2], second)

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
        self.j.measure = lambda challenge, resource: None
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
        self.assertTrue(self.event(token, "unknown"))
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
        token = attempts[0].attempt
        self.assertFalse(self.event(reservation, "running"))
        self.assertTrue(self.event(token, "running"))
        self.assertFalse(self.j.observe(7, "other", token, "12:345", "cancelled"))
        self.assertTrue(self.event(token, "cancelled"))
        self.assertIsNotNone(self.claim(spec=other))

    def test_clearance_scope_and_expiry_before_measurement(self):
        valid = self.clearance(7, "prepare", "")
        for invalid in (self.spec, replace(valid, issued=True), replace(valid, issued=101),
                        replace(valid, expires=100), replace(valid, expires=115),
                        replace(valid, expires=float("nan")), replace(valid, stage="train"),
                        replace(valid, reservation="old")):
            with self.subTest(grant=invalid), patch.object(self.j, "clearance", return_value=invalid), \
                    patch.object(self.j, "measure") as measure:
                self.assertIsNone(self.claim())
                measure.assert_not_called()

    def test_recovered_reservation_requires_its_own_launch_clearance(self):
        first = self.claim()[1]
        self.open()
        with patch.object(self.j, "clearance", return_value=self.clearance(7, "prepare", "")):
            self.assertIsNone(self.launch(first))
        second = self.claim()[1]
        with patch.object(self.j, "clearance", return_value=self.clearance(7, "prepare", first)):
            self.assertIsNone(self.launch(second))
        self.assertNotIn(first, str(self.j.summary(7)))
        self.assertIsNotNone(self.launch(self.claim()[1]))

    def test_launch_blocks_if_clearance_expires_or_changes_during_check(self):
        for end, expiry in ((114, 114), (101, 113)):
            reservation = self.claim()[1]
            grant = self.clearance(7, "prepare", reservation)
            with patch.object(self.j, "clock", side_effect=[100, end]), \
                    patch.object(self.j, "clearance", side_effect=[grant, replace(grant, expires=expiry)]):
                self.assertIsNone(self.launch(reservation))
            self.assertEqual(self.j.summary(7)["state"], "blocked")
            self.assertIsNone(self.launch(reservation))

    def test_pairing_change_during_final_clearance_blocks_launch(self):
        reservation = self.claim()[1]
        grant = self.clearance(7, "prepare", reservation)
        calls = []

        def lookup(*args):
            calls.append(args)
            if len(calls) == 2:
                self.identity = None
            return grant

        self.j.clearance = lookup
        self.assertIsNone(self.launch(reservation))
        self.assertEqual(calls, [(7, "prepare", reservation)] * 2)
        self.assertEqual(self.j.summary(7)["reason"], "device unavailable")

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

        def revoke(build, stage, reservation):
            calls.append((build, stage))
            return self.clearance(build, stage, reservation) if len(calls) == 1 else None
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

        def replay(challenge, resource):
            samples.append(measure(challenge, resource))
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

    def test_stop_during_start_survives_restart_without_releasing_lane(self):
        reservation = self.claim()[1]
        token = self.launch(reservation)
        args = self.spec, "fixture", self.spec.revision
        self.assertFalse(self.j.request_cancel(*args, reservation))
        self.assertTrue(self.j.request_cancel(*args, token))
        self.open()
        self.assertTrue(self.j.request_cancel(*args, token))
        self.assertIsNone(self.j.cancellation_target(*args))
        self.assertEqual(self.j.summary(7)["state"], "unknown")
        self.evidence = ProcessEvidence(token, "12:345", False)
        self.assertEqual(self.j.cancellation_target(*args), self.evidence)
        self.assertTrue(self.event(token, "running", progress=44))
        self.open()
        summary = self.j.summary(7)
        self.assertEqual(summary["reason"], "cancellation requested")
        self.assertEqual(summary["progress"], 44)
        self.assertNotIn(token, str(summary))
        self.assertNotIn("12:345", str(summary))
        other = replace(self.spec, build=8)
        self.approved[8] = other
        self.j.register(other, authorized=other)
        self.assertIsNone(self.claim(spec=other))
        self.evidence = replace(self.evidence, exited=True)
        self.assertIsNone(self.j.cancellation_target(*args))
        self.assertIsNone(self.claim(spec=other))
        self.assertTrue(self.event(token, "cancelled"))
        self.assertFalse(self.j.request_cancel(*args, token))
        self.assertIsNone(self.j.cancellation_target(*args))
        self.assertEqual(self.j.summary(7)["state"], "cancelled")
        self.assertEqual(self.j.summary(7)["reason"], "")
        self.assertIsNotNone(self.claim(spec=other))

    def test_stop_requires_matching_job_pairing_and_live_process(self):
        args = self.spec, "fixture", self.spec.revision
        reservation = self.claim()[1]
        self.assertFalse(self.j.request_cancel(*args, reservation))
        token = self.launch(reservation)
        self.assertTrue(self.event(token, "running"))
        original = self.evidence
        self.assertIsNone(self.j.cancellation_target(*args))
        for invalid in ((replace(self.spec, owner=2), *args[1:]),
                        (self.spec, "other", args[2]), (self.spec, "fixture", "b"*40)):
            self.assertFalse(self.j.request_cancel(*invalid, token))
        with patch.object(self.j, "binding", return_value=(1, "paired", None)):
            self.assertFalse(self.j.request_cancel(*args, token))
        self.assertIsNone(self.j.cancellation_target(*args))
        self.approved.clear()  # Revoking launch approval must not prevent stopping.
        self.assertTrue(self.j.request_cancel(*args, token))
        for invalid in (None, replace(original, identity="12:346"),
                        replace(original, attempt=reservation), replace(original, exited=True)):
            self.evidence = invalid
            self.assertIsNone(self.j.cancellation_target(*args))
        self.evidence = original
        with patch.object(self.j, "binding", side_effect=[self.identity, (2, "paired", "paired")]):
            self.assertIsNone(self.j.cancellation_target(*args))
        self.assertEqual(self.j.cancellation_target(*args), original)

    def test_stop_fences_checkpoint_and_stale_attempt_after_resume(self):
        self.run_stage("prepare")
        args = self.spec, "fixture", self.spec.revision
        first = self.launch(self.claim()[1])
        self.assertTrue(self.event(first, "running"))
        self.assertTrue(self.event(first, "checkpointed", "checkpoint"))
        token = self.launch(self.claim()[1])
        self.assertTrue(self.event(token, "running"))
        self.assertFalse(self.j.request_cancel(*args, first))
        self.assertIsNone(self.j.cancellation_target(*args))
        self.assertTrue(self.j.request_cancel(*args, token))
        self.assertFalse(self.event(token, "checkpointed", "wrong"))
        self.assertTrue(self.event(token, "checkpointed", "checkpoint"))
        self.open()
        self.assertEqual(self.j.summary(7)["state"], "cancelled")
        self.assertIsNone(self.claim())

    def test_stop_and_completion_serialize_across_connections(self):
        token = self.launch(self.claim()[1])
        self.assertTrue(self.event(token, "running"))
        self.evidence = replace(self.evidence, exited=True)
        self.outputs[token] = Artifact(7, token, "12:345", "dataset", "completed", b"ready")

        def race(stop):
            journal = self.journal()
            try:
                if stop:
                    return journal.request_cancel(self.spec, "fixture", self.spec.revision, token)
                return journal.observe(7, "fixture", token, "12:345", "completed", output="dataset")
            finally:
                journal.db.close()

        with ThreadPoolExecutor(2) as pool:
            stopped, finished = pool.map(race, (True, False))
        self.assertTrue(finished)
        self.open()
        self.assertEqual(self.j.summary(7)["state"], "cancelled" if stopped else "queued")
        self.assertEqual(self.j.summary(7)["stage"], "prepare" if stopped else "train")
        self.assertEqual(self.claim() is None, stopped)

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

    def recover(self):
        return self.j.reconcile(self.spec, "fixture", self.spec.revision)

    def test_restart_before_first_event_recovers_only_original_attempt(self):
        reservation = self.claim()[1]
        self.assertIsNone(self.recover())
        token = self.launch(reservation)
        self.open()
        original = ProcessEvidence(token, "12:345", False)
        for invalid in (None, True, replace(original, attempt=reservation),
                        replace(original, identity="12"), replace(original, exited=0)):
            self.evidence = invalid
            self.assertIsNone(self.recover())
            self.assertEqual(self.j.summary(7)["state"], "unknown")
            self.assertIsNone(self.claim())
            self.assertIsNone(self.launch(reservation))
        self.j.inspect_process = lambda attempt: original if attempt == token else None
        self.assertIsNone(self.j.reconcile(self.spec, "other", self.spec.revision))
        self.assertIsNone(self.j.reconcile(self.spec, "fixture", "b"*40))
        self.assertEqual(self.recover(), original)
        self.assertEqual(self.recover(), original)
        self.assertEqual(self.j.summary(7)["state"], "running")
        self.assertNotIn(token, str(self.j.summary(7)))
        self.assertNotIn(original.identity, str(self.j.summary(7)))
        self.assertIsNone(self.claim())

    def test_restart_retains_identity_and_progress_through_uncertainty(self):
        token = self.launch(self.claim()[1])
        self.assertTrue(self.event(token, "running", progress=45))
        original = self.evidence
        self.open()

        def unavailable(attempt):
            raise OSError

        self.j.inspect_process = unavailable
        self.assertIsNone(self.recover())
        self.open()
        for invalid in (None, replace(original, identity="12:346"),
                        replace(original, identity="13:345"), replace(original, attempt="foreign")):
            self.evidence = invalid
            self.assertIsNone(self.recover())
            self.assertFalse(self.j.observe(7, "fixture", token, "12:345", "running"))
            self.assertEqual(self.j.summary(7)["progress"], 45)
            self.assertEqual(self.j.summary(7)["state"], "unknown")
        self.evidence = original
        self.assertEqual(self.recover(), original)
        self.assertEqual(self.j.summary(7)["progress"], 45)

    def test_pairing_must_survive_local_lookup(self):
        token = self.launch(self.claim()[1])
        self.evidence = ProcessEvidence(token, "12:345", False)
        for other in ((2, "paired", "paired"), (1, "other", "other"), (1, "paired", None)):
            self.j.binding = iter([self.identity, other]).__next__
            self.assertIsNone(self.recover())
            self.j.binding = iter([self.identity, other]).__next__
            self.assertFalse(self.j.observe(7, "fixture", token, "12:345", "running"))
        self.open()
        self.assertEqual(self.recover(), self.evidence)

    def test_exit_before_first_update_needs_verified_outcome(self):
        token = self.launch(self.claim()[1])
        self.open()
        self.evidence = ProcessEvidence(token, "12:345", True)
        self.assertEqual(self.recover(), self.evidence)
        self.assertEqual(self.j.summary(7)["state"], "unknown")
        self.assertIsNone(self.claim())
        self.assertFalse(self.j.observe(7, "fixture", token, "12:345", "running"))
        self.assertFalse(self.j.observe(7, "fixture", token, "12:345", "completed"))
        self.assertTrue(self.j.observe(7, "fixture", token, "12:345", "failed"))
        self.assertIsNone(self.recover())
        self.assertEqual(self.j.summary(7)["state"], "failed")

    def test_terminal_events_cannot_release_unverified_job(self):
        self.run_stage("prepare")
        token = self.launch(self.claim()[1])
        self.assertTrue(self.event(token, "running"))
        other = replace(self.spec, build=8)
        self.approved[8] = other
        self.j.register(other, authorized=other)
        exited = replace(self.evidence, exited=True)
        for invalid in (self.evidence, None, replace(exited, identity="12:346"),
                        replace(exited, attempt="foreign"), replace(exited, exited=1)):
            self.evidence = invalid
            for state in ("completed", "checkpointed", "cancelled", "failed"):
                self.assertFalse(self.j.observe(7, "fixture", token, "12:345", state, output="checkpoint"))
                self.assertIsNone(self.claim(spec=other))
        self.evidence = exited
        self.assertTrue(self.j.observe(7, "fixture", token, "12:345", "cancelled"))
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
