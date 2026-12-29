#!/usr/bin/env python
"""Train and compare calcium denoisers on matched time blocks, then export CSVs for calcium_review.

    python scripts/calcium_bakeoff/run_bakeoff.py --synthetic --device cpu --epochs 1
    python scripts/calcium_bakeoff/run_bakeoff.py --movie D:/recordings/run.npy --device cuda --epochs 20

Without torch only the two baselines run. Nothing here uploads or commits anything.
"""
import argparse
import csv
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import metrics  # noqa: E402
import models  # noqa: E402
import synthetic  # noqa: E402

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
    import numpy as np
    arr = np.stack([raw[t] for t in test]).astype("float64")
    h, w = arr.shape[1:]
    scored = []
    for y in range(0, h - tile + 1, tile):
        for x in range(0, w - tile + 1, tile):
            tr = arr[:, y:y + tile, x:x + tile].mean(axis=(1, 2))
            scored.append((float(tr.std() / max(tr.mean(), 1e-9)), y, x))
    scored.sort(reverse=True)
    pick = [("cells", s) for s in scored[:n_active]] + [("silent", s) for s in scored[-n_silent:]]
    return [{"id": i, "group": g, "y": y + tile // 2, "x": x + tile // 2,
             "box": (y, y + tile, x, x + tile), "active": g == "cells"}
            for i, (g, (_, y, x)) in enumerate(pick)]


def build_exports(raw, preds, test, rois, truth=None):
    """Return (frame_rows, region_rows, scorecard) for the methods in `preds` ({name: {t: frame}})."""
    names = list(preds)
    frame_rows = [[t] + [round(metrics.mse(preds[n][t], raw[t]), 6) for n in names] for t in test]
    raw_by_t = {t: raw[t] for t in test}
    ref_by_t = {t: truth[t] for t in test} if truth is not None else raw_by_t
    region_rows, per = [], {n: {"rows": [], "silent_m": [], "silent_w": []} for n in names}
    for roi in rois:
        box = roi["box"]
        wt = roi_series(raw_by_t, test, box)
        rt = roi_series(ref_by_t, test, box)
        raw_active = metrics.region_metrics(wt, rt, wt)["active"]
        base = metrics.region_metrics(wt, rt, wt)
        rows = [("Raw", base, 0)]
        for n in names:
            mt = roi_series(preds[n], test, box)
            rm = metrics.region_metrics(mt, rt, wt)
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


def write_exports(out, names, frame_rows, region_rows, card):
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "frame_errors.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["frame"] + [f"{n}_mse" for n in names])
        w.writerows(frame_rows)
    with open(os.path.join(out, "region_details.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(REGION_HEADER)
        w.writerows(region_rows)
    with open(os.path.join(out, "scorecard.json"), "w", encoding="utf-8") as f:
        json.dump(card, f, indent=2)


def format_scorecard(card):
    cols = ["mse", "psnr", "dff_snr_gain", "amplitude_ratio", "abs_peak_shift",
            "trace_correlation", "spike_correlation", "false_activity_rate"]
    lines = ["method".ljust(10) + "".join(c[:14].rjust(16) for c in cols)]
    for n, row in card.items():
        lines.append(n.ljust(10) + "".join(("-" if row[c] is None else f"{row[c]:.3f}").rjust(16) for c in cols))
    lines.append("Lower MSE does not establish a biological improvement; read the other columns.")
    return "\n".join(lines)


def load_movie(path):
    import numpy as np
    if path.lower().endswith(".npy"):
        return np.load(path, mmap_mode="r")
    import tifffile  # optional, only for .tif
    return tifffile.imread(path)


def train_and_predict(kind, frames, train, test, k, args):
    """Train one model on the train block and return {t: predicted frame}. Needs torch and numpy."""
    import numpy as np
    import torch
    device = torch.device(args.device)
    if device.type == "cuda":
        total = torch.cuda.get_device_properties(device).total_memory / 1024 ** 3
        torch.cuda.set_per_process_memory_fraction(min(1.0, args.max_vram_gb / total))
    torch.manual_seed(args.seed)
    scale = float(np.percentile(np.stack([frames[t] for t in train[::max(1, len(train) // 50)]]), 99.5)) or 1.0
    net = (models.BlindSpot3DUNet(k) if kind == "SUPPORT" else models.ConvAttnDenoiser(k)).to(device)
    opt = torch.optim.AdamW(net.parameters(), lr=args.lr)
    h, w = frames[0].shape
    ps = min(args.patch, h, w)
    rng = np.random.default_rng(args.seed)

    def window(t, y=0, x=0, size=None):
        idx = models.window_indices(t, k, len(frames))
        sl = (slice(y, y + size), slice(x, x + size)) if size else (slice(None), slice(None))
        arr = np.stack([frames[i][sl] for i in idx]).astype("float32") / scale
        return torch.from_numpy(arr)[None, None].to(device)

    for epoch in range(args.epochs):
        order = rng.permutation(train)
        total_loss = 0.0
        for t in order:
            y, x = int(rng.integers(0, h - ps + 1)), int(rng.integers(0, w - ps + 1))
            inp = window(int(t), y, x, ps)
            target = torch.from_numpy(frames[int(t)][y:y + ps, x:x + ps].astype("float32") / scale)[None, None].to(device)
            prev = torch.from_numpy(frames[int(t) - 1][y:y + ps, x:x + ps].astype("float32") / scale)[None, None].to(device)
            if kind == "SUPPORT":
                mask = models.spatial_blind_mask(target.shape, 0.05, device)
                pred = net(inp * (1 - mask))  # hidden pixels are scored, never seen
                loss = models.hybrid_loss(pred, target, prev, 0.0, mask)
            else:
                pred = net(inp)
                loss = models.hybrid_loss(pred, target, prev, args.temporal_weight)
            opt.zero_grad()
            loss.backward()
            opt.step()
            total_loss += float(loss)
        print(f"{kind} epoch {epoch + 1}/{args.epochs} loss {total_loss / len(order):.5f}", flush=True)
    net.eval()
    out = {}
    with torch.no_grad():
        for t in test:
            out[t] = net(window(t)).squeeze().cpu().numpy() * scale
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--movie", help="a .npy (frames, y, x) or .tif recording")
    src.add_argument("--synthetic", action="store_true", help="use the built-in movie with known ground truth")
    p.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    p.add_argument("--epochs", type=int, default=5)
    p.add_argument("--max-vram-gb", type=float, default=20.0, help="safety cap for GPU memory")
    p.add_argument("--window", type=int, default=2, help="k: neighbour frames on each side")
    p.add_argument("--patch", type=int, default=64)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--temporal-weight", type=float, default=1.0)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--out", default="bakeoff_out")
    p.add_argument("--methods", default="SUPPORT,ConvAttn", help="comma list; '' for baselines only")
    args = p.parse_args(argv)
    if args.device == "cuda" and not (models.TORCH_AVAILABLE and models.torch.cuda.is_available()):
        p.error("--device cuda needs a CUDA build of PyTorch")
    k = args.window
    truth = None
    if args.synthetic:
        data = synthetic.make_movie(seed=args.seed)
        frames, truth, rois = data["raw"], data["clean"], data["rois"]
    else:
        frames = load_movie(args.movie)
    train, test = split_blocks(len(frames), k)
    preds = run_baselines(frames, test, k)
    wanted = [m for m in args.methods.split(",") if m]
    if wanted and not models.TORCH_AVAILABLE:
        print("torch not found: running the baselines only", file=sys.stderr)
        wanted = []
    if wanted and args.synthetic:
        import numpy as np
        frames_np = np.array(frames, dtype="float32")
    else:
        frames_np = frames
    for kind in wanted:
        preds[kind] = train_and_predict(kind, frames_np, train, test, k, args)
    if not args.synthetic:
        rois = tile_rois(frames, test)
    names, frame_rows, region_rows, card = build_exports(frames_np if wanted else frames, preds, test, rois, truth)
    write_exports(args.out, names, frame_rows, region_rows, card)
    print(format_scorecard(card))
    print(f"\nWrote frame_errors.csv, region_details.csv and scorecard.json to {args.out}")
    print("Open scripts/calcium_review/index.html and choose the two CSV files.")
    return card


if __name__ == "__main__":
    main()
