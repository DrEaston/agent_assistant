"""Private recording preparation and the allowlisted transfer check."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.chat.lab_recipes import build_argv, HELDOUT
from core.chat.lab_scoring import HELDOUT_ROWS, champion, clean_scorecard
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
