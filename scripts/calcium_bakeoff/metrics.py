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
    threshold = active_sigmas * robust_sigma(w)
    return {
        "correlation": correlation(m, r),
        "amplitude_ratio": transient(m) / ref_amp if ref_amp > 1e-12 else None,
        "peak_shift": peak_frame(m) - peak_frame(r),
        "peak_frame": peak_frame(m),
        "snr_gain": snr_m / snr_raw if 0 < snr_raw < float("inf") else None,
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
