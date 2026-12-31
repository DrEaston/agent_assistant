"""No camera data, GPU, or video codecs needed."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from scripts.calcium_bakeoff import clip, run_bakeoff, synthetic


class Clips(TestCase):
    def setUp(self):
        self.out = Path(self.enterContext(TemporaryDirectory()))

    def test_held_out_frames_from_evaluation_and_shared_brightness(self):
        # Raw spans 0..100 on every scored frame. The centre pixel encodes time.
        raw = [[[0, t, 100]] for t in range(80)]
        _, test = run_bakeoff.split_blocks(len(raw), 2)
        args = SimpleNamespace(alpha=.7, radius=3, calibration=False, comparison=clip.Comparison(),
                               clip_label="k2-default", clip_source=self.out)
        def predict(value):
            return lambda frames, times: {t: [[value] * 3] for t in times}
        nets = {"SUPPORT": predict(90), "ConvAttn": predict(25)}
        scores = {name: {"dff_snr_gain": gain} for name, gain in
                  (("SUPPORT", 1), ("ConvAttn", 2), ("Mean4", 10))}
        with patch.object(run_bakeoff.calibrate_eval, "sweep", return_value=({3: {
                name: {} for name in ("Raw", "Median4", *scores)}}, None)), patch.object(
                run_bakeoff, "build_exports", return_value=(list(scores), [], [], scores)), patch("builtins.print"):
            run_bakeoff.evaluate(raw, test, nets, [], None, self.out, args)
        args.comparison.save(self.out)
        with Image.open(self.out / clip.FILENAME) as movie:
            self.assertTrue(movie.is_animated)
            self.assertEqual(movie.n_frames, len(test))
            self.assertEqual(movie.info["loop"], 0)
            for i, t in enumerate(test):
                movie.seek(i)
                self.assertEqual(movie.info["duration"], 80)
                # Panel centres, including the Mean4 prediction of this linear ramp.
                values = [movie.getpixel((x, movie.height - 1)) for x in (100, 304, 508)]
                for value, expected in zip(values, (t, 25, t)):
                    self.assertAlmostEqual(value, expected * 2.55, delta=1)
                for left in (0, 204, 408):
                    self.assertGreater(movie.crop((left, 0, left + 200, 23)).getextrema()[1], 200)

    def test_sweep_keeps_best_and_limits_length_and_size(self):
        data = synthetic.make_movie(frames=20)
        movies = dict(Raw=data["raw"], SUPPORT=data["clean"], Mean4=data["raw"])
        comparison = clip.Comparison()
        with patch.object(clip, "FRAMES", 5), patch.object(clip, "EDGE", 16):
            for gain in (1, 3, 2):
                comparison.consider(movies, {"SUPPORT": {"dff_snr_gain": gain}}, 70, "k8-default")
        self.assertEqual(comparison.rank, (True, 3))
        (self.out / ".git").mkdir()
        with self.assertRaises(ValueError):
            comparison.save(self.out)
        (self.out / ".git").rmdir()
        comparison.save(self.out)
        with Image.open(self.out / clip.FILENAME) as movie:
            self.assertEqual(movie.n_frames, 5)
            self.assertEqual(movie.height, 46 + 16)
            movie.seek(4)
            movie.load()

    def test_no_clip_for_baselines(self):
        comparison = clip.Comparison()
        comparison.consider({}, {"Mean4": {"dff_snr_gain": 4}}, 0, "k2-default")
        comparison.save(self.out)
        self.assertFalse((self.out / clip.FILENAME).exists())

    def test_missing_gain_only_uses_error_until_a_gain_is_available(self):
        comparison = clip.Comparison()
        with patch.object(clip, "render") as render:
            comparison.consider({}, {"SUPPORT": {"mse": 3}, "ConvAttn": {"mse": 2}}, 70, "k2")
            render.assert_called_with({}, "ConvAttn", 70, "k2 / lowest MSE")
            comparison.consider({}, {"SUPPORT": {"dff_snr_gain": .5}}, 70, "k8")
            render.assert_called_with({}, "SUPPORT", 70, "k8")
