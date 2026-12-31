"""Presentation-only comparisons within a single completed Lab scorecard."""

from math import isfinite

from core.chat.lab_scoring import HELDOUT_ROWS

_LOWER = {"mse", "abs_peak_shift", "false_activity_rate", "p50-ms", "p95-ms", "invalid", "escalate"}
_EXTRA = (("p95-ms", "p95 ms"), ("invalid", "Invalid"), ("escalate", "Escalation"))
_ALIASES = {"p50_ms": "p50-ms", "p95_ms": "p95-ms", "escalation_rate": "escalate"}
_HEADLINES = {
    "calcium": (("dff_snr_gain", "Best dF/F SNR"), ("spike_correlation", "Best spike correlation"),
                ("amplitude_ratio", "Amplitude closest to 1"), ("abs_peak_shift", "Least peak shift"),
                ("psnr", "Best pixel PSNR")),
    "ask": (("first", "Best exact"), ("args", "Best args"), ("p50-ms", "Fastest p50 (ms)"),
            ("invalid", "Lowest invalid"), ("escalate", "Lowest escalation")),
}


def _rank(key, value):
    if key == "amplitude_ratio":
        # Stored metrics have six decimals. Equal deviations either side of 1 tie.
        return -round(abs(value - 1), 6)
    return -value if key in _LOWER else value


def summarize(family, scorecard):
    """Return display rows and every tied winner, leaving the stored scores alone."""
    rows = {}
    for model, metrics in (scorecard or {}).items():
        row = {k: v for k, v in (metrics or {}).items() if type(v) in (int, float) and isfinite(v)}
        for alias, key in _ALIASES.items():
            if alias in row:
                row.setdefault(key, row[alias])
        rows[model] = row

    columns = list(family["columns"])
    if family["id"] == "ask":
        columns.extend((k, label) for k, label in _EXTRA if any(k in row for row in rows.values()))
    winners = {}
    if rows.keys() & set(HELDOUT_ROWS):
        # The notebook compares the three methods within each movie.
        return dict(rows=rows, columns=columns, winners={k: [] for k, _ in columns}, highlights=[])
    for key, _ in columns:
        ranks = {model: _rank(key, row[key]) for model, row in rows.items() if key in row}
        best = max(ranks.values(), default=None)
        winners[key] = [model for model, rank in ranks.items() if rank == best]
    highlights = [(key, label) for key, label in _HEADLINES.get(family["id"], ()) if winners.get(key)]
    return dict(rows=rows, columns=columns, winners=winners, highlights=highlights)
