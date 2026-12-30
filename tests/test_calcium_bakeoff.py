"""CPU checks for the calcium bake-off, including optional PyTorch regressions."""
import csv
import json
import importlib.util
import math
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/calcium_bakeoff"))
import metrics  # noqa: E402
import models  # noqa: E402
import run_bakeoff  # noqa: E402
import synthetic  # noqa: E402


class Synthetic(unittest.TestCase):
    def test_deterministic_with_silent_rois_and_waves(self):
        a = synthetic.make_movie(frames=80, seed=3)
        b = synthetic.make_movie(frames=80, seed=3)
        self.assertEqual(a["raw"], b["raw"])
        self.assertTrue(a["waves"])
        silent = [r for r in a["rois"] if r["group"] == "silent"]
        self.assertTrue(silent)
        for i, r in enumerate(a["rois"]):
            if r["group"] == "silent":
                self.assertEqual(sum(a["spikes"][i]), 0)
            else:
                for w in a["waves"]:
                    self.assertEqual(a["spikes"][i][w], 1.0)


class Metrics(unittest.TestCase):
    def test_quiet_gain_uses_quiet_noise_and_preserves_original_snr(self):
        raw = [10, 11, 9, 10, 12, 11, 10, 14, 15, 21]
        method = [10, 10.5, 9.5, 10, 11, 10.5, 10, 14, 15, 21]
        row = metrics.region_metrics(method, raw, raw)
        m, w = metrics.dff(method), metrics.dff(raw)
        self.assertAlmostEqual(row["snr_gain"], metrics.snr(m) / metrics.snr(w))
        expected = metrics.transient(m) / metrics.quiet_sigma(m) / (metrics.transient(w) / metrics.quiet_sigma(w))
        self.assertAlmostEqual(row["quiet_snr_gain"], expected)
        self.assertGreater(row["quiet_snr_gain"], 1)
        self.assertIsNone(metrics.region_metrics(method, raw, [10] * len(raw))["quiet_snr_gain"])

    def test_identical_trace_is_perfect(self):
        tr = [10 + (8 if t % 20 == 5 else 0) for t in range(100)]
        m = metrics.region_metrics(tr, tr, tr)
        self.assertAlmostEqual(m["correlation"], 1.0)
        self.assertAlmostEqual(m["amplitude_ratio"], 1.0)
        self.assertEqual(m["peak_shift"], 0)
        self.assertAlmostEqual(m["spike_correlation"], 1.0)

    def test_peak_shift_and_blur(self):
        ref = [10.0] * 50
        ref[20] = 30.0
        late = [10.0] * 50
        late[23] = 20.0
        m = metrics.region_metrics(late, ref, ref)
        self.assertEqual(m["peak_shift"], 3)
        self.assertLess(m["amplitude_ratio"], 1.0)

    def test_ar1_is_non_negative(self):
        self.assertTrue(all(v >= 0 for v in metrics.ar1_deconvolve([0, 1, 0.5, 0.2, 0, 0.9])))

    def test_false_activity_counts_only_big_excursions(self):
        quiet = [10.0 + (0.1 if t % 2 else 0) for t in range(100)]
        bumpy = list(quiet)
        bumpy[40] = 30.0
        self.assertEqual(metrics.false_activity_rate([quiet], [quiet]), 0.0)
        self.assertGreater(metrics.false_activity_rate([bumpy], [quiet]), 0.0)

    def test_mse_and_psnr(self):
        self.assertEqual(metrics.mse([[1, 2]], [[1, 4]]), 2.0)
        self.assertEqual(metrics.psnr(0, 255), float("inf"))
        self.assertTrue(math.isfinite(metrics.psnr(2.0, 255)))


class Windows(unittest.TestCase):
    def test_center_is_never_in_window(self):
        for t in range(2, 20):
            idx = models.window_indices(t, 2, 22)
            self.assertEqual(len(idx), 4)
            self.assertNotIn(t, idx)

    def test_edges_are_refused_and_leaks_caught(self):
        with self.assertRaises(ValueError):
            models.window_indices(0, 2, 10)
        with self.assertRaises(AssertionError):
            models.assert_no_center([4, 5, 6], 5)

    def test_baselines_exclude_center(self):
        frames = [[[float(t)]] for t in range(9)]
        frames[4] = [[1000.0]]
        self.assertEqual(models.temporal_mean(frames, 4, 2), [[4.0]])
        self.assertEqual(models.temporal_median(frames, 4, 2), [[4.0]])

    def test_import_guard(self):
        self.assertIsInstance(models.TORCH_AVAILABLE, bool)


@unittest.skipUnless(models.TORCH_AVAILABLE, "needs torch")
class TorchModels(unittest.TestCase):
    def test_residuals_start_at_neighbour_mean(self):
        import torch
        x = torch.rand(2, 1, 4, 8, 8)
        for net in (models.BlindSpot3DUNet(2, 4), models.ConvAttnDenoiser(2, 4, 2)):
            torch.testing.assert_close(net(x), x.mean(2))

    def test_charbonnier_jump_is_smooth_and_weights_are_detached(self):
        import torch
        pred = torch.tensor([0., 0., 1.], requires_grad=True)
        target = torch.tensor([1., 1., 1.])
        prev = torch.tensor([1., 0., 1.], requires_grad=True)
        loss = models.objective("charbonnier_jump", pred, target, prev, 1., 1.)
        self.assertAlmostEqual(loss.item(), (5 * math.sqrt(1 + 1e-6) + .001) / 3, places=6)
        loss.backward()
        self.assertIsNone(prev.grad)
        self.assertEqual(pred.grad[2].item(), 0.)
        self.assertAlmostEqual(pred.grad[1].item(), 4 * pred.grad[0].item())

    def test_patch_batches_keep_all_neighbours_and_shrink_for_tiny_frames(self):
        import numpy as np
        import torch
        frames = np.arange(1, 6, dtype="float32")[:, None, None] * np.ones((5, 8, 8), dtype="float32")
        args = SimpleNamespace(device="cpu", seed=0, epochs=1, lr=.001, batch_size=8,
                               resume=False, loss="charbonnier_jump", temporal_weight=1.)
        for args.patch, count in ((4, 8), (64, 1)):
            net = models.BlindSpot3DUNet(2, 4)
            windows = []
            net.register_forward_pre_hook(lambda module, inputs: windows.append(inputs[0]))
            with tempfile.TemporaryDirectory() as folder, patch.object(
                    run_bakeoff.models, "BlindSpot3DUNet", return_value=net):
                run_bakeoff.fit("SUPPORT", frames, [2], 2, args, Path(folder), "synthetic")
            expected = torch.tensor([1., 2., 4., 5.]).view(1, 1, 4, 1, 1) / 3
            self.assertEqual(len(windows), 1)
            self.assertEqual(len(windows[0]), count)
            torch.testing.assert_close(windows[0], expected.expand_as(windows[0]))

    def test_support_trains_on_intact_neighbours_and_preserves_wave_amplitude(self):
        import numpy as np
        import torch
        torch.set_num_threads(1)
        data = synthetic.make_movie(frames=80, size=16, cells=2, silent=1, wave_every=20, seed=3)
        frames = np.asarray(data["raw"], dtype="float32")
        train, test = run_bakeoff.split_blocks(len(frames), 2)
        args = SimpleNamespace(device="cpu", seed=0, epochs=2, lr=.001, patch=8, batch_size=8,
                               resume=False, loss="charbonnier_jump", temporal_weight=1.)
        with tempfile.TemporaryDirectory() as folder, patch.object(
                run_bakeoff.models, "spatial_blind_mask", side_effect=AssertionError("masked neighbours")):
            predict = run_bakeoff.fit("SUPPORT", frames, train, 2, args, Path(folder), "synthetic")
            saved = torch.load(Path(folder) / "SUPPORT.pt", map_location="cpu", weights_only=True)
            self.assertAlmostEqual(saved["optimizer"]["param_groups"][0]["lr"], 1e-5)
            preds = predict(frames, test)
            altered = frames.copy()
            altered[test[0]] = 1e6
            np.testing.assert_array_equal(preds[test[0]], predict(altered, test[:1])[test[0]])
        card = run_bakeoff.build_exports(frames, {"SUPPORT": preds}, test, data["rois"], data["clean"])[3]
        self.assertTrue(.5 < card["SUPPORT"]["amplitude_ratio"] < 1.5, card)
        self.assertGreater(card["SUPPORT"]["trace_correlation"], .5)

    def test_blend_balances_masked_gradients(self):
        import torch
        x = torch.tensor([.4, .9, -.1, 100.], requires_grad=True)
        target = torch.tensor([.2, .95, .3, 0.])
        mask = torch.tensor([1., 1., 1., 0.])

        def gradient(name):
            loss = models.objective(name, x, target, None, 1000., 1., mask)
            return torch.autograd.grad(loss, x)[0]

        a, m = gradient("anscombe_l1"), gradient("mse")
        expected = .5 * (a / a.norm() + m / m.norm()) / math.sqrt(3)
        torch.testing.assert_close(gradient("anscombe_mse"), expected)
        mask.zero_()
        torch.testing.assert_close(gradient("anscombe_mse"), torch.zeros_like(x))

    def test_shapes_and_window_guard(self):
        import torch
        x = torch.rand(1, 1, 4, 16, 16)
        for net in (models.BlindSpot3DUNet(2, 4), models.ConvAttnDenoiser(2, 4, 2),
                    models.DenoiseUNet(2, 4)):
            self.assertEqual(tuple(net(x).shape), (1, 1, 16, 16))
            with self.assertRaises(AssertionError):
                net(torch.rand(1, 1, 5, 16, 16))


    @unittest.skipUnless(importlib.util.find_spec("tifffile"), "needs tifffile")
    def test_all_losses_and_resumed_transfer(self):
        import numpy as np
        import torch
        import tifffile
        torch.set_num_threads(1)
        for loss in run_bakeoff.LOSSES:
            x = torch.rand(4, requires_grad=True)
            value = models.objective(loss, x, torch.rand(4), torch.rand(4), 30., 1.)
            value.backward()
            self.assertTrue(torch.isfinite(x.grad).all())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            data = np.random.default_rng(0).integers(0, 50, (32, 33, 33), dtype=np.uint16)
            np.save(path / "a.npy", data)
            tifffile.imwrite(path / "b.tif", data[::-1])
            folder = path / "out"
            args = ["--movies-dir", tmp, "--epochs", "1", "--out", str(folder), "--loss", "l1",
                    "--methods", "DenoiseUNet", "--patch", "8"]
            run_bakeoff.main(args)
            checkpoint = folder / "DenoiseUNet.pt"
            saved = checkpoint.stat().st_mtime_ns
            run_bakeoff.main(args + ["--resume"])
            self.assertEqual(saved, checkpoint.stat().st_mtime_ns)
            self.assertTrue((folder / "recording-1" / "region_details.csv").is_file())
            with self.assertRaises(ValueError):
                run_bakeoff.main(args + ["--resume", "--context-k", "4"])


class Calibration(unittest.TestCase):
    def test_annulus_and_sustained_peaks(self):
        frames = [[[float(t + 2)] * 15 for _ in range(15)] for t in range(10)]
        trace, *nulls = metrics.annulus_traces(frames, 7, 7, 2, 1.)
        self.assertEqual(trace, [0.] * 10)
        self.assertTrue(any(n != trace for n in nulls))
        self.assertGreater(metrics.sustained_score([3.] * 12 + [50.] * 3),
                           metrics.sustained_score([3.] * 12 + [50., 3., 3.]))

    def test_control_is_independent_and_saturation_is_not_forced(self):
        data = synthetic.make_movie()
        raw = data["raw"]
        stats, flags, _ = run_bakeoff.calibrate_eval.calibrate(raw, data["rois"], 3, labelled=True)
        self.assertGreater(stats["active_cells"], 0)
        self.assertLess(stats["false_activity_rate"], .05)
        r = next(r for r in data["rois"] if r["group"] == "silent")
        for frame in raw[4:10]:
            frame[r["y"]][r["x"]] += 10000
        bad, _, _ = run_bakeoff.calibrate_eval.calibrate(raw, data["rois"], 3, labelled=True)
        self.assertGreater(bad["false_activity_rate"], .05)

    def test_matched_contexts_and_losses(self):
        self.assertEqual([k for k, _ in run_bakeoff.configurations("context_sweep", 2, None)],
                         [2, 4, 8, 16])
        self.assertEqual([loss for _, loss in run_bakeoff.configurations("loss_sweep", 2, None)],
                         ["mse", "l1", "jump_l1", "anscombe_l1"])
        train, test = run_bakeoff.split_blocks(240, 16)
        self.assertLess(max(train) + 16, min(test) - 16)


class EndToEnd(unittest.TestCase):
    def test_v2_bakeoff_preset(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(run_bakeoff.models, "TORCH_AVAILABLE", True), \
                patch.object(run_bakeoff, "load_movie", return_value=range(100)), \
                patch.object(run_bakeoff, "tile_rois"), patch.object(run_bakeoff, "fit") as fit, \
                patch.object(run_bakeoff, "evaluate"):
            run_bakeoff.main(["--movie", __file__, "--out", tmp, "--preset", "v2_bakeoff"])
            self.assertEqual([c.args[0] for c in fit.call_args_list], ["SUPPORT", "ConvAttn", "DenoiseUNet"])
            for call in fit.call_args_list:
                k, args = call.args[3:5]
                self.assertEqual((k, args.loss, args.epochs, args.batch_size), (2, "charbonnier_jump", 10, 8))

    def test_support_deep_sweep(self):
        runs = []

        def fit(name, frames, train, k, args, folder, identity):
            runs.append((name, k, args.loss, args.epochs))

        with tempfile.TemporaryDirectory() as tmp, patch.object(run_bakeoff.models, "TORCH_AVAILABLE", True), \
                patch.object(run_bakeoff, "load_movie", return_value=range(100)), \
                patch.object(run_bakeoff, "tile_rois"), patch.object(run_bakeoff, "fit", fit), \
                patch.object(run_bakeoff, "evaluate", return_value={"SUPPORT": {"mse": .1}}):
            args = ["--movie", __file__, "--out", tmp, "--preset", "support_deep_sweep"]
            card = run_bakeoff.main(args)
            self.assertEqual(runs, [("SUPPORT", k, loss, 10) for k in (2, 3)
                                    for loss in ("anscombe_l1", "mse", "anscombe_mse")])
            self.assertEqual(len(card), 6)
            one = run_bakeoff.main(args + ["--iteration", "6", "--epochs", "1"])
            self.assertEqual(list(one), ["k3-anscombe_mse-SUPPORT"])
            self.assertEqual(runs[-1][-1], 1)

    def test_exports_match_the_review_page_schema(self):
        data = synthetic.make_movie(frames=100, seed=1)
        train, test = run_bakeoff.split_blocks(100, 2)
        self.assertLess(max(train), min(test))
        preds = run_bakeoff.run_baselines(data["raw"], test, 2)
        names, frame_rows, region_rows, card = run_bakeoff.build_exports(
            data["raw"], preds, test, data["rois"], data["clean"])
        with tempfile.TemporaryDirectory() as out:
            run_bakeoff.write_exports(out, names, frame_rows, region_rows, card)
            saved = json.loads((Path(out) / "scorecard.json").read_text())
            for key in ("dff_snr_gain", "quiet_snr_gain"):
                self.assertAlmostEqual(saved["Mean4"][key], card["Mean4"][key], places=6)
            with open(Path(out) / "frame_errors.csv", newline="") as f:
                rows = list(csv.reader(f))
            self.assertEqual(rows[0], ["frame", "Mean4_mse", "Median4_mse"])
            self.assertEqual(len(rows) - 1, len(test))
            with open(Path(out) / "region_details.csv", newline="") as f:
                reg = list(csv.DictReader(f))
        self.assertEqual(list(reg[0]), "group,method,region,y,x,correlation,amplitude_ratio,"
                         "peak_shift,peak_frame,active,changed".split(","))
        pairs = {}
        for r in reg:
            pairs.setdefault((r["group"], r["region"]), []).append(r["method"])
        for methods in pairs.values():
            self.assertEqual(sorted(methods), ["Mean4", "Median4", "Raw"])
        self.assertTrue(all(int(r["peak_frame"]) in test for r in reg))
        self.assertIsNotNone(card["Mean4"]["false_activity_rate"])

    def test_calibration_companion_forwards_only_top_level_file(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from core.chat import lab_scoring as scoring

        with tempfile.TemporaryDirectory() as out, redirect_stdout(StringIO()) as output:
            card = run_bakeoff.calibrate_eval.main(["--synthetic", "--out", out])
            saved = json.loads((Path(out) / "scorecard.json").read_text())
            self.assertEqual(saved, card)
            # Older companions clean once before the recipe-specific check.
            forwarded = scoring.clean_scorecard(saved)
            self.assertEqual(saved, scoring.clean_scorecard(forwarded, scoring.CALIBRATION))
            self.assertEqual(set(scoring.BASELINES), set(scoring.clean_scorecard(forwarded, "calcium_p4_cuda")))
            table = [line.split() for line in output.getvalue().splitlines()]
            self.assertEqual(["method", *sorted(scoring.CALIBRATION_FIELDS)], [table[0][0], *sorted(table[0][1:])])
            printed = {row[0]: dict(zip(table[0][1:], map(float, row[1:]))) for row in table[1:]}
            for radius in range(2, 7):
                data = json.loads((Path(out) / f"radius-{radius}" / "scorecard.json").read_text())
                for method in scoring.BASELINES:
                    key = f"r{radius}-{method}"
                    self.assertEqual(data[method], forwarded[key])
                    self.assertEqual({k: data[method][k] for k in scoring.CALIBRATION_FIELDS}, printed[key])
                    self.assertEqual(3, saved[method]["radius"])

    def test_cli_baselines_only(self):
        from scripts.lab_runner import read_scorecard

        with tempfile.TemporaryDirectory() as out:
            card = run_bakeoff.main(["--synthetic", "--methods", "", "--out", out])
            self.assertIn("Median4", card)
            self.assertNotIn("r2-Raw", card)
            self.assertNotEqual(card["Raw"]["active_cells"], card["Mean4"]["active_cells"])
            sweep = read_scorecard(out, "", "calcium_eval_calibrate")
            self.assertEqual(15, len(sweep))
            for radius in range(2, 7):
                data = json.loads((Path(out) / f"radius-{radius}" / "scorecard.json").read_text())
                self.assertEqual(data["Mean4"]["radius"], radius)
                self.assertTrue(all(math.isfinite(x) for row in data.values() for x in row.values()))
                for method in ("Raw", "Mean4", "Median4"):
                    self.assertEqual(data[method], sweep[f"r{radius}-{method}"])
            self.assertEqual(card["Raw"], sweep["r3-Raw"])
            self.assertEqual(card, read_scorecard(out, ""))
            (Path(out) / "radius-6" / "scorecard.json").write_text("{}")
            self.assertEqual({}, read_scorecard(out, "", "calcium_eval_calibrate"))


if __name__ == "__main__":
    unittest.main()
