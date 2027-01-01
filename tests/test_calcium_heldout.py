"""Private recording preparation and the allowlisted transfer check."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.chat import lab_trials
from core.chat.lab_recipes import build_argv, HELDOUT, HELDOUT_ADAPT, CAMPAIGNS
from core.chat.lab_scoring import ADAPT_ROWS, HELDOUT_ROWS, champion, clean_scorecard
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
