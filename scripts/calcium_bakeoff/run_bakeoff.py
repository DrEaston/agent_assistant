#!/usr/bin/env python
"""Train and compare calcium denoisers on matched time blocks, then export CSVs for calcium_review.

    python scripts/calcium_bakeoff/run_bakeoff.py --synthetic --device cpu --epochs 1
    python scripts/calcium_bakeoff/run_bakeoff.py --movie D:/recordings/run.npy --device cuda --epochs 20

Without torch only the two baselines run. Nothing here uploads or commits anything.
"""
import argparse
import csv
from functools import partial
from pathlib import Path
import math
import os
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.calcium_bakeoff import metrics, models, synthetic, calibrate_eval, clip
from scripts.research_artifacts import clean_card, fingerprint, outside_git, write_json

FRAME_SCHEMA_NOTE = "frame,<Method>_mse,..."
REGION_HEADER = ["group", "method", "region", "y", "x", "correlation", "amplitude_ratio",
                 "peak_shift", "peak_frame", "active", "changed"]
BASELINES = {"Mean4": models.temporal_mean, "Median4": models.temporal_median}


def split_blocks(total, k, test_fraction=0.3):
    """Matched time blocks: every method trains on the first block and is scored on the last,
    with k frames of gap so no test frame is seen in training."""
    cut = int(total * (1 - test_fraction))
    train = models.interior_frames(cut - k, k)
    test = models.interior_frames(total, k)
    test = [t for t in test if t >= cut]
    if not train or not test:
        raise ValueError("movie too short for a train/test split")
    return train, test


def run_baselines(frames, test, k):
    return {name: {t: fn(frames, t, k) for t in test} for name, fn in BASELINES.items()}


def roi_series(frames_by_t, test, box):
    ordered = [frames_by_t[t] for t in test]
    return metrics.roi_trace(ordered, box) if not hasattr(ordered[0], "shape") else \
        metrics.roi_trace(_stack(ordered), box)


def _stack(frames):
    import numpy as np
    return np.stack(frames)


def tile_rois(raw, test, tile=16, n_active=150, n_silent=30):
    """For a real movie with no labels: the liveliest tiles are 'cells', the flattest are 'silent'."""
    arr = raw[test[0]:test[-1]+1]
    h, w = arr.shape[1:]
    tile = min(tile, h // 2, w // 2)
    if tile < 6:
        raise ValueError("Recording is too small for background controls")
    scored = []
    for y in range(0, h - tile + 1, tile):
        for x in range(0, w - tile + 1, tile):
            tr = arr[:, y:y + tile, x:x + tile].mean(axis=(1, 2))
            scored.append((float(tr.std() / max(tr.mean(), 1e-9)), y, x))
    scored.sort(reverse=True)
    n_silent = min(n_silent, len(scored) // 2)
    if not n_silent:
        raise ValueError("Need space for separate candidate and background regions")
    pick = [("cells", s) for s in scored[:-n_silent][:n_active]] + [("silent", s) for s in scored[-n_silent:]]
    return [{"id": i, "group": g, "y": y + tile // 2, "x": x + tile // 2,
             "box": (y, y + tile, x, x + tile), "active": g == "cells"}
            for i, (g, (_, y, x)) in enumerate(pick)]


def build_exports(raw, preds, test, rois, truth=None, calibration=None):
    """Return (frame_rows, region_rows, scorecard) for the methods in `preds` ({name: {t: frame}})."""
    names = list(preds)
    frame_rows = [[t] + [round(metrics.mse(preds[n][t], raw[t]), 6) for n in names] for t in test]
    raw_by_t = {t: raw[t] for t in test}
    ref_by_t = {t: truth[t] for t in test} if truth is not None else raw_by_t
    region_rows, per = [], {n: {"rows": [], "silent_m": [], "silent_w": []} for n in names}
    for roi in rois:
        box = roi["box"]
        uid = roi["id"]
        wt = calibration["Raw"][1][uid] if calibration else roi_series(raw_by_t, test, box)
        rt = (calibration.get("Truth", calibration["Raw"])[1][uid] if calibration
              else roi_series(ref_by_t, test, box))
        base = metrics.region_metrics(wt, rt, wt)
        if calibration:
            base["active"] = calibration["Raw"][0][uid]
        raw_active = base["active"]
        rows = [("Raw", base, 0)]
        for n in names:
            mt = calibration[n][1][uid] if calibration else roi_series(preds[n], test, box)
            rm = metrics.region_metrics(mt, rt, wt)
            if calibration:
                rm["active"] = calibration[n][0][uid]
            rows.append((n, rm, int(rm["active"] != raw_active)))
            if roi["group"] == "silent":
                per[n]["silent_m"].append(mt)
                per[n]["silent_w"].append(wt)
            else:
                per[n]["rows"].append(rm)
        for name, rm, changed in rows:
            region_rows.append([roi["group"], name, roi["id"], roi["y"], roi["x"],
                                _num(rm["correlation"]), _num(rm["amplitude_ratio"]), rm["peak_shift"],
                                test[rm["peak_frame"]], rm["active"], changed])
    card = {}
    peak = max(max(max(r) for r in raw[t]) for t in test) if not hasattr(raw[test[0]], "shape") \
        else float(max(raw[t].max() for t in test))
    for i, n in enumerate(names):
        errs = [row[i + 1] for row in frame_rows]
        mean_err = sum(errs) / len(errs)
        rows = per[n]["rows"]
        card[n] = {
            "mse": mean_err,
            "psnr": metrics.psnr(mean_err, peak),
            "dff_snr_gain": metrics.mean_of([r["snr_gain"] for r in rows]),
            "quiet_snr_gain": metrics.mean_of([r["quiet_snr_gain"] for r in rows]),
            "amplitude_ratio": metrics.mean_of([r["amplitude_ratio"] for r in rows]),
            "abs_peak_shift": metrics.mean_of([abs(r["peak_shift"]) for r in rows]),
            "trace_correlation": metrics.mean_of([r["correlation"] for r in rows]),
            "spike_correlation": metrics.mean_of([r["spike_correlation"] for r in rows]),
            "false_activity_rate": metrics.false_activity_rate(per[n]["silent_m"], per[n]["silent_w"])
            if per[n]["silent_m"] else None,
        }
    return names, frame_rows, region_rows, card


def _num(v):
    return "" if v is None or not math.isfinite(v) else round(v, 6)


def write_exports(out, names, frame_rows, region_rows, card, calibration_cards=None):
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "frame_errors.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["frame"] + [f"{n}_mse" for n in names])
        w.writerows(frame_rows)
    with open(os.path.join(out, "region_details.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(REGION_HEADER)
        w.writerows(region_rows)
    result = clean_card(card)
    if calibration_cards:
        # Each radius was cleaned separately in sweep. Keep the shared 12-row limit
        # for ordinary cards and append only the fixed baseline grid for Lab.
        for radius in calibrate_eval.RADII:
            for method in ("Raw", *BASELINES):
                result[f"r{radius}-{method}"] = calibration_cards[radius][method]
    write_json(Path(out) / "scorecard.json", result)
    return result


def format_scorecard(card, calibration=False):
    if calibration:
        fields = ("active_cells", "cells", "silent_regions", "false_activity_rate", "threshold", "shifted_rate")
        lines = ["method " + " ".join(fields)]
        for name, row in card.items():
            lines.append(name + " " + " ".join(str(row[key]) for key in fields))
        return "\n".join(lines)
    cols = ["mse", "psnr", "dff_snr_gain", "amplitude_ratio", "abs_peak_shift",
            "trace_correlation", "spike_correlation", "false_activity_rate", "quiet_snr_gain"]
    lines = ["method".ljust(10) + "".join(c[:14].rjust(16) for c in cols)]
    for n, row in card.items():
        lines.append(n.ljust(10) + "".join(("-" if row.get(c) is None else f"{row[c]:.3f}").rjust(16) for c in cols))
    lines.append("Lower MSE does not establish a biological improvement; read the other columns.")
    return "\n".join(lines)


def load_movie(path):
    import numpy as np
    if str(path).lower().endswith(".npy"):
        return np.load(path, mmap_mode="r")
    import tifffile  # optional, only for .tif
    return tifffile.imread(path)


def training_scale(frames, train):
    """Robust multiplicative normalization preserves zero and the Anscombe count scale."""
    import numpy as np
    sample = np.stack([frames[t] for t in train[::max(1, len(train) // 50)]])
    return float(np.percentile(sample, 99.5)) or 1.0


def normalized_batch(samples, scale):
    import numpy as np
    arr = np.stack(samples).astype("float32", copy=False)
    arr /= scale
    return arr


def predict_counts(movie, test, k, scale, forward):
    """Use one training-derived scale for both sides of inference, without clipping peaks."""
    result = {}
    for t in test:
        idx = models.window_indices(t, k, len(movie))
        window = normalized_batch([movie[i] for i in idx], scale)
        result[t] = forward(window) * scale
    return result


def fit(kind, frames, train, k, args, out, identity, *, scale=None, pretrained=None, pool=()):
    import numpy as np
    import torch
    device = torch.device(args.device)
    if device.type == "cuda":
        total = torch.cuda.get_device_properties(device).total_memory / 1024 ** 3
        torch.cuda.set_per_process_memory_fraction(min(1.0, args.max_vram_gb / total))
    torch.manual_seed(args.seed)
    if scale is None:
        scale = training_scale(frames, train)
    net = {"SUPPORT": models.BlindSpot3DUNet, "ConvAttn": models.ConvAttnDenoiser,
           "DenoiseUNet": models.DenoiseUNet}[kind](k).to(device)
    opt = torch.optim.AdamW(net.parameters(), lr=args.lr)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=max(1, args.epochs), eta_min=1e-5)
    # Shuffle (recording, centre) pairs together, never concatenate movies.
    # Window, spatial crop and count normalization all belong to one recording.
    sources = [(frames, scale)]
    centres = [(0, t) for t in train]
    for movie, indices in pool:
        centres.extend((len(sources), t) for t in indices)
        sources.append((movie, training_scale(movie, indices)))
    if any(min(movie[0].shape) < 2 for movie, _ in sources):
        raise ValueError("Training needs at least a 2x2 patch")
    checkpoint = out / (kind + ".pt")
    start = 0
    if args.resume and checkpoint.exists():
        saved = torch.load(checkpoint, map_location="cpu", weights_only=True)
        if saved["identity"] != identity or saved["epoch"] > args.epochs:
            raise ValueError("Checkpoint belongs to a different experiment")
        net.load_state_dict(saved["model"])
        opt.load_state_dict(saved["optimizer"])
        scheduler.load_state_dict(saved["scheduler"])
        start = saved["epoch"]
        del saved
    elif pretrained is not None:
        # Fresh optimizer and schedule for each target. Never update the P4 checkpoint.
        net.load_state_dict(torch.load(pretrained, map_location="cpu", weights_only=True)["model"])

    def batch(samples, level):
        return torch.from_numpy(normalized_batch(samples, level))[:, None].to(device)

    for epoch in range(start, args.epochs):
        torch.manual_seed(args.seed + epoch)
        rng = np.random.default_rng(args.seed + epoch)
        order = rng.permutation(len(centres))
        total_loss = 0.0
        for index in order:
            source, t = centres[index]
            movie, level = sources[source]
            h, w = movie[0].shape
            ps = min(args.patch, h, w)
            ps -= ps % 2
            positions = (h - ps + 1) * (w - ps + 1)
            batch_size = min(args.batch_size, positions)
            # The missing centre frame is the blind spot. Keep every neighbouring pixel.
            idx = models.window_indices(int(t), k, len(movie))
            offsets = rng.choice(positions, size=batch_size, replace=False)
            ys, xs = divmod(offsets, w - ps + 1)
            boxes = [np.s_[y:y + ps, x:x + ps] for y, x in zip(ys, xs)]
            inp = batch([movie[i][box] for box in boxes for i in idx], level).reshape(batch_size, 1, 2 * k, ps, ps)
            target = batch([movie[t][box] for box in boxes], level)
            prev = inp[:, :, k - 1]
            pred = net(inp)
            objective = args.loss or ("l1" if kind == "SUPPORT" else "jump_l1")
            loss = models.objective(objective, pred, target, prev, level, args.temporal_weight)
            if not torch.isfinite(loss):
                raise ValueError("Non-finite training loss")
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 1.0)
            opt.step()
            total_loss += loss.item()
        scheduler.step()
        print(f"{kind} epoch {epoch + 1}/{args.epochs} loss {total_loss / len(order):.5f}", flush=True)
        tmp = checkpoint.with_suffix(".tmp")
        torch.save(dict(identity=identity, epoch=epoch+1, model=net.state_dict(),
                        optimizer=opt.state_dict(), scheduler=scheduler.state_dict()), tmp)
        tmp.replace(checkpoint)
    net.eval()

    @torch.no_grad()
    def forward(window):
        h, w = window.shape[1:]
        x = torch.from_numpy(window)[None, None].to(device)
        padded = torch.nn.functional.pad(x, (0, w % 2, 0, h % 2))
        return net(padded)[0, 0, :h, :w].cpu().numpy()

    def predict(movie, test, *, movie_scale=scale):
        return predict_counts(movie, test, k, movie_scale, forward)
    return predict


def adapted_models(p4, target, train, path, args, folder, p4_identity):
    """Use only the training block for scale and fits, including the k=8 input windows."""
    scale = training_scale(target, train)
    stat = path.stat()
    tune = argparse.Namespace(**{**vars(args), "epochs": 3, "lr": args.lr / 10})
    checkpoint = folder.parent / "SUPPORT.pt"
    if args.preset == "heldout_hybrid_loss":
        nets = {}
        jump = argparse.Namespace(**{**vars(args), "loss": "jump_l1"})
        arms = (("JumpL1Target", jump, None), ("HybridLossTarget", args, None),
                ("PooledHybrid", tune, checkpoint))
    else:
        nets = {"ZeroShotAnscombe": partial(p4, movie_scale=scale)}
        arms = (("SelfSupTarget", args, None), ("P4Finetune", tune, checkpoint))
    for name, settings, initial in arms:
        dest = folder / name
        dest.mkdir(parents=True, exist_ok=True)
        identity = fingerprint([p4_identity, path, stat.st_size, stat.st_mtime_ns, name,
                                settings.epochs, settings.lr])
        nets[name] = fit("SUPPORT", target, train, 8, settings, dest, identity,
                         scale=scale, pretrained=initial)
    return nets


LOSS_SWEEP = ("mse", "l1", "jump_l1", "anscombe_l1")
LOSSES = (*LOSS_SWEEP, "anscombe_mse", "charbonnier_jump", "hybrid_l1")
METHODS = ("SUPPORT", "ConvAttn", "DenoiseUNet")


def configurations(preset, k, loss):
    if preset == "v2_bakeoff":
        return [(2, "charbonnier_jump")]
    if preset == "context_sweep":
        return [(n, loss) for n in (2, 4, 8, 16)]
    if preset == "loss_sweep":
        return [(k, name) for name in LOSS_SWEEP]
    if preset == "support_deep_sweep":
        return [(n, name) for n in (2, 3) for name in ("anscombe_l1", "mse", "anscombe_mse")]
    return [(k, loss)]


def evaluate(frames, test, nets, rois, truth, out, args):
    # Keep just one copy per method. The CSV views share these arrays.
    movies = {"Raw": frames[test[0]:test[-1]+1]}
    preds = {}
    for name in (*BASELINES, *nets):
        if name in BASELINES:
            rows = [BASELINES[name](frames, t, 2) for t in test]
        else:
            rows = list(nets[name](frames, test).values())
        movies[name] = _stack(rows) if hasattr(rows[0], "shape") else rows
        preds[name] = dict(zip(test, movies[name]))
        del rows
    if truth is not None:
        movies["Truth"] = truth[test[0]:test[-1]+1]
    cards, selected = calibrate_eval.sweep(movies, rois, out, args.alpha,
                                          truth is not None, args.radius)
    names, errors, regions, card = build_exports(frames, preds, test, rois, truth, selected)
    for name in ["Raw", *names]:
        card.setdefault(name, {}).update(cards[args.radius][name])
    result = write_exports(out, names, errors, regions, card, cards if args.calibration else None)
    if truth is None and nets and out == args.clip_source:
        args.comparison.consider(movies, result, test[0], args.clip_label)
    print(format_scorecard(result if args.calibration else card, args.calibration))
    return result


def main(argv=None, *, calibration=False):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = p.add_mutually_exclusive_group()
    src.add_argument("--movie", help="a .npy (frames, y, x) or .tif recording")
    src.add_argument("--synthetic", action="store_true", help="use the built-in movie with known ground truth")
    p.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    p.add_argument("--epochs", type=int, help="default 5, or 10 for support_deep_sweep and v2_bakeoff")
    p.add_argument("--max-vram-gb", type=float, default=20.0, help="safety cap for GPU memory")
    p.add_argument("--window", "--context-k", type=int, default=2, help="k: neighbour frames on each side")
    p.add_argument("--patch", type=int, default=64)
    p.add_argument("--batch-size", type=int, default=8, help="distinct patches per training frame")
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--temporal-weight", type=float, default=1.0)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--out", default=Path.home() / "bakeoff_out")
    p.add_argument("--methods", help="comma list or empty for baselines only")
    p.add_argument("--preset", choices=("single", "context_sweep", "loss_sweep", "support_deep_sweep",
                                        "v2_bakeoff", "heldout_adapt", "heldout_hybrid_loss"), default="single")
    p.add_argument("--iteration", type=int)
    p.add_argument("--loss", choices=LOSSES)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--movies-dir", type=Path)
    p.add_argument("--heldout-dir", type=Path, help="Score only unseen movies with the fixed k8 context fit")
    p.add_argument("--alpha", type=float, default=.7)
    p.add_argument("--radius", type=int, choices=calibrate_eval.RADII, default=3)
    args = p.parse_args(argv)
    args.calibration = calibration
    deep = args.preset == "support_deep_sweep"
    if args.epochs is None:
        args.epochs = 10 if deep or args.preset == "v2_bakeoff" else 5
    configs = configurations(args.preset, args.window, args.loss)
    if args.iteration is not None and (len(configs) == 1 or not 1 <= args.iteration <= len(configs)):
        p.error("--iteration must select an existing sweep configuration")
    if args.device == "cuda" and not (models.TORCH_AVAILABLE and models.torch.cuda.is_available()):
        p.error("--device cuda needs a CUDA build of PyTorch")
    if (min(args.window, args.epochs, args.batch_size) < 1 or args.patch < 2 or not 0 < args.max_vram_gb <= 20
            or not 0 <= args.alpha <= 1):
        p.error("Check window, epochs, batch size, patch, VRAM (up to 20 GiB) and alpha (0 to 1)")
    wanted = METHODS if args.preset in ("loss_sweep", "v2_bakeoff") else METHODS[:2]
    if deep:
        wanted = ("SUPPORT",)
        if args.methods not in (None, "SUPPORT"):
            p.error("support_deep_sweep requires SUPPORT")
    if args.methods is not None:
        wanted = [name for name in args.methods.split(",") if name]
    if set(wanted) - set(METHODS):
        p.error("Unknown method")
    hybrid = args.preset == "heldout_hybrid_loss"
    adapt = args.preset == "heldout_adapt" or hybrid
    if args.heldout_dir or adapt:
        transfer = args.preset == "context_sweep" and args.iteration == 3 and configs[2] == (8, None)
        if (not args.movie or not args.heldout_dir or args.movies_dir or calibration
                or wanted != ["SUPPORT"] or not models.TORCH_AVAILABLE
                or not (transfer or (adapt and configs == [(8, "hybrid_l1" if hybrid else "anscombe_l1")]))):
            p.error("Held-out scoring requires the fixed k8 SUPPORT transfer or adaptation recipe")
    if wanted and not models.TORCH_AVAILABLE:
        print("torch not found: running the baselines only", file=sys.stderr)
        wanted = []
    extra = []
    truth = None
    if args.synthetic:
        data = synthetic.make_movie(seed=args.seed)
        frames, truth, rois = data["raw"], data["clean"], data["rois"]
        if wanted or args.movies_dir:
            import numpy as np
            frames = np.asarray(frames, dtype="float32")
        source = "synthetic"
    else:
        args.movie = args.movie or os.getenv("DIETER_CALCIUM_P4_MOVIE")
        if not calibration and not args.heldout_dir:
            args.movies_dir = args.movies_dir or os.getenv("DIETER_CALCIUM_MOVIES_DIR")
        if not args.movie and not args.movies_dir:
            p.error("Supply --synthetic, --movie or --movies-dir")
    if args.movies_dir:
        extra = sorted(path.resolve() for path in Path(args.movies_dir).iterdir()
                       if path.suffix.lower() in (".npy", ".tif", ".tiff") and path.is_file())
        if not extra:
            p.error("No recordings in movies-dir")
    if not args.synthetic:
        path = Path(args.movie).resolve() if args.movie else extra[0]
        extra = [x for x in extra if x != path]
        frames = load_movie(path)
        source = (path, path.stat().st_size, path.stat().st_mtime_ns)
    out = outside_git(args.out)
    gap = 16 if adapt else max(2, max(k for k, _ in configs))
    train, test = split_blocks(len(frames), gap)
    pool, pool_keys = [], []
    if args.heldout_dir:
        from scripts.calcium_bakeoff.heldout import staged_movies
        pool_dir = os.getenv("DIETER_CALCIUM_POOL_DIR") if hybrid else None
        extra, staged = staged_movies(args.heldout_dir, frames, pool_dir)
        for movie, digest in staged:
            before, after = split_blocks(len(movie), gap)
            pool.append((movie[:after[0] - gap], before))
            pool_keys.append(digest)
        for other in extra:
            split_blocks(len(load_movie(other)), gap)
    elif not args.synthetic:
        rois = tile_rois(frames, train)
    summary = {}
    args.comparison = clip.Comparison()
    for index, (k, loss) in enumerate(configs, 1):
        if args.iteration and index != args.iteration:
            continue
        args.loss = loss
        label = f"k{k}-{loss or 'default'}"
        folder = out if len(configs) == 1 else out / label
        # The transfer check never scores the training recording. Show its first unseen movie.
        args.clip_source = folder / "recording-1" if args.heldout_dir else folder
        args.clip_label = label if not args.heldout_dir else f"{label} / recording 1"
        folder.mkdir(exist_ok=True)
        identity = fingerprint([source, k, gap, loss, args.seed, args.lr, args.patch, args.temporal_weight,
                                args.batch_size, args.epochs])
        if hybrid:
            identity = fingerprint([identity, pool_keys])
            fit("SUPPORT", frames[:test[0] - gap], train, k, args, folder, identity, pool=pool)
            nets = {}
        else:
            nets = {name: fit(name, frames, train, k, args, folder, identity) for name in wanted}
        cards = [] if args.heldout_dir else [evaluate(frames, test, nets, rois, truth, folder, args)]
        for i, other in enumerate(extra, 1):
            movie = load_movie(other)
            before, after = split_blocks(len(movie), gap)
            recording = folder / f"recording-{i}"
            predictors = nets
            if adapt:
                predictors = adapted_models(nets.get("SUPPORT"), movie[:after[0] - gap], before,
                                            other, args, recording, identity)
            cards.append(evaluate(movie, after, predictors, tile_rois(movie, before), None, recording, args))
            del predictors, movie
        del nets
        if args.heldout_dir:
            from core.chat.lab_recipes import HELDOUT, HELDOUT_ADAPT, HELDOUT_HYBRID
            from core.chat.lab_scoring import HELDOUT_GROUPS, HELDOUT_FIELDS, clean_scorecard
            rid = HELDOUT_HYBRID if hybrid else HELDOUT_ADAPT if adapt else HELDOUT
            summary = clean_scorecard({
                f"R{i}-{name}": {field: card[name].get(field) for field in HELDOUT_FIELDS}
                for i, card in enumerate(cards, 1) for name in HELDOUT_GROUPS[rid]
            }, rid)
            if not summary:
                raise ValueError("Incomplete held-out measurements")
            if hybrid:
                summary["R1-PooledHybrid"]["pool_recordings"] = len(pool)
            break
        if len(configs) == 1 and not extra:
            args.comparison.save(out)
            return cards[0]
        for name in wanted or BASELINES:
            summary[f"{label}-{name}"] = {
                key: metrics.mean_of([c[name].get(key) for c in cards])
                for key in cards[0][name]}
    # Complete, allowlisted held-out cards can have 15 rows for three recordings.
    if not args.heldout_dir:
        summary = clean_card(summary)
    write_json(out / "scorecard.json", summary)
    args.comparison.save(out)
    return summary


if __name__ == "__main__":
    main()
