"""Capstone portfolio narrative (Studio #190): fill docs/capstone_narrative.md with numbers from stored data.

    DB_PATH=projects.db python scripts/capstone_narrative.py --user 1 [--through 2026-12-12]

Only watch data is used: the database is filtered with source_policy for the "ai" use, the same filter the
trainer_stimulus_evaluation tool uses, so Strava-sourced rows never reach a number. The output (narrative.md,
results.json and SVG charts) holds summary numbers only: no run ids, routes or streams. It is still private, so every
file carries capstone_report.MARKER and scripts/check_public_files.py refuses to commit it.
"""

import importlib
import io
import json
import math
import statistics
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from . import capstone_report, source_policy, sprint_load, stimulus

VERSION = "capstone-narrative-v1"
MARKER = capstone_report.MARKER
TEMPLATE = Path(__file__).resolve().parents[2] / "docs" / "capstone_narrative.md"
SYNTHETIC_TESTS = "tests.test_capstone_synthetic"
DIMENSION_KEYS = (("aerobic", "aerobic_minutes", "min"), ("threshold", "threshold_minutes", "min"),
                  ("severe", "severe_minutes", "min"), ("neuromuscular", "neuromuscular_seconds", "s"))
MEASURES = (("existing_load", "existing session load"), ("leg_load", "frozen leg load"))


def interval(r, n, z=1.96):
    """Approximate 95% interval for a Pearson r from n pairs (Fisher z), or None when it can't be worked out."""
    if r is None or n is None or n < 4 or abs(r) >= 1:
        return None
    centre, spread = math.atanh(r), z / math.sqrt(n - 3)
    return [round(math.tanh(centre - spread), 3), round(math.tanh(centre + spread), 3)]


def _pairs(sessions, modality, stimulus_key, measure):
    return [(float(s[stimulus_key]), float(s[measure])) for s in sessions
            if s["modality"] == modality and s.get(stimulus_key) is not None and s.get(measure) is not None]


def correlations(evaluation):
    """[{modality, measure, dimension, sessions, r, interval}] from stimulus.stored_evaluation's comparisons."""
    out = []
    for modality, measures in sorted(evaluation["comparisons"].items()):
        for measure, _ in MEASURES:
            for dimension, _, _ in DIMENSION_KEYS:
                found = measures.get(measure, {}).get(dimension)
                if found is None:
                    continue
                out.append({"modality": modality, "measure": measure, "dimension": dimension,
                            "sessions": found["sessions"], "r": found["pearson_r"],
                            "interval": interval(found["pearson_r"], found["sessions"])})
    return out


def coverage(sessions):
    """Session counts by modality and basis, and how many lack each dimension (counted, never filled in)."""
    out = {}
    for s in sessions:
        group = out.setdefault(s["modality"], {"sessions": 0, "basis": {}, "missing": {}})
        group["sessions"] += 1
        basis = s.get("basis") or "none"
        group["basis"][basis] = group["basis"].get(basis, 0) + 1
        for dimension, key, _ in DIMENSION_KEYS:
            if s.get(key) is None:
                group["missing"][dimension] = group["missing"].get(dimension, 0) + 1
    return out


def sprint_summary(rows):
    """Counts and medians over the stored sprint-load v1 rows (no per-run values)."""
    def median(key):
        values = [r[key] for r in rows if r.get(key) is not None]
        return round(statistics.median(values), 1) if values else None
    return {"runs": len(rows), "with_hard_efforts": sum(1 for r in rows if r.get("hard_efforts")),
            "median_hard_efforts": median("hard_efforts"), "median_sprint_count": median("sprint_count"),
            "median_peak_effort_seconds": median("peak_effort_seconds"), "median_leg_stress": median("leg_stress"),
            "flagged": sum(1 for r in rows if r.get("recovery_warning")),
            "missing_critical_speed": sum(1 for r in rows if "critical_speed" in (r.get("missing") or []))}


def synthetic_checks(module=SYNTHETIC_TESTS):
    """Run the synthetic detection tests; {ran, failed, names}, or {"error": ...} when they can't be loaded."""
    try:
        suite = unittest.defaultTestLoader.loadTestsFromModule(importlib.import_module(module))
    except Exception as exc:                       # run from outside the repository, or the file moved
        return {"error": f"couldn't load {module}: {type(exc).__name__}"}
    names = []

    def collect(group):
        for test in group:
            if isinstance(test, unittest.TestSuite):
                collect(test)
            else:
                names.append(test.id().rsplit(".", 1)[-1])
    collect(suite)
    result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
    return {"ran": result.testsRun, "failed": len(result.failures) + len(result.errors), "names": sorted(names)}


def _races(db):
    try:
        from . import plan
        return plan.race_bests(plan.PlanStore(db).settings())
    except Exception:                              # no settings table or no user context: anchors from runs only
        return None


def build(db, user_id, through=None, races=None, synthetic=None):
    """Every number the narrative needs, from watch data only."""
    through = through or date.today()
    through = through if isinstance(through, date) else date.fromisoformat(str(through))
    from . import strava
    strava.Sync(db)._conn()        # the workouts table the filter reads exists even on a fresh database
    watch = source_policy.filtered_db(db, user_id, "ai")
    races = races if races is not None else _races(db)
    evaluation = stimulus.stored_evaluation(watch, user_id, today=through, races=races)
    sessions = evaluation["sessions"]
    rows = sprint_load.rows(watch, user_id, until=through.isoformat())
    scatter = {dimension: _pairs(sessions, "run", key, "leg_load")
               for dimension, key, _ in DIMENSION_KEYS if dimension in ("severe", "neuromuscular")}
    return {"version": VERSION, "stimulus_version": evaluation["version"], "sprint_load_version": sprint_load.VERSION,
            "through": through.isoformat(), "races_used": bool(races), "coverage": coverage(sessions),
            "correlations": correlations(evaluation), "scatter": scatter, "sprint_load": sprint_summary(rows),
            "sprint_load_stale": sprint_load.stale(watch, user_id),
            "synthetic": synthetic if synthetic is not None else synthetic_checks()}


def _fmt_interval(found):
    return f"{found[0]} to {found[1]}" if found else "too few pairs"


def _data_text(result):
    lines = []
    for modality, group in sorted(result["coverage"].items()):
        basis = ", ".join(f"{n} by {b.replace('_', ' ')}" for b, n in sorted(group["basis"].items()))
        lines.append(f"- **{modality.title()}s**: {group['sessions']} sessions in the 42 days through "
                     f"{result['through']} ({basis}).")
    if not lines:
        lines.append(f"- No eligible watch sessions were stored in the 42 days through {result['through']}.")
    lines.append(f"- Sprint-load rows: {result['sprint_load']['runs']} watch runs up to {result['through']}.")
    if not result["races_used"]:
        lines.append("- Entered race times weren't available, so run anchors come from stored runs alone.")
    return "\n".join(lines)


def _synthetic_text(found):
    if "error" in found:
        return f"The synthetic checks couldn't be run here ({found['error']})."
    cases = ", ".join(n.removeprefix("test_").replace("_", " ") for n in found["names"])
    return (f"{found['ran'] - found['failed']} of {found['ran']} synthetic cases passed: {cases}. "
            "These confirm the code does what it was designed to do, not that it measures physiology.")


def _correlation_text(result):
    rows = [r for r in result["correlations"] if r["sessions"]]
    if not rows:
        return "No dimension had enough paired sessions to compare."
    head = "| Modality | Compared with | Dimension | Sessions | Pearson r | Approx. 95% interval |\n|---|---|---|---|---|---|"
    names = dict(MEASURES)
    body = "\n".join(f"| {r['modality']} | {names[r['measure']]} | {r['dimension']} | {r['sessions']} | "
                     f"{'n/a' if r['r'] is None else r['r']} | "
                     f"{'no spread to compare' if r['r'] is None else _fmt_interval(r['interval'])} |" for r in rows)
    return (f"{head}\n{body}\n\nDescriptive only: the thresholds weren't fitted to these sessions, and with this "
            "few pairs the intervals are wide.")


def _sprint_text(s, stale):
    hint = " Some newer runs aren't scored yet: run `python -m apps.trainer.sprint_load <db> <user>` first."
    if not s["runs"]:
        return "No sprint-load rows are stored yet." + (hint if stale else "")
    text = (f"{s['runs']} watch runs scored; {s['with_hard_efforts']} had at least one hard effort. Medians: "
            f"{s['median_hard_efforts']} hard efforts, {s['median_sprint_count']} sprints, "
            f"{s['median_peak_effort_seconds']} s longest effort, leg stress {s['median_leg_stress']}. "
            f"{s['flagged']} runs were flagged as well above the previous four weeks, and "
            f"{s['missing_critical_speed']} runs had no critical speed for an anaerobic estimate.")
    return text + (hint if stale else "")


def _missing_text(result):
    lines = []
    for modality, group in sorted(result["coverage"].items()):
        for dimension, n in sorted(group["missing"].items()):
            lines.append(f"- {n} of {group['sessions']} {modality} sessions have no {dimension} value.")
    return "\n".join(lines)


def charts(result):
    """{file name: svg} drawn from summary numbers and paired dimension values only."""
    out = {}
    rows = [r for r in result["correlations"] if r["r"] is not None]
    if rows:
        out["correlations.svg"] = _interval_chart("Stimulus dimensions vs existing measures (r, approx. 95%)", rows)
    for dimension, pairs in sorted(result["scatter"].items()):
        if len(pairs) >= 3:
            unit = dict((d, u) for d, _, u in DIMENSION_KEYS)[dimension]
            out[f"{dimension}_vs_leg_load.svg"] = _scatter(f"Runs: {dimension} time ({unit}) vs leg load", pairs)
    if result["coverage"]:
        out["sessions.svg"] = capstone_report._bars(
            "Eligible watch sessions by modality", [(m, g["sessions"]) for m, g in sorted(result["coverage"].items())])
    return out


def _interval_chart(title, rows):
    names = dict(MEASURES)
    left, width, step = 260, 300, 24

    def x(v):
        return round(left + (v + 1) / 2 * width, 1)
    parts = [f'<line x1="{x(0)}" y1="34" x2="{x(0)}" y2="{40 + step * len(rows)}" stroke="currentColor" opacity="0.3"/>']
    for i, r in enumerate(rows):
        y = 40 + i * step + 10
        label = f"{r['modality']} {r['dimension']} vs {names[r['measure']]} (n={r['sessions']})"
        parts.append(f'<text x="8" y="{y + 4}" font-size="11" fill="currentColor">{label}</text>')
        if r["interval"]:
            parts.append(f'<line x1="{x(r["interval"][0])}" y1="{y}" x2="{x(r["interval"][1])}" y2="{y}" '
                         'stroke="#4f7cac" stroke-width="2"/>')
        parts.append(f'<circle cx="{x(r["r"])}" cy="{y}" r="4" fill="#4f7cac"/>')
    h = 60 + step * len(rows)
    parts.append(f'<text x="{x(-1)}" y="{h - 6}" font-size="11" fill="currentColor">-1</text>'
                 f'<text x="{x(0) - 3}" y="{h - 6}" font-size="11" fill="currentColor">0</text>'
                 f'<text x="{x(1) - 6}" y="{h - 6}" font-size="11" fill="currentColor">1</text>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="580" height="{h}" role="img" aria-label="{title}">'
            f'<text x="8" y="22" font-size="14" font-weight="bold" fill="currentColor">{title}</text>'
            f'{"".join(parts)}</svg>')


def _scatter(title, pairs):
    xs, ys = [p[0] for p in pairs], [p[1] for p in pairs]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    left, top, w, h = 50, 40, 460, 260

    def sx(v):
        return round(left + (v - x0) / ((x1 - x0) or 1) * w, 1)

    def sy(v):
        return round(top + h - (v - y0) / ((y1 - y0) or 1) * h, 1)
    dots = "".join(f'<circle cx="{sx(a)}" cy="{sy(b)}" r="3.5" fill="#4f7cac" opacity="0.8"/>' for a, b in pairs)
    axes = (f'<line x1="{left}" y1="{top + h}" x2="{left + w}" y2="{top + h}" stroke="currentColor" opacity="0.4"/>'
            f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top + h}" stroke="currentColor" opacity="0.4"/>'
            f'<text x="{left}" y="{top + h + 18}" font-size="11" fill="currentColor">{round(x0, 1)}</text>'
            f'<text x="{left + w - 20}" y="{top + h + 18}" font-size="11" fill="currentColor">{round(x1, 1)}</text>'
            f'<text x="4" y="{top + h}" font-size="11" fill="currentColor">{round(y0, 1)}</text>'
            f'<text x="4" y="{top + 10}" font-size="11" fill="currentColor">{round(y1, 1)}</text>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="560" height="{top + h + 30}" role="img" '
            f'aria-label="{title}"><text x="8" y="22" font-size="14" font-weight="bold" fill="currentColor">'
            f'{title}</text>{axes}{dots}</svg>')


def render(result, template=None, built=None):
    """The finished narrative: the template after its intro, with every placeholder filled, marked private."""
    text = template if template is not None else TEMPLATE.read_text(encoding="utf-8")
    text = text.split("\n---\n", 1)[-1].lstrip("\n")
    files = sorted(charts(result))
    fills = {"built": built or datetime.now(timezone.utc).date().isoformat(), "through": result["through"],
             "data": _data_text(result), "synthetic": _synthetic_text(result["synthetic"]),
             "correlations": _correlation_text(result),
             "sprint_load": _sprint_text(result["sprint_load"], result["sprint_load_stale"]),
             "charts": "\n".join(f"![{f}]({f})" for f in files) or "No charts: too few sessions.",
             "missing": _missing_text(result)}
    for key, value in fills.items():
        text = text.replace("{{" + key + "}}", value)
    return f"<!-- {MARKER} -->\n{text}"


def write(result, folder, template=None):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "narrative.md").write_text(render(result, template), encoding="utf-8")
    (folder / "results.json").write_text(json.dumps({**result, "marked": MARKER}, indent=2, sort_keys=True) + "\n")
    for name, svg in charts(result).items():
        (folder / name).write_text(f"{svg}\n<!-- {MARKER} -->\n", encoding="utf-8")
    return folder
