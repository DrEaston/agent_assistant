"""Deterministic synthetic calcium movie with known ground truth (stdlib only)."""
import math
import random


def make_movie(frames=240, size=24, cells=8, silent=4, seed=0, rate=0.01, wave_every=60,
               decay=0.92, amp=6.0, baseline=20.0, read_sigma=2.0, gain=1.0):
    """Return a dict: raw, clean (lists of frames, each a list of rows), rois, spikes, waves.

    Each ROI is a 3x3 square. Active cells spike at random and all together at the population waves.
    Silent ROIs hold only baseline, so any activity a model puts there is false activity.
    """
    rng = random.Random(seed)
    spots, tries = [], 0
    while len(spots) < cells + silent and tries < 10000:
        tries += 1
        y, x = rng.randint(2, size - 3), rng.randint(2, size - 3)
        if all(abs(y - a) > 3 or abs(x - b) > 3 for a, b in spots):
            spots.append((y, x))
    if len(spots) < cells + silent:
        raise ValueError("movie too small for that many cells")
    waves = list(range(wave_every, frames - 2, wave_every))
    rois, spikes, traces = [], [], []
    for i, (y, x) in enumerate(spots):
        active = i < cells
        s = [0.0] * frames
        if active:
            for t in range(frames):
                if rng.random() < rate or t in waves:
                    s[t] = 1.0
        c, tr = 0.0, []
        for t in range(frames):
            c = c * decay + s[t] * amp
            tr.append(c)
        rois.append({"id": i, "group": "cells" if active else "silent", "y": y, "x": x,
                     "box": (y - 1, y + 2, x - 1, x + 2), "active": active})
        spikes.append(s)
        traces.append(tr)
    clean, raw = [], []
    for t in range(frames):
        cf = [[baseline] * size for _ in range(size)]
        for r, tr in zip(rois, traces):
            y0, y1, x0, x1 = r["box"]
            for yy in range(y0, y1):
                for xx in range(x0, x1):
                    cf[yy][xx] += tr[t] * 4.0
        rf = [[max(0.0, v + rng.gauss(0, math.sqrt(max(v, 0.0) * gain)) + rng.gauss(0, read_sigma))
               for v in row] for row in cf]
        clean.append(cf)
        raw.append(rf)
    return {"raw": raw, "clean": clean, "rois": rois, "spikes": spikes, "waves": waves}
