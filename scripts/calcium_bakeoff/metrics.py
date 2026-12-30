"""Biological fidelity metrics for denoised calcium movies. Stdlib only; numpy arrays also work."""
import math


def mse(a, b):
    """Mean squared error between two equal-shape frames (nested lists or arrays)."""
    if hasattr(a, "shape"):
        return float(((a.astype("float64") - b.astype("float64")) ** 2).mean())
    n = total = 0
    for ra, rb in zip(a, b):
        for u, v in zip(ra, rb):
            total += (u - v) ** 2
            n += 1
    return total / n if n else 0.0


def psnr(error, peak):
    return float("inf") if error <= 0 else 10 * math.log10(peak * peak / error)


def roi_trace(movie, box):
    """Mean over a (y0, y1, x0, x1) rectangle, per frame."""
    y0, y1, x0, x1 = box
    if hasattr(movie, "shape"):
        return [float(v) for v in movie[:, y0:y1, x0:x1].mean(axis=(1, 2))]
    n = (y1 - y0) * (x1 - x0)
    return [sum(sum(row[x0:x1]) for row in f[y0:y1]) / n for f in movie]


def percentile(values, q):
    s = sorted(values)
    if not s:
        return 0.0
    k = (len(s) - 1) * q
    lo = int(math.floor(k))
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def dff(trace, base_q=0.2):
    f0 = percentile(trace, base_q)
    if abs(f0) < 1e-9:
        f0 = 1e-9
    return [(v - f0) / f0 for v in trace]


def robust_sigma(values):
    med = percentile(values, 0.5)
    return 1.4826 * percentile([abs(v - med) for v in values], 0.5)


def snr(d):
    """Peak dF/F over the robust noise level of the same trace."""
    sigma = robust_sigma(d)
    return (max(d) - percentile(d, 0.5)) / sigma if sigma > 1e-12 else float("inf")


def quiet_snr(d):
    """Same peak above median as snr(), scaled by the quiet part of the trace."""
    return transient(d) / quiet_sigma(d)


def correlation(a, b):
    n = len(a)
    if n < 2:
        return None
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if va <= 1e-12 or vb <= 1e-12:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)


def ar1_deconvolve(d, g=0.92):
    """Non-negative AR(1) spike estimate: s[t] = max(0, x[t] - g * x[t-1])."""
    return [max(0.0, d[t] - g * (d[t - 1] if t else 0.0)) for t in range(len(d))]


def peak_frame(d):
    return max(range(len(d)), key=d.__getitem__)


def transient(d):
    return max(d) - percentile(d, 0.5)


def region_metrics(method_trace, ref_trace, raw_trace, g=0.92, active_sigmas=4.0):
    """Per-ROI numbers for one method against the reference (ground truth or raw)."""
    m, r, w = dff(method_trace), dff(ref_trace), dff(raw_trace)
    ref_amp = transient(r)
    snr_raw, snr_m = snr(w), snr(m)
    quiet_raw = quiet_snr(w)
    threshold = active_sigmas * robust_sigma(w)
    return {
        "correlation": correlation(m, r),
        "amplitude_ratio": transient(m) / ref_amp if ref_amp > 1e-12 else None,
        "peak_shift": peak_frame(m) - peak_frame(r),
        "peak_frame": peak_frame(m),
        "snr_gain": snr_m / snr_raw if 0 < snr_raw < float("inf") else None,
        "quiet_snr_gain": quiet_snr(m) / quiet_raw if 0 < quiet_raw < float("inf") else None,
        "spike_correlation": correlation(ar1_deconvolve(m, g), ar1_deconvolve(r, g)),
        "active": 1 if max(m) - percentile(m, 0.5) > threshold else 0,
    }


def false_activity_rate(method_traces, raw_traces, sigmas=4.0):
    """Share of silent-ROI frames where the method's dF/F exceeds the raw noise level by `sigmas`."""
    hits = total = 0
    for mt, wt in zip(method_traces, raw_traces):
        m, w = dff(mt), dff(wt)
        limit = sigmas * robust_sigma(w)
        med = percentile(m, 0.5)
        hits += sum(1 for v in m if v - med > limit)
        total += len(m)
    return hits / total if total else 0.0


def mean_of(values):
    v = [x for x in values if x is not None and math.isfinite(x)]
    return sum(v) / len(v) if v else None

def quiet_sigma(trace):
    """Use differences of adjacent lower-quantile samples to limit event bias."""
    q = percentile(trace, .65)
    diffs = [b - a for a, b in zip(trace, trace[1:]) if max(a, b) <= q]
    return max(robust_sigma(diffs) / math.sqrt(2), robust_sigma([x for x in trace if x <= q]), 1e-9)


def sustained_score(trace):
    """Largest three-frame mean excursion in units of quiet noise."""
    base = percentile(trace, .5)
    return max(0., max((sum(t) / 3 - base for t in zip(trace, trace[1:], trace[2:])),
                       default=0.) / quiet_sigma(trace))


def annulus_traces(movie, y, x, radius, alpha=.7, shifts=4, exclude=()):
    """Return the corrected trace and nulls with independent circular pixel shifts."""
    n, h, w = len(movie), len(movie[0]), len(movie[0][0])
    outer = radius + 5
    disk, ring = [], []
    for i in range(max(0, y - outer), min(h, y + outer + 1)):
        for j in range(max(0, x - outer), min(w, x + outer + 1)):
            d = (i - y)**2 + (j - x)**2
            if (i, j) in exclude:
                continue
            if d <= radius**2:
                disk.append((i, j))
            elif (radius + 2)**2 <= d <= outer**2:
                ring.append((i, j))
    if not disk or not ring:
        raise ValueError("Region needs both signal and surrounding background pixels")

    def means(points):
        import random
        rng = random.Random(42)
        if hasattr(movie, "shape"):
            import numpy as np
            yy, xx = zip(*points)
            pixels = movie[:, yy, xx].astype("float64")
            yield pixels.mean(axis=1)
            for _ in range(shifts):
                offsets = [rng.randrange(n) for _ in points]
                yield pixels[(np.arange(n)[:, None] + offsets) % n, np.arange(len(points))].mean(axis=1)
        else:
            pixels = [[float(f[i][j]) for f in movie] for i, j in points]
            yield [sum(row) / len(points) for row in zip(*pixels)]
            for _ in range(shifts):
                shifted = []
                for pixel in pixels:
                    k = rng.randrange(n)
                    shifted.append(pixel[k:] + pixel[:k])
                yield [sum(row) / len(points) for row in zip(*shifted)]

    return [[float(a - alpha * b) for a, b in zip(inner, bg)]
            for inner, bg in zip(means(disk), means(ring))]
