"""Private recording preparation and the allowlisted transfer check."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.chat import lab_trials
from core.chat.lab_recipes import build_argv, HELDOUT, HELDOUT_ADAPT, HELDOUT_HYBRID, CAMPAIGNS
from core.chat.lab_scoring import ADAPT_ROWS, HELDOUT_ROWS, HYBRID_ROWS, champion, clean_scorecard
from scripts import lab_evidence
from scripts.calcium_bakeoff import heldout, run_bakeoff


class HeldOut(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.root = Path(private.name)

    def test_series_is_numeric_and_rejects_gaps_and_other_movies(self):
        paths = [self.root / f"test_FITC_roi_001_t{i}.TIF" for i in range(1, 11)]
        for path in [*reversed(paths), self.root / "test_FITC_roi_001_thumb_t1.TIF", self.root / "still.tif"]:
            path.touch()
        self.assertEqual(heldout.frame_files(self.root), paths)
        (self.root / "test_FITC_roi_002_t11.tif").touch()
        with self.assertRaises(ValueError):
            heldout.frame_files(self.root)
        (self.root / "test_FITC_roi_002_t11.tif").unlink()
        paths[3].unlink()
        with self.assertRaises(ValueError):
            heldout.frame_files(self.root)

    def test_private_settings_and_numeric_evidence(self):
        with patch.dict(os.environ, DIETER_CALCIUM_HELDOUT_DIR=""):
            argv = build_argv(HELDOUT, python="py", p4_movie=str(self.root / "train.npy"), out="out")
        self.assertEqual(argv[argv.index("--heldout-dir")+1], str(self.root / "heldout"))
        self.assertEqual(argv[argv.index("--device")+1], "cuda")
        row = dict(dff_snr_gain=1.1, abs_peak_shift=1, spike_correlation=.3, false_activity_rate=.02)
        card = {name: row for name in HELDOUT_ROWS}
        self.assertEqual(clean_scorecard({**card, "filename": row}, HELDOUT), card)
        self.assertIsNone(champion(HELDOUT, "test", card, None))
        rows, complete = lab_evidence.collect(self.root, HELDOUT, card)
        self.assertTrue(complete)
        self.assertEqual([r["settings"]["recording"] for r in rows], [1]*3 + [2]*3 + [3]*3)
        self.assertEqual({r["settings"]["window"] for r in rows}, {8})
        self.assertFalse(clean_scorecard({**card, "R1-SUPPORT": dict(row, spike_correlation=2)}, HELDOUT))
        del card["R2-Mean4"]
        self.assertFalse(clean_scorecard(card, HELDOUT))

    def test_adaptation_numeric_evidence_and_no_promotion(self):
        row = dict(dff_snr_gain=1.1, abs_peak_shift=1, spike_correlation=.3, false_activity_rate=.02)
        card = {name: row for name in ADAPT_ROWS}
        self.assertEqual(len(card), 15)
        dirty = {name: dict(row, mse=3, path="private", trace=[1]) for name in card}
        self.assertEqual(clean_scorecard({**dirty, "private": row}, HELDOUT_ADAPT), card)
        self.assertFalse(clean_scorecard({**card, "R3-P4Finetune": {}}, HELDOUT_ADAPT))
        self.assertFalse(clean_scorecard({**card, "R1-SelfSupTarget": dict(row, false_activity_rate=2)},
                                         HELDOUT_ADAPT))
        incumbent = {"run": "previous"}
        self.assertIs(champion(HELDOUT_ADAPT, "test", card, incumbent), incumbent)
        self.assertFalse(any(HELDOUT_ADAPT in c["steps"] for c in CAMPAIGNS.values()))
        rows, complete = lab_evidence.collect(self.root, HELDOUT_ADAPT, card)
        self.assertTrue(complete)
        self.assertEqual([r["settings"]["recording"] for r in rows], [1]*5 + [2]*5 + [3]*5)
        self.assertEqual([lab_trials.METHODS[r["settings"]["method"]] for r in rows[:5]],
                         ["ZeroShotAnscombe", "SelfSupTarget", "P4Finetune", "Mean4", "Median4"])
        self.assertEqual({lab_trials.LOSSES[r["settings"]["loss"]] for r in rows}, {"anscombe_l1"})

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "Optional imaging dependencies")
    def test_normalization_ignores_test_peaks_and_restores_original_counts(self):
        import numpy as np

        train, test = run_bakeoff.split_blocks(100, 16)
        for level in (0, 40, 300):
            movie = np.full((100, 2, 2), level, dtype="uint16")
            movie[70:] = 5000
            scale = run_bakeoff.training_scale(movie, train)
            self.assertEqual(scale, level or 1)
            def echo(window):
                self.assertEqual(window.shape, (16, 2, 2))
                self.assertAlmostEqual(float(window[8, 0, 0]), 5000 / scale, places=4)
                return window[8]
            result = run_bakeoff.predict_counts(movie, test, 8, scale, echo)
            np.testing.assert_allclose(result[70], movie[71])

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "Optional imaging dependencies")
    def test_independent_adaptation_with_real_scoring_and_first_recording_clip(self):
        import numpy as np
        from scripts import lab_runner

        folder = self.root / "staged"
        folder.mkdir()
        train = self.root / "p4.npy"
        out = self.root / "out"
        rng = np.random.default_rng(7)
        for i, path in enumerate((train, folder / "1.npy", folder / "2.npy", folder / "3.npy"), 1):
            movie = rng.integers(10, 51, size=(140, 32, 32), dtype="uint16") * i
            movie[98:] += 1000
            np.save(path, movie)
        with patch.dict(os.environ, DIETER_CALCIUM_HELDOUT_DIR=str(folder)):
            argv = build_argv(HELDOUT_ADAPT, python="py", out=str(out), p4_movie=str(train))[3:]
        self.assertEqual(argv[argv.index("--max-vram-gb")+1], "20")
        argv[argv.index("cuda")] = "cpu"
        fits, predictions = [], []

        def fit(kind, frames, indices, k, args, dest, identity, *, scale=None, pretrained=None):
            self.assertEqual((kind, k, args.loss), ("SUPPORT", 8, "anscombe_l1"))
            self.assertEqual(indices, list(range(16, 66)))
            self.assertLess(frames[indices[-1] + k].max(), 1000)
            if scale is not None:
                self.assertEqual(len(frames), 82)
            fits.append((dest, args.epochs, args.lr, pretrained, scale))

            def predict(movie, test, *, movie_scale=scale):
                self.assertEqual(test, list(range(98, 124)))
                self.assertEqual(test[0] - k - (indices[-1] + k) - 1, 16)
                self.assertEqual(movie_scale, run_bakeoff.training_scale(movie, indices))
                predictions.append(dest)
                return run_bakeoff.predict_counts(movie, test, k, movie_scale, lambda x: x.mean(axis=0))
            return predict

        with patch.object(run_bakeoff.models, "TORCH_AVAILABLE", True), patch.object(
                run_bakeoff, "fit", fit), patch("builtins.print"), patch.object(
                run_bakeoff.clip, "render", wraps=run_bakeoff.clip.render) as render:
            card = run_bakeoff.main(argv)
        self.assertEqual(set(card), set(ADAPT_ROWS))
        self.assertEqual(lab_runner.read_scorecard(out, "", HELDOUT_ADAPT), card)
        self.assertEqual(len(fits), 7)
        self.assertEqual(len(predictions), 9)
        for i in (1, 2, 3):
            dest = out / f"recording-{i}"
            self.assertEqual(predictions[(i-1)*3:i*3], [out, dest / "SelfSupTarget", dest / "P4Finetune"])
            self.assertEqual(fits[2*i-1], (dest / "SelfSupTarget", 5, .001, None, (i+1)*50))
            self.assertEqual(fits[2*i], (dest / "P4Finetune", 3, .0001, out / "SUPPORT.pt", (i+1)*50))
        render.assert_called_once()
        self.assertIn("recording 1", render.call_args.args[3])
        render.reset_mock()  # Release the first movie's memory map on Windows.
        self.assertTrue((out / "comparison.png").is_file())

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "Optional imaging dependencies")
    def test_hybrid_pool_disjointness_fallback_and_target_isolation(self):
        import numpy as np
        from scripts import lab_runner

        folder, pool = self.root / "heldout", self.root / "pool"
        folder.mkdir()
        pool.mkdir()
        train, out = self.root / "p4.npy", self.root / "out"
        rng = np.random.default_rng(42)
        for level, path in enumerate((train, folder / "1.npy", folder / "2.npy", pool / "extra.npy"), 1):
            movie = rng.integers(10, 51, size=(140, 16, 16), dtype="uint16") * level
            movie[82:] += 1000
            np.save(path, movie)
        argv = build_argv(HELDOUT_HYBRID, python="py", out=str(out), p4_movie=str(train),
                          heldout_dir=folder)[3:]
        self.assertEqual(argv[argv.index("--max-vram-gb")+1], "20")
        argv[argv.index("cuda")] = "cpu"
        calls = []

        def fit(kind, frames, indices, k, args, dest, identity, *, scale=None, pretrained=None, pool=()):
            self.assertEqual((kind, k, args.max_vram_gb), ("SUPPORT", 8, 20))
            for source, centres in [(frames, indices), *pool]:
                self.assertEqual(centres, list(range(16, 66)))
                self.assertEqual(len(source), 82)
                self.assertLess(source.max(), 1000)
            calls.append((args.loss, scale, pretrained, args.epochs, args.lr, len(pool)))

            def predict(movie, test):
                self.assertEqual(test, list(range(98, 124)))
                self.assertEqual(test[0] - k - (indices[-1] + k) - 1, 16)
                return run_bakeoff.predict_counts(movie, test, k, scale, lambda x: x.mean(axis=0))
            return predict

        with patch.object(run_bakeoff.models, "TORCH_AVAILABLE", True), patch.object(
                run_bakeoff, "fit", fit), patch("builtins.print"), patch.dict(
                os.environ, DIETER_CALCIUM_POOL_DIR=str(pool)):
            for target in folder.glob("*.npy"):
                duplicate = pool / "renamed.npy"
                np.save(duplicate, np.asfortranarray(np.load(target), dtype="float32"))
                with self.assertRaisesRegex(ValueError, "distinct"):
                    run_bakeoff.main(argv)
                self.assertFalse(calls)
                duplicate.unlink()
            for size in (1, 0):
                calls.clear()
                card = run_bakeoff.main(argv)
                self.assertEqual(set(card), set(HYBRID_ROWS[:10]))
                self.assertEqual(card["R1-PooledHybrid"]["pool_recordings"], size)
                self.assertEqual(lab_runner.read_scorecard(out, "", HELDOUT_HYBRID), card)
                self.assertEqual(calls[0], ("hybrid_l1", None, None, 5, .001, size))
                self.assertEqual(calls[1:], [row for level in (100, 150) for row in (
                    ("jump_l1", level, None, 5, .001, 0), ("hybrid_l1", level, None, 5, .001, 0),
                    ("hybrid_l1", level, out / "SUPPORT.pt", 3, .0001, 0))])
                self.assertTrue((out / "comparison.png").is_file())
                self.assertNotIn(str(self.root), json.dumps(card))
                if size:
                    (pool / "extra.npy").unlink()

    def test_hybrid_evidence_is_numeric_standalone_and_clip_uses_best_arm(self):
        row = dict(dff_snr_gain=1.1, abs_peak_shift=1, spike_correlation=.3, false_activity_rate=.02)
        card = {name: dict(row) for name in HYBRID_ROWS}
        self.assertEqual(clean_scorecard({**card, "private": row}, HELDOUT_HYBRID), card)
        self.assertFalse(clean_scorecard({**card, "R3-Mean4": {}}, HELDOUT_HYBRID))
        self.assertFalse(clean_scorecard(card, HELDOUT_ADAPT))
        incumbent = {"run": "previous"}
        self.assertIs(champion(HELDOUT_HYBRID, "test", card, incumbent), incumbent)
        self.assertFalse(any(HELDOUT_HYBRID in c["steps"] for c in CAMPAIGNS.values()))
        rows, complete = lab_evidence.collect(self.root, HELDOUT_HYBRID, card)
        self.assertTrue(complete)
        self.assertEqual([lab_trials.LOSSES[r["settings"]["loss"]] for r in rows],
                         ["jump_l1", "hybrid_l1", "hybrid_l1", "default", "default"] * 3)
        scores = {key[3:]: dict(dff_snr_gain=i) for i, key in enumerate(HYBRID_ROWS[:5])}
        with patch.object(run_bakeoff.clip, "render") as render:
            run_bakeoff.clip.Comparison().consider({}, scores, 70, "recording 1")
            render.assert_called_once_with({}, "PooledHybrid", 70, "recording 1")

    @unittest.skipUnless(run_bakeoff.models.TORCH_AVAILABLE, "Optional CPU torch")
    def test_pool_uses_one_optimizer_and_separate_windows_and_scales(self):
        from types import SimpleNamespace
        import numpy as np
        import torch

        args = SimpleNamespace(device="cpu", seed=0, epochs=1, lr=.001, patch=8, batch_size=1,
                               resume=False, loss="hybrid_l1", temporal_weight=1.)
        first = np.full((17, 4, 4), 10, dtype="uint16")
        second = np.full((17, 6, 6), 300, dtype="uint16")
        first[8], second[8] = 20, 100
        windows = {}
        net = run_bakeoff.models.BlindSpot3DUNet(8, 4)
        def capture(module, inputs):
            x = inputs[0]
            windows[x.shape[-1]] = x
        net.register_forward_pre_hook(capture)
        with patch.object(run_bakeoff.models, "BlindSpot3DUNet", return_value=net), patch("builtins.print"):
            run_bakeoff.fit("SUPPORT", first, [8], 8, args, self.root, "test", pool=[(second, [8])])
        for width, expected in [(4, .5), (6, 3.)]:
            torch.testing.assert_close(windows[width], torch.full((1, 1, 16, width, width), expected))
        saved = torch.load(self.root / "SUPPORT.pt", map_location="cpu", weights_only=True)
        self.assertEqual(next(iter(saved["optimizer"]["state"].values()))["step"].item(), 2)

    @unittest.skipUnless(run_bakeoff.models.TORCH_AVAILABLE, "Optional CPU torch")
    def test_blended_loss_keeps_quiet_gradient_and_bounds_jump_weight(self):
        import torch
        target = torch.ones(10)
        prev = target.clone()
        prev[-1] = 0
        pred = torch.full_like(target, .8, requires_grad=True)
        loss = run_bakeoff.models.objective("hybrid_l1", pred, target, prev, 100., 1.)
        loss.backward()
        quiet, jump = -pred.grad[0].item(), -pred.grad[-1].item()
        self.assertGreater(quiet, 0)
        self.assertGreater(jump, quiet)
        self.assertLess(jump, 3 * quiet)

    def test_clip_selects_highest_gain_adapted_model_only(self):
        comparison = run_bakeoff.clip.Comparison()
        scores = {name: {"dff_snr_gain": i} for i, name in enumerate(
            ("SelfSupTarget", "ZeroShotAnscombe", "P4Finetune", "Mean4", "Median4"))}
        with patch.object(run_bakeoff.clip, "render") as render:
            comparison.consider({}, scores, 70, "first")
            render.assert_called_once_with({}, "P4Finetune", 70, "first")

    @unittest.skipUnless(importlib.util.find_spec("numpy") and importlib.util.find_spec("tifffile"),
                         "Optional imaging dependencies")
    def test_stack_and_transfer_without_refitting(self):
        import numpy as np
        import tifffile

        training = self.root / "train.npy"
        np.save(training, np.zeros((100, 32, 32)))
        folder = self.root / "heldout"
        for i in (1, 2):
            sub = folder / str(i)
            sub.mkdir(parents=True)
            for t in range(100, 0, -1):
                tifffile.imwrite(sub / f"test_FITC_roi_001_t{t}.TIF", np.full((32, 32), t*i, dtype="uint16"))
        argv = build_argv(HELDOUT, python="py", out=str(self.root / "result"), p4_movie=str(training),
                          heldout_dir=folder)[3:]
        argv[argv.index("cuda")] = "cpu"
        def evaluate(movie, test, nets, rois, truth, out, args):
            self.assertEqual(test, list(range(70, 84)))
            self.assertEqual(list(nets), ["SUPPORT"])
            return {m: dict(dff_snr_gain=int(movie[9, 0, 0]), abs_peak_shift=1, spike_correlation=.6,
                            false_activity_rate=.1) for m in ("SUPPORT", "Mean4", "Median4")}
        with patch.object(run_bakeoff.models, "TORCH_AVAILABLE", True), patch.object(
                run_bakeoff, "fit") as fit, patch.object(run_bakeoff, "evaluate", side_effect=evaluate) as score:
            card = run_bakeoff.main(argv)
        fit.assert_called_once()
        self.assertEqual(fit.call_args.args[0], "SUPPORT")
        self.assertEqual(fit.call_args.args[2:4], (list(range(16, 38)), 8))
        self.assertEqual(score.call_count, 2)
        # Release the mock's references to Windows memory maps before cleanup.
        score.reset_mock()
        fit.reset_mock()
        self.assertEqual(card["R1-Mean4"]["dff_snr_gain"], 10)
        self.assertEqual(card["R2-SUPPORT"]["dff_snr_gain"], 20)
        self.assertEqual(json.loads((self.root / "result/scorecard.json").read_text()), card)
        with self.assertRaises(ValueError):
            heldout.recordings(folder, np.load(folder / "1.npy"))
