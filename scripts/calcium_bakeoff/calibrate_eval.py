"""Sweep ROI radii for raw and baseline predictions, or use calibrate on trained outputs."""
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.calcium_bakeoff import metrics
from scripts.research_artifacts import clean_card, write_json

RADII = (2, 3, 4, 5, 6)


def calibrate(movie, rois, radius, alpha=.7, labelled=False):
    # Mask all other known synthetic sources, including those inside a large disk.
    sources = {}
    if labelled:
        for r in rois:
            if r["group"] == "cells":
                a, b, c, d = r["box"]
                sources[r["id"]] = {(i, j) for i in range(a, b) for j in range(c, d)}
    traces, scores, nulls = {}, {}, []
    for r in rois:
        uid = r["id"]
        exclude = set().union(*(p for key, p in sources.items() if uid != key))
        trace, *shifted = metrics.annulus_traces(movie, r["y"], r["x"], radius, alpha,
                                                exclude=exclude)
        traces[uid] = trace
        scores[uid] = metrics.sustained_score(trace)
        if r["group"] == "cells":
            nulls.extend(map(metrics.sustained_score, shifted))
    if not nulls:
        raise ValueError("No candidate cells")
    # Compare maxima to maxima to account for the length of the recording.
    threshold = max(4., metrics.percentile(nulls, .99))
    active = {uid: int(v > threshold) for uid, v in scores.items()}
    cells = [active[r["id"]] for r in rois if r["group"] == "cells"]
    silent = [active[r["id"]] for r in rois if r["group"] == "silent"]
    stats = dict(radius=radius, threshold=threshold, active_cells=sum(cells), cells=len(cells),
                 silent_regions=len(silent), active_rate=sum(cells) / len(cells),
                 shifted_rate=sum(s > threshold for s in nulls) / len(nulls))
    if silent:
        stats["false_activity_rate"] = sum(silent) / len(silent)
    return stats, active, traces


def sweep(movies, rois, out, alpha=.7, labelled=False, radius=3):
    cards, selected = {}, {}
    for r in RADII:
        card = {}
        for name, movie in movies.items():
            stats, flags, traces = calibrate(movie, rois, r, alpha, labelled)
            card[name] = stats
            if r == radius:
                selected[name] = flags, traces
        cards[r] = clean_card(card)
        write_json(Path(out) / f"radius-{r}" / "scorecard.json", cards[r])
    return cards, selected


def main(argv=None):
    from scripts.calcium_bakeoff.run_bakeoff import main as run
    return run([*(sys.argv[1:] if argv is None else argv), "--methods", ""], calibration=True)


if __name__ == "__main__":
    main()
