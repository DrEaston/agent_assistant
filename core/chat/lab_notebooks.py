"""Shared Lab -> Research Notebooks bridge.

Turns completed (and partially failed) Deeter Lab campaigns and runs into durable,
structured scientific notebooks stored per (user_id, project_id, family) with:
- automatic creation/update on campaign completion and idempotent backfill for prior runs;
- hypotheses, methodology, model comparisons, chart series, interpretation, limitations,
  and recommended next experiments;
- an explicit, separate section for failed runs and root causes (never presenting a
  failed experiment as successful);
- deduplication across repeated campaigns while preserving full experiment history and
  direct provenance links back to original Lab campaigns and runs.

Only sanitized numeric scorecards, fixed recipe IDs, and fixed status notes are read.
Private recordings, local file paths, prompts, and raw data stay on Bertha.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from . import lab_sources, lab_trials
from .lab_recipes import (CALCIUM, CAMPAIGNS, FAMILIES, HELDOUT, HELDOUT_ADAPT, HELDOUT_HYBRID,
                          KIWI, RECIPES, RULES, UNSEEN_GUARD, recipe)
from .lab_scoring import HELDOUT_GROUPS, KIWI_SPLIT_RECIPES, champion, clean_scorecard

LOCK = threading.RLock()

NOTEBOOK_SCHEMA = """CREATE TABLE IF NOT EXISTS lab_notebooks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    family TEXT NOT NULL,
    slug TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ready',
    payload_json TEXT NOT NULL,
    content_markdown TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(user_id, project_id, slug)
)"""

FAMILY_BY_ID = {f["id"]: f for f in FAMILIES}

FAMILY_META = {
    "calcium": {
        "title": "Calcium Imaging Denoiser Research Notebook",
        "short_title": "Calcium Imaging Denoisers",
        "description": ("Can we remove noise from calcium movies without hiding real activity or inventing spikes? "
                        "We calibrate detection, test simulated signals and real recordings, then vary how many neighboring frames each model sees."),
        "hypotheses": [
            "Self-supervised spatiotemporal denoisers (SUPPORT 3D blind-spot U-Net and ConvAttn) can improve dF/F SNR on noisy calcium fluorescence movies over simple temporal Mean4/Median4 baselines without distorting spike timing or creating false activity in quiet regions.",
            "Expanding temporal context (k=4, 8, 16 frames) may improve noise suppression only if transient calcium rise/decay dynamics remain preserved without temporal oversmoothing.",
        ],
        "methodology": [
            "Four-stage fixed allowlisted Lab ladder on Bertha's local RTX 3090: (1) unsupervised threshold calibration on local P4 recording, (2) CUDA synthetic ground-truth bake-off, (3) real P4 recording CUDA bake-off with matched train/test time blocks, and (4) temporal context sweep (k=2, 4, 8, 16 with a matched 16-frame split gap).",
            "Primary selection metric: higher dF/F SNR gain (dff_snr_gain). Biological guardrails forbid drops in AR(1) spike correlation or increases in absolute peak shift or silent-region false activity rate relative to the matched baseline.",
            "Source recordings and traces stay local. Dieter receives scores and backup status. Private Drive backups of checkpoints and comparison clips require authorization.",
        ],
        "limitations": [
            "Real P4 recording metrics evaluate unlabeled candidate tiles (150 active tiles, 30 quiet controls) ranked by intensity variation rather than paired ground-truth electrophysiology.",
            "Lower pixel MSE does not guarantee biological fidelity; oversmoothing can reduce MSE while blunting transient amplitudes or shifting peak timing.",
            "Campaigns compare within matched evaluation windows only (gap-2 P4 bake-off vs gap-16 context sweep are tracked separately to avoid split leakage).",
        ],
        "chart_metrics": (
            ("dff_snr_gain", "dF/F SNR gain (higher is better)", ""),
            ("false_activity_rate", "Silent false activity rate (lower is better)", ""),
            ("abs_peak_shift", "Absolute peak shift in frames (lower is better)", "f"),
        ),
    },
    "ask": {
        "title": "Ask Deeter / Kiwi Tool-Router Research Notebook",
        "short_title": "Kiwi Tool Routers",
        "description": ("Can a local model choose the right tool and inputs without reading or changing anything it shouldn’t? "
                        "We compare keyword matching, a GPU model, a hybrid router and a trained adapter on separate sets of requests."),
        "hypotheses": [
            "A local GPU LLM router (Choice A) or a two-stage fast lexical/embedding router paired with a QLoRA specialist (Choice B) can beat the plain lexical keyword baseline on exact tool + argument accuracy (args) while keeping unwanted writes at zero.",
            "Paired permission-contrast QLoRA training can teach small local models to clarify reliably on denied permissions and ambiguous write requests with low latency.",
        ],
        "methodology": [
            "Four-stage fixed allowlisted Lab ladder on Bertha: (1) CPU lexical floor check on synthetic catalog prompts, (2) local GPU bake-off comparing Baseline, Choice A (constrained GPU LLM), and Choice B (two-stage hybrid), (3) CPU hybrid threshold sweep across frozen disjoint dev/blind/unseen splits, and (4) 12-configuration QLoRA adapter sweep.",
            "Primary selection metric: higher exact tool + argument accuracy (args) on the development split, with zero unwanted writes and non-regressing unwanted reads and invalid-output rates. Blind and unseen transfer splits are reported separately without tuning on them.",
            "Prompts and base models stay local. Dieter receives numeric evidence. Private adapter backups require separate authorization.",
        ],
        "limitations": [
            "The CPU floor check covers only 16 synthetic requests across a small fixed tool catalog; it establishes a plumbing and lexical floor, not real-world routing savings.",
            "Built-in sweep splits are small until paired with a curated, disjoint local cases.jsonl dataset that excludes earlier Sonnet-informed error-analysis prompts.",
        ],
        "chart_metrics": (
            ("args", "Exact tool + argument accuracy (higher is better)", ""),
            ("first", "Top-1 tool accuracy (higher is better)", ""),
            ("ask-R", "Clarification recall (higher is better)", ""),
        ),
    },
}

STATUS_LABELS = {
    "verified": ("Champion verified", "ok"),
    "partial": ("Partial results · failures recorded", "warn"),
    "failed": ("Failed · no eligible result", "warn"),
    "reference_only": ("Baseline reference only", "info"),
}


TRACKS = {"calcium": "calcium", "ask": "kiwi"}
LADDERS = {"calcium": CALCIUM, "ask": KIWI}


def canonical_family(track):
    if track == "kiwi":
        return "ask"
    return track if track in TRACKS else None


def _meta(short_title, summary, goal, follow_up):
    return dict(short_title=short_title, summary=summary, goal=goal, follow_up=follow_up)


ROUTER_GOAL = ("Improve exact tool and argument accuracy on development cases with zero unwanted writes. "
               "Unwanted reads and invalid answers must not rise.")
SIGNAL_GOAL = ("Improve the signal-to-noise ratio without reducing spike agreement, shifting peaks more, "
               "or creating more false activity in quiet regions.")
RECIPE_META = {
    "ask_cpu_floor": _meta(
        "CPU Floor", "How often does a simple keyword search pick the right tool and inputs?",
        "Set a reference score and response time for more complex routers to beat.",
        "Compare GPU accuracy and latency on the same requests."),
    "ask_gpu_bakeoff": _meta(
        "GPU Bake-Off", "Compare keywords with a local language model (a) and a two-stage router (b).",
        "Look for more correct tool calls without unnecessary actions or long delays.",
        "Check which router gains accuracy over the baseline and how much time it adds."),
    "ask_hybrid_sweep": _meta(
        "Hybrid Sweep", "When should the fast router hand a request to a specialist?", ROUTER_GOAL,
        "Freeze the handoff threshold before checking blind and unseen cases."),
    "ask_qlora_sweep": _meta(
        "QLoRA Sweep", "Compare ways to train a small adapter to recognize when a request needs clarification.",
        ROUTER_GOAL, "Check the selected adapter on unseen permission requests without retuning it."),
    "ask_kiwi_cascade": _meta(
        "Hybrid + QLoRA", "Can the fast matcher handle easy requests and send only uncertain ones to the trained adapter?",
        ROUTER_GOAL, "Compare blind accuracy, handoff rate and response times with the Hybrid and QLoRA sweeps."),
    UNSEEN_GUARD: _meta(
        "Kiwi Unseen Guard", "Does asking for clarification prevent unwanted reads when Kiwi sees a new app?",
        "Aim for fewer than 5% unwanted reads on unseen requests while preserving correct calls and permission pairs.",
        "Compare the original cascade, the guard and the guard trained with one app hidden at a time. "
        "Only development cases set thresholds. This test cannot replace the campaign champion."),
    "ask_architecture_ablation": _meta(
        "Architecture", "Compare text matching, a trained router and combinations of routing stages.",
        "Find the simplest design that preserves accurate, safe tool choices.",
        "Check whether a second stage improves exact matches enough to justify its extra calls."),
    "ask_semantic_router": _meta(
        "Semantic Router", "Can matching requests by meaning handle different ways of asking the same thing?",
        "Improve tool choices on reworded requests without increasing unintended actions.",
        "Compare clarification rates on the same reworded requests."),
    "calcium_eval_calibrate": _meta(
        "Calibration", "Measure how the assumed cell size affects the activity detected in a recording.",
        "Find active regions while keeping false detections low in quiet controls.",
        "Compare active counts and false detections at each radius before choosing a threshold."),
    "calcium_synthetic_cuda": _meta(
        "Synthetic", "Test how closely each denoiser recovers a known signal from simulated noise.",
        SIGNAL_GOAL, "Check recovered peak heights against the known signal before testing real recordings."),
    "calcium_p4_cuda": _meta(
        "Real P4", "Compare trained denoisers with simple filters on the same real recording.",
        SIGNAL_GOAL, "Inspect peak timing against Median4 on the same two-frame split."),
    "calcium_v2_bakeoff": _meta(
        "P4 V2", "Compare three trained denoisers, including DenoiseUNet, with two simple filters.",
        SIGNAL_GOAL, "Check whether the extra model preserves sharp peaks as well as the other two."),
    "calcium_context_sweep": _meta(
        "Context Sweep", "Does looking at more neighboring frames help distinguish activity from noise?",
        SIGNAL_GOAL, "Compare longer windows with the two-frame model on the same 16-frame split."),
    HELDOUT: _meta(
        "Held-out SUPPORT k8", "Fit SUPPORT on P4 and compare it with Mean4 and Median4 on unseen movies.",
        SIGNAL_GOAL, "Check whether all recordings improve without losing spike agreement or shifting peaks."),
    HELDOUT_ADAPT: _meta(
        "Held-out SUPPORT Adapt", "Compare normalized P4 transfer, training from scratch and brief P4 fine-tuning.",
        SIGNAL_GOAL, "Check which methods pass all four tests on every recording."),
    HELDOUT_HYBRID: _meta(
        "Held-out Hybrid Loss", "Can SUPPORT preserve spikes and signal strength while keeping quiet regions stable?",
        SIGNAL_GOAL, "Compare jump weighting, blended loss and pooled training against both filters on each recording."),
    "calcium_loss_sweep": _meta(
        "Loss Sweep", "Compare ways to penalize errors during training with the same frame window.",
        SIGNAL_GOAL, "Compare peak shifts across loss functions while holding the model fixed."),
    "calcium_support_deep_sweep": _meta(
        "SUPPORT Sweep", "Test how frame count and training penalties interact for the SUPPORT denoiser.",
        SIGNAL_GOAL, "Compare two and three neighboring frames with the same training penalty."),
}


def test_url(rid):
    family = family_for_recipe(rid)
    return f"/research/{TRACKS[family]}/{rid}" if family in TRACKS else None


def _attempt(row, card):
    """Record a run's highest primary metric separately from champion eligibility."""
    rid = row["recipe"]
    metric = RULES[family_for_recipe(rid)]["metric"]
    candidates = ("dev",) if rid in KIWI_SPLIT_RECIPES else card
    if rid == UNSEEN_GUARD:
        candidates = ("Guard dev",)
    if rid in HELDOUT_GROUPS:
        candidates = ()  # No single best score across recordings.
    score = max((dict(model=name, value=card[name][metric], metric=metric)
                 for name in candidates if metric in card.get(name, {})),
                key=lambda s: s["value"], default=None)
    timestamp = row.get("finished_at") or row.get("started_at") or row["created_at"]
    return dict(recipe=rid, run_id=row["id"], state=row["state"], when=_when(timestamp),
                campaign_id=row.get("campaign_id"), retry_of=row.get("retry_of"),
                fix_report_id=row.get("fix_report_id"),
                timestamp=timestamp, lab_url=f"/lab#run-{row['id']}", score=score)


def track_view(family, notebook, recent, selected=None):
    """Overlay live activity on the stored terminal attempts without saving a transient state."""
    payload = {"family": family, **FAMILY_META[family], "completed_count": 0, "failed_count": 0,
               "status_label": "No results yet", "status_tone": "info", "champions": [],
               **(notebook["payload"] if notebook else {})}
    active = [_attempt(r, {}) for r in recent if r["state"] in ("running", "queued")
              and family_for_recipe(r["recipe"]) == family]
    payload["attempts"] = active + payload.get("attempts", [])
    payload["tests"] = build_test_index(payload, selected=selected)
    payload["url"] = "/research/" + TRACKS[family]
    payload["notebook_url"] = payload["url"] + "/notebook"
    payload["download"] = payload["notebook_url"] + "/notebook.md"
    return payload


def build_test_index(payload, *, selected=None):
    """Ladder first, then other registered tests with evidence or a direct link."""
    family = payload["family"]
    attempts = payload.get("attempts", [])
    cards = []
    for rid in dict.fromkeys((*LADDERS[family], *RECIPES)):
        if family_for_recipe(rid) != family:
            continue
        runs = [r for r in attempts if r["recipe"] == rid]
        if not runs and rid not in LADDERS[family] and rid != selected:
            continue
        meta = RECIPE_META.get(rid) or _meta(
            RECIPES[rid]["label"].removeprefix("Run "), "Review the recorded Lab comparison.",
            "Compare the primary score with the matching baseline.", "Check the next run on the same inputs.")
        completed = [r for r in runs if r["state"] == "completed"]
        latest = runs[0] if runs else None
        state = latest["state"] if latest else "Not run"
        best = max((r["score"] for r in completed if r["score"]), key=lambda s: s["value"], default=None)
        cards.append(dict(**meta, recipe=rid, url=test_url(rid), status=state.capitalize(),
                          tone={"completed": "ok", "failed": "warn", "stopped": "warn"}.get(state, "info"),
                          completed_count=len(completed), failed_count=sum(r["state"] == "failed" for r in runs),
                          last_run=latest, best_score=best, latest_score=completed[0]["score"] if completed else None))
    return cards


def build_test_detail(payload, recipe_id):
    family = payload["family"]
    if family_for_recipe(recipe_id) != family:
        return None
    cards = payload.get("tests") or build_test_index(payload, selected=recipe_id)
    test = next((t for t in cards if t["recipe"] == recipe_id), None)
    if not test:
        return None
    comparison = next((c for c in payload.get("comparisons", []) if c["recipe"] == recipe_id), None)
    failures = [r for r in payload.get("failed_runs", []) if r["recipe"] == recipe_id]
    completed = [r for r in payload.get("attempts", []) if r["recipe"] == recipe_id and r["state"] == "completed"]
    score = test["latest_score"]
    takeaway = comparison.get("verdict") if comparison else None
    if score:
        if score["model"] == "dev":
            takeaway = (f"Tool and inputs matched in {score['value']:.1%} of development cases. "
                        "Only development cases count toward selection.")
        elif family == "ask":
            takeaway = f"{score['model']} matched the tool and inputs in {score['value']:.1%} of cases."
        else:
            takeaway = f"{score['model']} had the highest signal-to-noise gain ({_fmt_num(score['value'])})."
    latest_failure = next((r for r in failures if test["last_run"] and r["run_id"] == test["last_run"]["run_id"]), None)
    return dict(**test, comparison=comparison, charts=_build_charts(family, [comparison]) if comparison else [],
                interpretation=takeaway, previous_runs=completed[1:], failed_runs=failures,
                latest_failure=latest_failure)


def notebook_url(family):
    return f"/research/{TRACKS[family]}/notebook"


def notebook_slug(family: str) -> str:
    return f"lab-notebook-{family}"


def project_id_for_family(family: str) -> int | None:
    rule = RULES.get(family)
    return int(rule["project_id"]) if rule and rule.get("project_id") else None


def families_for_project(project_id: int) -> list[str]:
    return [family for family, rule in RULES.items() if int(rule.get("project_id") or 0) == int(project_id)]


def _when(timestamp) -> str:
    if timestamp is None:
        return ""
    local = datetime.fromtimestamp(float(timestamp), timezone(timedelta(hours=-7)))
    return local.strftime("%b %d, %Y · %I:%M %p AZ")


def _fmt_num(value) -> str:
    if type(value) not in (int, float):
        return "–"
    return f"{value:.4g}"


def _diagnose_failure(rid: str, note: str) -> str:
    """Return a concrete, non-speculative root-cause explanation for a failed Lab run."""
    low = (note or "").lower()
    if rid == "ask_gpu_bakeoff" and ("error" in low or "crashed" in low or not low):
        return (
            "Check the installed local model and server (default 127.0.0.1:11434/v1, qwen3:8b). "
            "The hybrid router can share this model when the specialist is offline."
        )
    if rid in ("ask_kiwi_cascade", UNSEEN_GUARD):
        return "Check for a completed local QLoRA Sweep with the same base model and cases, then check the Lab log."
    if rid in ("ask_hybrid_sweep", "ask_qlora_sweep") and ("set up" in low or "missing" in low):
        base = "QLoRA requires a local model folder in DIETER_KIWI_BASE. " if rid == "ask_qlora_sweep" else ""
        return (base + "Check DIETER_LAB_PYTHON and DIETER_KIWI_CASES if set. "
                "Leave the cases file unset to use built-in frozen splits.")
    if "time limit" in low or "timeout" in low:
        return "The supervised job exceeded its fixed recipe timeout and was terminated cleanly."
    if "checkpoint" in low or "mismatch" in low:
        return "Local recipe code, dataset, or recording fingerprint changed mid-run; resume was refused to protect comparability."
    if "set up" in low or "missing" in low:
        return "A required local Bertha input path or dependency for this recipe is not configured."
    if "gpu" in low and ("82" in low or "cool" in low):
        return "GPU temperature exceeded the 82 °C thermal safety ceiling."
    return "The supervised run exited with an error before producing a valid numeric scorecard."


def family_for_recipe(rid: str) -> str:
    spec = recipe(rid)
    return spec["family"] if spec else ""


def _parse_card(run_row: dict) -> dict:
    raw = run_row.get("scorecard") or ""
    if not raw:
        return {}
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return {}
    return clean_scorecard(data, run_row.get("recipe"))


def _step_index_in_campaign(campaign: dict, run_id: str, camp_runs: list[dict]) -> tuple[int, int]:
    steps = json.loads(campaign["steps_json"])
    total = len(steps)
    for idx, row in enumerate(camp_runs, 1):
        if row["id"] == run_id:
            return row.get("step_number") or idx, total
    return 0, total


def _build_charts(family: str, comparisons: list[dict]) -> list[dict]:
    """Build ui.bar_chart-compatible chart specs from completed comparison tables."""
    meta = FAMILY_META.get(family, {})
    chart_specs = meta.get("chart_metrics") or ()
    ordered = sorted(comparisons, key=lambda c: c.get("finished_at") or 0, reverse=True)
    charts = []
    for metric_key, chart_title, unit in chart_specs:
        chosen = None
        for comp in ordered:
            bars = []
            for row in comp["rows"]:
                val = row["metrics"].get(metric_key)
                if metric_key == "ask-R" and val is None:
                    val = row["metrics"].get("clarify_recall")
                if type(val) in (int, float):
                    bars.append({
                        "label": row["model"],
                        "value": round(float(val), 4),
                        "current": bool(row.get("is_champion")),
                    })
            if bars:
                chosen = (comp, bars)
                break
        if not chosen:
            continue
        comp, bars = chosen
        max_val = max((b["value"] for b in bars), default=0)
        if max_val <= 0:
            max_val = 1.0
        charts.append({
            "metric": metric_key,
            "title": f"{chart_title} — {comp['label']}",
            "unit": unit,
            "max_value": max_val,
            "bars": bars,
            "run_id": comp["run_id"],
            "recipe": comp["recipe"],
        })
    return charts


def _guardrail_failures(model, controls):
    reasons = []
    if any(model["dff_snr_gain"] <= c["dff_snr_gain"] for c in controls):
        reasons.append("no clear SNR gain over both")
    if any(model["abs_peak_shift"] > c["abs_peak_shift"] for c in controls):
        reasons.append("larger peak shift")
    if any(model["spike_correlation"] < c["spike_correlation"] for c in controls):
        reasons.append("lower spike correlation")
    if any(model["false_activity_rate"] > c["false_activity_rate"] for c in controls):
        reasons.append("more silent false activity")
    return reasons


def _heldout_comparison(card, rid):
    """Each model gets the same two controls from its own recording."""
    methods = HELDOUT_GROUPS[rid]
    arms = methods[:-2]
    count = len(card) // len(methods)
    rows = []
    wins = dict.fromkeys(arms, 0)
    for i in range(1, count + 1):
        controls = [card[f"R{i}-{name}"] for name in methods[-2:]]
        for arm in arms:
            model = card[f"R{i}-{arm}"]
            reasons = _guardrail_failures(model, controls)
            if not reasons:
                wins[arm] += 1
            label = f"Recording {i}"
            outcome = ", ".join(reasons) or "beats both"
            if len(arms) > 1:
                label += f" · {arm}"
                outcome = "Fail — " + outcome if reasons else "Pass"
            rows.append(dict(label=label, methods=[model, *controls], outcome=outcome))
    if len(arms) > 1:
        verdict = "Recordings passing all four checks against both filters: " + ", ".join(
            f"{arm} {wins[arm]} of {count}" for arm in arms) + "."
        order = "named model / Mean4 / Median4"
        if rid == HELDOUT_HYBRID:
            size = card["R1-PooledHybrid"].get("pool_recordings")
            if size is not None:
                sources = f"P4 plus {int(size)} extra recording{'s' if size != 1 else ''}" if size else "P4 alone"
                verdict += f" PooledHybrid used {sources} before fine-tuning."
    else:
        verdict = (f"SUPPORT k8 beat both Mean4 and Median4 on {wins['SUPPORT']} of {count} held-out recordings "
                   "with higher dF/F SNR gain and no worse peak shift, spike correlation or silent false activity.")
        order = " / ".join(methods)
    return dict(recordings=rows, method_order=order, verdict=verdict)


def _headline(family, champions, comparisons):
    """Keep selection separate from held-out observations and unlike split gaps."""
    results = [dict(text=c["verdict"], url=c["lab_url"]) for c in comparisons if c.get("verdict")]
    for ch in champions:
        label = RECIPE_META[ch["recipe"]]["short_title"]
        score = (f"{ch['score']:.1%} exact tool and input matches on development cases"
                 if family == "ask" else f"{ch['row']} · dF/F SNR gain {ch['score']:.4g} ({ch['window']})")
        results.append(dict(text=f"Best eligible · {label} · {score}", url=f"/lab#run-{ch['run']}"))
    if family == "ask":
        # Show held-out measurements alongside the eligible development winner.
        # Ties remain visible and never affect champion selection.
        blind = [(row["metrics"]["args"], comp) for comp in comparisons if comp["recipe"] in KIWI_SPLIT_RECIPES
                 for row in comp["rows"] if row["model"] == "blind" and "args" in row["metrics"]]
        if blind:
            high = max(value for value, _ in blind)
            for value, comp in blind:
                if value == high:
                    name = RECIPE_META[comp["recipe"]]["short_title"]
                    results.append(dict(text=f"Observed on blind cases · {name} · {value:.1%} exact tool and input matches",
                                        url=comp["lab_url"]))
    if results:
        return results
    for comp in comparisons:
        rid = comp["recipe"]
        metric = RULES[family]["metric"]
        candidates = [r for r in comp["rows"] if metric in r["metrics"]]
        if rid == UNSEEN_GUARD:
            candidates = [r for r in candidates if r["model"] == "Guard dev"]
        if rid in KIWI_SPLIT_RECIPES:
            candidates = sorted(candidates, key=lambda r: ("dev", "blind", "unseen").index(r["model"]))[:1]
        if candidates:
            top = max(candidates, key=lambda r: r["metrics"][metric])
            value = top["metrics"][metric]
            score = f"{value:.1%} exact tool and input matches" if family == "ask" else f"dF/F SNR gain {value:.4g}"
            scope = {"calcium_p4_cuda": "gap-2", "calcium_context_sweep": "gap-16"}.get(rid, "")
            label = "Reference" if rid == "ask_cpu_floor" else "Observed"
            name = RECIPE_META[rid]["short_title"]
            return [dict(text=f"{label} · {name} {scope} · {top['model']} · {score}", url=comp["lab_url"])]
    return []


def _interpret_and_recommend(family, comparisons, failed_runs):
    """Comparisons contain one latest completed card per recipe, newest first."""
    cards = {c["recipe"]: {r["model"]: r["metrics"] for r in c["rows"]} for c in comparisons}
    ladder = LADDERS[family]
    scored = {rid for rid, rows in cards.items() if any(
        RULES[family]["metric"] in m or (rid == "calcium_eval_calibrate" and "active_cells" in m)
        for m in rows.values())}
    lines = [f"{len(scored.intersection(ladder))} of {len(ladder)} main steps scored."]
    recs = []
    if family == "ask":
        if scored == {"ask_cpu_floor"}:
            lines.append("Only the lexical CPU baseline has scored so far.")
        for rid in ("ask_cpu_floor", "ask_gpu_bakeoff"):
            values = [f"{name} {m['args']:.1%}" for name, m in cards.get(rid, {}).items() if "args" in m]
            if values:
                lines.append(f"{RECIPE_META[rid]['short_title']} exact tool and input matches · " + ", ".join(values) + ".")
        hybrid, adapter, cascade = KIWI_SPLIT_RECIPES
        guard = cards.get(UNSEEN_GUARD, {})
        reads = [f"{arm} {guard[arm]['unwanted_read_rate']:.1%}"
                 for arm in ("Cascade unseen", "Guard unseen", "Masked unseen")
                 if "unwanted_read_rate" in guard.get(arm, {})]
        if reads:
            lines.append("Unwanted reads on the unfamiliar app · " + " vs ".join(reads) + ".")
        # Fixed labels only. Never accept arbitrary writer, path or prompt strings.
        writers = {1: "Codex", 2: "Qwen3-8B"}
        for rid, scores in cards.items():
            dev = scores.get("dev", {})
            if rid not in KIWI_SPLIT_RECIPES or dev.get("training_writer") not in writers:
                continue
            counts = [f"training {int(dev.get('training_cases', 0))} ({writers[dev['training_writer']]})"]
            for name in ("dev", "blind", "unseen"):
                row = scores.get(name, {})
                if row.get("case_writer") in writers:
                    source = writers[row["case_writer"]]
                    if row.get("local_questions"):
                        source += f" and {int(row['local_questions'])} local Ask questions"
                    counts.append(f"{name} {int(row.get('cases', 0))} ({source})")
            lines.append(f"{RECIPE_META[rid]['short_title']} requests by writer · " + ", ".join(counts) + ".")
        for split, label in (("dev", "Development"), ("blind", "Blind"), ("unseen", "Unseen")):
            matches = []
            for rid in KIWI_SPLIT_RECIPES:
                row = cards.get(rid, {}).get(split, {})
                if not row:
                    continue
                parts = []
                for key, name in (("args", "exact"), ("unwanted_read_rate", "unwanted reads"),
                                  ("unwanted_write_rate", "unwanted writes"), ("escalation_rate", "handoff")):
                    if key in row:
                        parts.append(f"{row[key]:.1%} {name}")
                ms = row.get("p50_ms", row.get("p50-ms"))
                if ms is not None:
                    parts.append(f"{ms / 1000:.3g} s median response")
                if parts:
                    matches.append(RECIPE_META[rid]["short_title"] + " " + ", ".join(parts))
            if matches:
                lines.append(f"{label} tool and input matches · " + " vs ".join(matches) + ".")
        if scored.intersection(KIWI_SPLIT_RECIPES):
            lines.append("Selection uses development cases. Blind and unseen scores measure transfer only.")
        if any(row.get("unwanted_read_rate", 0) > 0 for rows in cards.values() for row in rows.values()):
            recs.append("Reduce unwanted reads on permission checks and retest without increasing unwanted writes.")
        if {hybrid, adapter} <= scored and cascade not in scored:
            recs.append("Test Hybrid + QLoRA to see whether handing off uncertain requests cuts delays safely.")
        elif cascade in scored:
            recs.append("Check handoffs and delays on fresh requests with ambiguous permissions.")
    else:
        for rid, rows in cards.items():
            if rid in HELDOUT_GROUPS:
                lines.insert(0, _heldout_comparison(rows, rid)["verdict"])
                if rid in (HELDOUT_ADAPT, HELDOUT_HYBRID):
                    recs.append("Keep the final 30% separate from adaptation and model selection.")
                else:
                    recs.append("Keep these recordings separate from training and model selection.")
                continue
            if rid == "calcium_eval_calibrate":
                raw = rows.get("Raw", {})
                if "active_cells" in raw:
                    lines.append(f"Calibration flagged {raw['active_cells']:g} active tiles in the raw recording.")
                continue
            scope = {"calcium_context_sweep": "gap-16", "calcium_p4_cuda": "gap-2"}.get(rid, "")
            values = [(name, m) for name, m in rows.items() if "dff_snr_gain" in m]
            if values:
                high = max(m["dff_snr_gain"] for _, m in values)
                leaders = ", ".join(name for name, m in values if m["dff_snr_gain"] == high)
                lines.append(f"{RECIPE_META[rid]['short_title']} {scope} · highest observed dF/F SNR gain "
                             f"{high:.4g} ({leaders}). Check spike agreement, peak timing and quiet regions separately.")
        if scored and scored.isdisjoint(HELDOUT_GROUPS):
            recs.append("Check peak timing, spike agreement and false activity against matched controls on a held-out recording.")

    unresolved = {}
    for fail in failed_runs:
        if fail["recipe"] not in cards:
            unresolved[fail["recipe"]] = fail
    for fail in unresolved.values():
        recs.append(f"Before retrying {fail['label']}, check the failure log. {fail['diagnosis']}")
    missing = next((rid for rid in ladder if rid not in scored and rid not in unresolved), None)
    if missing and missing in RECIPE_META:
        recs.append(f"Run {RECIPE_META[missing]['short_title']} in Lab. {RECIPE_META[missing]['summary']}")
    if not recs:
        recs.append("Compare safety and response times on new requests before changing routing.")
    return lines, recs


def render_markdown(payload: dict) -> str:
    """Render a durable Markdown research notebook from structured notebook payload."""
    lines = [
        f"# {payload['title']}",
        "",
        f"- **Status:** {payload['status_label']}",
        f"- **Project:** P{payload['project_id']} · **Track:** {payload['family_title']}",
        f"- **Updated:** {payload['updated_when']}",
        f"- **Completed runs:** {payload['completed_count']} · **Failed runs:** {payload['failed_count']} · **Campaigns tracked:** {len(payload['history'])}",
        "",
    ]
    lines.extend([payload["description"], ""])
    for result in payload["results"]:
        lines.append(f"- [{result['text']}]({result['url']})")
    if payload["champions"]:
        lines.append("## Leading Results (Eligible Champions)")
        for ch in payload["champions"]:
            lines.append(
                f"- **{ch['window']}** — `{ch['recipe']}` · **{ch['row']}**: "
                f"`{ch['metric']} = {_fmt_num(ch['score'])}` (Lab run `{ch['run']}`)"
            )
        lines.append("")
    else:
        lines.extend([
            "## Leading Results",
            "- No eligible trained champion has passed all guardrails yet.",
            "",
        ])

    if payload["sources"]:
        lines.append("## Earlier work")
        for source in payload["sources"]:
            lines.append(f"- [{source['label']}]({source['url']})")
    lines.append("## Hypotheses")
    for item in payload["hypotheses"]:
        lines.append(f"- {item}")
    lines.append("")

    lines.append("## Methodology")
    for item in payload["methodology"]:
        lines.append(f"- {item}")
    lines.append("")

    lines.append("## Model Comparisons (Completed Runs Only)")
    if payload["comparisons"]:
        for comp in payload["comparisons"]:
            lines.append(f"### {comp['label']} (Lab run `{comp['run_id']}` · {comp['when']})")
            cols = comp["columns"]
            if comp.get("recordings"):
                lines.extend([comp["verdict"], "", "Values in each cell follow " + comp["method_order"] + ".", "",
                              "| Recording | " + " | ".join(col["label"] for col in cols) + " | Outcome |",
                              "| --- | " + " | ".join("---:" for _ in cols) + " | --- |"])
                for row in comp["recordings"]:
                    vals = [" / ".join(_fmt_num(m[col["key"]]) for m in row["methods"]) for col in cols]
                    lines.append(f"| {row['label']} | " + " | ".join(vals) + f" | {row['outcome']} |")
                lines.append("")
                continue
            lines.append("| Model | " + " | ".join(col["label"] for col in cols) + " |")
            lines.append("| --- | " + " | ".join("---:" for _ in cols) + " |")
            for row in comp["rows"]:
                mark = " ★" if row.get("is_champion") else ""
                vals = [_fmt_num(row["metrics"].get(col["key"])) for col in cols]
                lines.append(f"| {row['model']}{mark} | " + " | ".join(vals) + " |")
            lines.append("")
    else:
        lines.extend(["- No completed numeric comparisons recorded yet.", ""])

    if payload["charts"]:
        lines.append("## Visual Comparisons")
        for chart in payload["charts"]:
            summary_bits = ", ".join(f"{b['label']}={_fmt_num(b['value'])}{chart['unit']}" for b in chart["bars"])
            lines.append(f"- **{chart['title']}:** {summary_bits} (Lab run `{chart['run_id']}`)")
        lines.append("")

    lines.append("## Interpretation")
    for item in payload["interpretation"]:
        lines.append(f"- {item}")
    lines.append("")

    lines.append("## Limitations")
    for item in payload["limitations"]:
        lines.append(f"- {item}")
    lines.append("")

    lines.append("## Recommended Next Experiments")
    for idx, item in enumerate(payload["recommendations"], 1):
        lines.append(f"{idx}. {item}")
    lines.append("")

    lines.append("## Failed Runs & Root-Cause Analysis")
    if payload["failed_runs"]:
        for fail in payload["failed_runs"]:
            step_txt = f" (step {fail['step']}/{fail['total']})" if fail.get("step") else ""
            camp_txt = f" · campaign `{fail['campaign_id']}`" if fail.get("campaign_id") else ""
            lines.append(
                f"- **{fail['label']}**{step_txt} — Lab run `{fail['run_id']}`{camp_txt} ({fail['when']}): "
                f"**{fail['state'].upper()}** — {fail['note'] or 'No error note'}. "
                f"*Root cause:* {fail['diagnosis']}"
            )
    else:
        lines.append("- No failed runs recorded for this track.")
    lines.append("")

    lines.append("## Experiment History & Provenance")
    if payload["history"]:
        for entry in payload["history"]:
            lines.append(
                f"- **{entry['title']}** (`{entry['campaign_id']}` · {entry['when']}) — "
                f"{entry['outcome_label']} ({entry['completed_steps']} completed, {entry['failed_steps']} failed"
                + (f", {entry['stopped_steps']} stopped" if entry["stopped_steps"] else "")
                + f") · Runs: {', '.join(f'`{r}`' for r in entry['run_ids']) or 'none'}"
            )
    else:
        lines.append("- Standalone Lab runs recorded outside a campaign.")
    lines.append("")
    for attempt in payload["attempts"]:
        retry = f" · retry of {attempt['retry_of']}" if attempt.get("retry_of") else ""
        lines.append(f"- [{attempt['run_id']}]({attempt['lab_url']}) · {attempt['when']} · {attempt['state']}{retry}")
        lines.append(f"  - Private backup: {attempt['backup']} · Lookup: {attempt['lookup']}")
        if attempt.get("clip"):
            lines.append(f"  - {attempt['clip']}")
        evidence = attempt["trials"]
        lines.append(f"  - Recipe fingerprint: {attempt['version'] or 'unavailable'}")
        if evidence:
            lines.append(f"  - Source revision: {evidence['revision'] or 'unavailable'} · "
                         f"{evidence['count']} configurations · {evidence['status']}")
    if "snapshot" in payload:
        lines.extend(["## Saved snapshot (source runs missing, may be outdated)", "", payload["snapshot"]])
    return "\n".join(lines)


class LabNotebookStore:
    """Persistent, idempotent Research Notebooks built automatically from Deeter Lab runs."""

    def __init__(self, db, clock=time.time):
        self.db = db
        self.clock = clock
        self.lock = getattr(db, "_write_lock", LOCK)
        self._ready = False

    def _conn(self):
        with self.lock:
            conn = self.db.connect()
            if not self._ready:
                conn.execute(NOTEBOOK_SCHEMA)
                conn.execute(lab_sources.SCHEMA)
                conn.execute("""CREATE TABLE IF NOT EXISTS lab_artifact_links (
                    user_id INTEGER, artifact_id INTEGER, family TEXT, body_hash TEXT,
                    PRIMARY KEY(user_id, artifact_id))""")
                self.db._commit()
                self._ready = True
            return conn

    def _table_exists(self, conn, name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        return bool(row)

    def _link_project(self, conn, owner, payload):
        """Keep legacy bodies and user edits intact, even when a slug collides."""
        if not all(self._table_exists(conn, t) for t in ("projects", "project_artifacts")):
            return
        project, slug = payload["project_id"], payload["slug"]
        url = notebook_url(payload["family"])
        conn.execute(
            """INSERT INTO project_artifacts
               (project_id, action_id, title, slug, public_slug, artifact_type, content_markdown, status, is_public)
               SELECT id, NULL, ?, ?, '', 'research_notebook', ?, 'complete', 0 FROM projects
               WHERE id=? AND user_id=? ON CONFLICT(project_id, slug) DO NOTHING""",
            (payload["title"], slug, f"[Full notebook]({url})", project, owner))

    def artifact_link(self, owner, artifact_id, *, remember=False):
        """Recognize an unedited private mirror without ever replacing its original body."""
        with self.lock:
            conn = self._conn()
            row = conn.execute(
                """SELECT a.id,a.slug,a.project_id,a.content_markdown,n.family,n.content_markdown AS original,
                          l.body_hash FROM project_artifacts a JOIN projects p ON p.id=a.project_id
                   JOIN lab_notebooks n ON n.project_id=a.project_id AND n.user_id=p.user_id AND n.slug=a.slug
                   LEFT JOIN lab_artifact_links l ON l.user_id=p.user_id AND l.artifact_id=a.id AND l.family=n.family
                   WHERE p.user_id=? AND a.id=? AND a.artifact_type='research_notebook' AND a.is_public=0""",
                (owner, artifact_id)).fetchone()
            if (not row or row["family"] not in TRACKS or row["slug"] != notebook_slug(row["family"])
                    or row["project_id"] != project_id_for_family(row["family"])):
                return None
            body = row["content_markdown"] or ""
            digest = hashlib.sha256(body.encode()).hexdigest()
            url = notebook_url(row["family"])
            if body == f"[Full notebook]({url})" or digest == row["body_hash"]:
                return url
            if body and body == row["original"] and not row["body_hash"]:
                if remember:
                    conn.execute("INSERT OR IGNORE INTO lab_artifact_links VALUES(?,?,?,?)",
                                 (owner, artifact_id, row["family"], digest))
                return url
            return None

    def project_books(self, owner, project_id):
        with self.lock:
            conn = self._conn()
            if not conn.execute("SELECT 1 FROM projects WHERE id=? AND user_id=?", (project_id, owner)).fetchone():
                return []
            books = self.current_books(owner, families_for_project(project_id))
            if self._table_exists(conn, "project_artifacts"):
                links = {self.artifact_link(owner, row[0]): row[0] for row in conn.execute(
                    "SELECT id FROM project_artifacts WHERE project_id=? AND artifact_type='research_notebook'",
                    (project_id,))}
                for book in books:
                    if book["url"] in links:
                        book["artifact_id"] = links[book["url"]]
            return books

    def _missing(self, conn, owner, payload):
        row = conn.execute("SELECT payload_json, content_markdown FROM lab_notebooks "
                           "WHERE user_id=? AND family=? AND project_id=? AND slug=?",
                           (owner, payload["family"], payload["project_id"], payload["slug"])).fetchone()
        if row:
            former = json.loads(row["payload_json"])
            ids = former.get("synced_runs") or [a["run_id"] for a in former.get("attempts", [])]
            if set(ids) - set(payload["synced_runs"]) or (not ids and not payload["synced_runs"]):
                return row["content_markdown"]
        return None

    def current(self, owner, family, *, include_empty=False):
        """Read the owner's complete history without refreshing a persisted snapshot."""
        if not owner or family not in TRACKS:
            return None
        with self.lock:
            conn = self._conn()
            payload = self._build_family_payload(conn, owner, family)
            snapshot = self._missing(conn, owner, payload)
            if snapshot is not None:
                payload["snapshot"] = snapshot
                payload["status_label"] = "Incomplete Lab history · saved snapshot below"
                payload["status_tone"] = "warn"
            elif not include_empty and not payload["synced_runs"]:
                return None
            return dict(user_id=owner, payload=payload, url=notebook_url(family),
                        content_markdown=render_markdown(payload),
                        **{k: payload[k] for k in ("project_id", "family", "slug", "title", "status",
                                                  "status_label", "status_tone", "updated_when", "updated_at")})

    def source(self, owner, family, kind, ref):
        with self.lock:
            return lab_sources.destination(self._conn(), owner, family, kind, ref)

    def current_books(self, owner, families=None):
        return [book for family in (TRACKS if families is None else families)
                if (book := self.current(owner, family))]

    def _build_family_payload(self, conn, owner: int, family: str) -> dict | None:
        if family not in RULES:
            return None
        project_id = project_id_for_family(family)
        if not project_id:
            return None

        all_runs = [
            dict(r) for r in conn.execute(
                "SELECT * FROM lab_runs WHERE user_id=? AND state IN ('completed','failed','stopped') "
                "ORDER BY COALESCE(finished_at, started_at, created_at) ASC, rowid ASC",
                (owner,),
            ).fetchall()
            if family_for_recipe(r["recipe"]) == family
        ] if self._table_exists(conn, "lab_runs") else []

        campaigns_by_id = {}
        if self._table_exists(conn, "lab_campaigns"):
            for row in conn.execute(
                "SELECT * FROM lab_campaigns WHERE user_id=? ORDER BY created_at ASC, rowid ASC",
                (owner,),
            ).fetchall():
                campaigns_by_id[row["id"]] = dict(row)

        runs_by_campaign = {}
        for r in all_runs:
            if r.get("campaign_id") in campaigns_by_id:
                runs_by_campaign.setdefault(r["campaign_id"], []).append(r)

        # Compute champions across matched windows without mixing incomparable splits.
        window_champions = {}
        completed_runs = []
        failed_runs = []
        attempts = []
        has_backups = self._table_exists(conn, "lab_backup_status")
        has_trials = self._table_exists(conn, "lab_trial_sets")
        for r in all_runs:
            rid = r["recipe"]
            spec = recipe(rid) or {}
            card = _parse_card(r) if r["state"] == "completed" else {}
            if r["state"] in ("completed", "failed", "stopped"):
                attempt = _attempt(r, card)
                version = r.get("version") or ""
                attempt["version"] = version if lab_trials.DIGEST.fullmatch(version) else ""
                attempt["trials"] = lab_trials.for_run(conn, owner, r["id"]) if has_trials else None
                attempt["backup"] = lab_trials.backup_label(conn, owner, r["id"]) if has_backups else "Unverified"
                attempt["lookup"] = f"Dieter {TRACKS[family]} {r['id']}"
                if r.get("has_clip") and rid in lab_trials.CLIP_RECIPES:
                    attempt["lookup"] += " comparison.png"
                    attempt["clip"] = (
                        "Bertha saved comparison.png in the run’s output folder. Open it in a browser to watch "
                        "raw, the top trained model and Mean4 side by side on scored frames. The model has the "
                        "highest signal-to-noise gain or, if unavailable, the lowest mean squared error. "
                        "Real recordings have no ground truth. A smoother picture cannot prove "
                        "accuracy, so read the scores alongside the clip.")
                attempts.append(attempt)
            ts = r.get("finished_at") or r.get("started_at") or r.get("created_at")
            if r["state"] == "completed" and card:
                completed_runs.append((r, spec, card, ts))
                win = "gap16" if rid == "calcium_context_sweep" else "gap2" if rid == "calcium_p4_cuda" else "dev"
                best = champion(rid, r["id"], card, window_champions.get(win))
                if best:
                    window_champions[win] = best
            elif r["state"] == "failed":
                step_num = total_steps = 0
                cid = r.get("campaign_id") or ""
                if cid and cid in campaigns_by_id:
                    step_num, total_steps = _step_index_in_campaign(campaigns_by_id[cid], r["id"], runs_by_campaign[cid])
                failed_runs.append({
                    "run_id": r["id"],
                    "campaign_id": cid,
                    "recipe": rid,
                    "label": spec.get("label", rid).replace("Run ", "", 1),
                    "state": r["state"],
                    "step": step_num,
                    "total": total_steps,
                    "note": r["note"] if r.get("note") in (
                        "Bertha isn't set up for this run.", "Stopped at its time limit.",
                        "The run ended with an error.", "Checkpoint settings changed.") else "",
                    "diagnosis": _diagnose_failure(rid, r.get("note") or ""),
                    "when": _when(ts),
                    "finished_at": ts or 0,
                    "lab_url": f"/lab#run-{r['id']}",
                })

        # Keep latest completed run per recipe for clean side-by-side comparison tables,
        # while preserving every run in the experiment history.
        latest_by_recipe = {}
        for r, spec, card, ts in completed_runs:
            latest_by_recipe[r["recipe"]] = (r, spec, card, ts)

        family_def = FAMILY_BY_ID.get(family, {})
        fam_columns = list(family_def.get("columns") or ())
        champ_pairs = {(ch["run"], ch["row"]) for ch in window_champions.values()}

        chart_cards = []
        comparisons = []
        for r, spec, card, ts in reversed(completed_runs):
            rid = r["recipe"]
            chart_cards.append(dict(recipe=rid, finished_at=ts, run_id=r["id"],
                                    label=spec.get("label", rid).removeprefix("Run "),
                                    rows=[dict(model=name, metrics=metrics, is_champion=(r["id"], name) in champ_pairs)
                                          for name, metrics in card.items()]))
            if latest_by_recipe[rid][0]["id"] != r["id"]:
                continue
            # Include family columns present in card, plus any extra numeric metrics for sweeps.
            present_keys = set()
            for sec_metrics in card.values():
                present_keys.update(sec_metrics.keys())
            cols = [{"key": k, "label": label} for k, label in fam_columns if k in present_keys]
            for key in ("unwanted_write_rate", "unwanted_read_rate", "invalid", "clarify_recall",
                        "escalation_rate", "p50_ms", "p95_ms", "active_cells", "cells", "threshold",
                        "silent_regions", "shifted_rate", "radius", "clarify_precision"):
                if key in present_keys and not any(col["key"] == key for col in cols):
                    cols.append({"key": key, "label": key.replace("_", " ").capitalize()})
            if rid == UNSEEN_GUARD:
                cols = [dict(key=k, label=label) for k, label in (
                    ("unwanted_read_rate", "Unwanted reads"), ("unwanted_write_rate", "Unwanted writes"),
                    ("invalid", "Invalid"), ("args", "Exact inputs"), ("pair_accuracy", "Pair accuracy"),
                    ("escalation_rate", "Handoff rate"), ("p50_ms", "Median ms"), ("cases", "Cases"))
                        if k in present_keys]
            if not cols:
                extra_order = ("first", "args", "clarify_precision", "clarify_recall", "unwanted_write_rate", "p50_ms")
                cols = [{"key": k, "label": k.replace("_", " ")} for k in extra_order if k in present_keys]
            comparisons.append({
                "run_id": r["id"],
                "campaign_id": r.get("campaign_id") or "",
                "recipe": rid,
                "label": spec.get("label", rid).replace("Run ", "", 1),
                "when": _when(ts),
                "finished_at": ts or 0,
                "lab_url": f"/lab#run-{r['id']}",
                "columns": cols,
                "rows": chart_cards[-1]["rows"],
            })
            if rid in HELDOUT_GROUPS:
                comparisons[-1].update(_heldout_comparison(card, rid))

        # Build campaign history (newest first, deduplicated by campaign_id).
        history = []
        seen_campaigns = set()
        for cid, c_runs in sorted(
            runs_by_campaign.items(),
            key=lambda kv: (campaigns_by_id.get(kv[0], {}).get("updated_at") or 0),
            reverse=True,
        ):
            camp = campaigns_by_id.get(cid)
            if not camp or cid in seen_campaigns:
                continue
            seen_campaigns.add(cid)
            # Keep every attempt in the evidence, but count the final outcome of each step once.
            retried = {r.get("retry_of") for r in c_runs}
            outcomes = Counter(r["state"] for r in c_runs if r["id"] not in retried)
            done_n, fail_n, stop_n = outcomes["completed"], outcomes["failed"], outcomes["stopped"]
            if fail_n and done_n == 0:
                outcome = "Failed"
                tone = "warn"
            elif fail_n:
                outcome = "Partial (with failures)"
                tone = "warn"
            elif camp["state"] == "completed" and done_n > 0:
                outcome = "Completed"
                tone = "ok"
            elif camp["state"] == "stopped":
                outcome = "Stopped"
                tone = "warn"
            else:
                outcome = camp["state"].capitalize()
                tone = "info"
            history.append({
                "campaign_id": cid,
                "campaign_key": camp["campaign_key"],
                "title": camp.get("title") or camp["campaign_key"],
                "state": camp["state"],
                "outcome_label": outcome,
                "tone": tone,
                "completed_steps": done_n,
                "failed_steps": fail_n,
                "stopped_steps": stop_n,
                "run_ids": [r["id"] for r in c_runs],
                "runs": [
                    {
                        "id": r["id"],
                        "recipe": r["recipe"],
                        "label": (recipe(r["recipe"]) or {}).get("label", r["recipe"]).replace("Run ", "", 1),
                        "state": r["state"],
                        "lab_url": f"/lab#run-{r['id']}",
                    }
                    for r in c_runs
                ],
                "when": _when(camp.get("updated_at") or camp.get("created_at")),
                "lab_url": f"/lab#campaign-{cid}",
            })

        # Also record standalone runs (not tied to a campaign) in history.
        standalone = [r for r in reversed(all_runs) if r.get("campaign_id") not in campaigns_by_id]
        for r in standalone:
            spec = recipe(r["recipe"]) or {}
            history.append({
                "campaign_id": r.get("campaign_id") or f"standalone-{r['id']}",
                "campaign_key": r["recipe"],
                "title": spec.get("label", r["recipe"]),
                "state": r["state"],
                "outcome_label": "Completed" if r["state"] == "completed" else r["state"].capitalize(),
                "tone": "ok" if r["state"] == "completed" else "warn",
                "completed_steps": 1 if r["state"] == "completed" else 0,
                "failed_steps": 1 if r["state"] == "failed" else 0,
                "stopped_steps": 1 if r["state"] == "stopped" else 0,
                "run_ids": [r["id"]],
                "runs": [{
                    "id": r["id"],
                    "recipe": r["recipe"],
                    "label": spec.get("label", r["recipe"]).replace("Run ", "", 1),
                    "state": r["state"],
                    "lab_url": f"/lab#run-{r['id']}",
                }],
                "when": _when(r.get("finished_at") or r.get("created_at")),
                "lab_url": f"/lab#run-{r['id']}",
            })

        champions = list(window_champions.values())
        latest_failed = any(f["recipe"] not in latest_by_recipe for f in failed_runs)
        if champions and not latest_failed:
            status = "verified"
        elif latest_failed and not champions:
            status = "failed"
        elif latest_failed:
            status = "partial"
        else:
            status = "reference_only"

        status_label, status_tone = STATUS_LABELS[status]
        meta = FAMILY_META.get(family, {
            "title": f"{family.title()} Research Notebook",
            "short_title": family.title(),
            "hypotheses": [f"Evaluate fixed Lab recipes for the {family} family."],
            "methodology": ["Fixed allowlisted Lab recipes executed on Bertha; numeric scorecards only."],
            "limitations": ["Interpret results within the tested dataset and split bounds."],
        })
        charts = _build_charts(family, chart_cards)
        methodology = list(meta["methodology"])
        if UNSEEN_GUARD in latest_by_recipe:
            methodology.append("Kiwi Unseen Guard compares raw cascade proposals with the calls left after checking "
                               "permission, argument types and how closely the request matches the tool. Rejected "
                               "proposals count as clarifications. Masked adds training requests with the target "
                               "app removed from the catalog. Thresholds use development cases only. Check exact "
                               "matches and permission pairs alongside unwanted reads to spot excessive clarification.")
        if HELDOUT in latest_by_recipe:
            methodology.append("Held-out check uses the P4 context sweep fit at k=8 and a 16-frame gap. "
                               "Each unseen movie supplies regions from the first 70% and scores from the last 30%. "
                               "No held-out movie trains or selects the model.")
        if HELDOUT_ADAPT in latest_by_recipe:
            methodology.append("SUPPORT Adapt uses k=8 and Anscombe L1. Each recording supplies its own "
                               "99.5th percentile scale and regions from the first 70%. ZeroShotAnscombe uses "
                               "P4 weights unchanged. SelfSupTarget trains from scratch. P4Finetune starts from "
                               "P4 for three epochs at one tenth the learning rate. A 16-frame gap separates "
                               "training from scoring on the final 30% in original units. Passing requires higher "
                               "dF/F SNR and no worse peak shift, spike correlation or silent false activity "
                               "against both filters. These scores never change campaign winners.")
        if HELDOUT_HYBRID in latest_by_recipe:
            methodology.append("Held-out Hybrid Loss uses eight neighbors on each side. JumpL1Target emphasizes "
                               "abrupt changes. HybridLossTarget blends raw L1 with jump-weighted Anscombe L1, "
                               "capping the boost at 3×. PooledHybrid starts from P4 and any separate pool movies, "
                               "then fine-tunes on each target for three epochs at one tenth the learning rate. "
                               "Only the first 70% supplies training, scale and regions. A 16-frame gap precedes "
                               "scoring on the final 30%. Passing requires higher dF/F SNR and no worse peak shift, "
                               "spike correlation or silent false activity against both filters. The clip shows "
                               "the highest SNR model on the first recording. Campaign winners stay unchanged.")
        interpretation, recommendations = _interpret_and_recommend(
            family, comparisons, failed_runs
        )
        now = max((a["timestamp"] for a in attempts), default=None)
        if not attempts:
            status, status_label, status_tone = "empty", "No results yet", "info"
        elif not completed_runs and not failed_runs:
            status, status_label, status_tone = "unscored", "No scores yet", "info"
        elif not champions and not latest_failed and any(c["recipe"] != "ask_cpu_floor" for c in comparisons):
            status, status_label, status_tone = "observed", "Scores recorded · no eligible champion", "info"
        failed_runs.reverse()  # Same timestamp and rowid order as attempts, newest first.
        return {
            "family": family,
            "family_title": family_def.get("title") or meta["short_title"],
            "project_id": project_id,
            "slug": notebook_slug(family),
            "title": meta["title"],
            "short_title": meta["short_title"],
            "status": status,
            "status_label": status_label,
            "status_tone": status_tone,
            "updated_at": now,
            "updated_when": _when(now),
            "completed_count": len(completed_runs),
            "failed_count": len(failed_runs),
            "champions": champions,
            "hypotheses": list(meta["hypotheses"]),
            "methodology": methodology,
            "comparisons": comparisons,
            "sources": list(lab_sources.links(conn, owner, family, TRACKS[family])),
            "description": meta["description"],
            "results": _headline(family, champions, comparisons),
            "charts": charts,
            "interpretation": interpretation,
            "limitations": list(meta["limitations"]),
            "recommendations": recommendations,
            "failed_runs": failed_runs,
            "history": history,
            "attempts": attempts[::-1],
            "synced_campaigns": sorted(seen_campaigns),
            "synced_runs": [r["id"] for r in all_runs if r["state"] in ("completed", "failed", "stopped")],
        }

    def sync_family(self, owner: int, family: str) -> dict | None:
        """Create or update the canonical Research Notebook for (owner, family). Idempotent."""
        with self.lock:
            conn = self._conn()
            payload = self._build_family_payload(conn, owner, family)
            if not payload or not payload["synced_runs"]:
                return None
            if self._missing(conn, owner, payload) is not None:
                return self.current(owner, family)
            if self._table_exists(conn, "projects") and self._table_exists(conn, "project_artifacts"):
                previous = conn.execute("SELECT id FROM project_artifacts WHERE project_id=? AND slug=?",
                                        (payload["project_id"], payload["slug"])).fetchone()
                if previous:
                    self.artifact_link(owner, previous[0], remember=True)
            markdown = render_markdown(payload)
            now = self.clock()
            conn.execute(
                """INSERT INTO lab_notebooks
                    (user_id, project_id, family, slug, title, status, payload_json, content_markdown, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(user_id, project_id, slug) DO UPDATE SET
                    title = excluded.title,
                    status = excluded.status,
                    payload_json = excluded.payload_json,
                    content_markdown = excluded.content_markdown,
                    updated_at = excluded.updated_at""",
                (
                    owner, payload["project_id"], family, payload["slug"], payload["title"],
                    payload["status"], json.dumps(payload), markdown, now, now,
                ),
            )
            lab_sources.index(conn, owner, family)
            self._link_project(conn, owner, payload)
            self.db._commit()
            return self.get(owner, payload["project_id"], payload["slug"])

    def sync_campaign(self, owner: int, campaign_id: str) -> list[dict]:
        """Update the Research Notebook(s) affected by one campaign (supports dual-track)."""
        with self.lock:
            conn = self._conn()
            if not self._table_exists(conn, "lab_campaigns"):
                return []
            row = conn.execute(
                "SELECT * FROM lab_campaigns WHERE user_id=? AND id=?", (owner, campaign_id)
            ).fetchone()
            if not row:
                return []
            steps = json.loads(row["steps_json"])
            families = []
            for rid in steps:
                fam = family_for_recipe(rid)
                if fam and fam not in families:
                    families.append(fam)
        updated = []
        for fam in families:
            nb = self.sync_family(owner, fam)
            if nb:
                updated.append(nb)
        return updated

    def sync_all(self, owner: int, *, families=None) -> list[dict]:
        """Backfill or refresh notebooks for all families with recorded Lab runs. Idempotent."""
        target = list(families) if families else list(RULES.keys())
        out = []
        for fam in target:
            nb = self.sync_family(owner, fam)
            if nb:
                out.append(nb)
        return out

    def needs_sync(self, owner: int, *, families=None) -> list[str]:
        """Return families that have terminal Lab runs not yet reflected in lab_notebooks."""
        with self.lock:
            conn = self._conn()
            if not self._table_exists(conn, "lab_runs"):
                return []
            target = list(families) if families else list(RULES.keys())
            existing = {
                r["family"]: set(payload.get("synced_runs") or ())
                for r in conn.execute(
                    "SELECT family, payload_json FROM lab_notebooks WHERE user_id=?", (owner,)
                ).fetchall()
                if "attempts" in (payload := json.loads(r["payload_json"]))
            }
            missing = []
            for fam in target:
                run_ids = {
                    r["id"]
                    for r in conn.execute(
                        "SELECT id, recipe FROM lab_runs WHERE user_id=? AND state IN ('completed','failed','stopped')",
                        (owner,),
                    ).fetchall()
                    if family_for_recipe(r["recipe"]) == fam
                }
                if run_ids and not run_ids.issubset(existing.get(fam, set())):
                    missing.append(fam)
            return missing

    def ensure_synced(self, owner: int, *, families=None) -> list[dict]:
        """Lazily backfill any unsynced completed/failed runs without redundant writes."""
        stale = self.needs_sync(owner, families=families)
        if not stale:
            return []
        return self.sync_all(owner, families=stale)

    def _hydrate(self, row) -> dict:
        data = dict(row)
        payload = json.loads(data.pop("payload_json"))
        data["payload"] = payload
        data["status_label"] = payload.get("status_label", data["status"])
        data["status_tone"] = payload.get("status_tone", "info")
        data["updated_when"] = payload.get("updated_when") or _when(data.get("updated_at"))
        data["url"] = notebook_url(data["family"])
        return data

    def list_for_user(self, owner: int) -> list[dict]:
        with self.lock:
            rows = self._conn().execute(
                "SELECT * FROM lab_notebooks WHERE user_id=? ORDER BY updated_at DESC, id DESC",
                (owner,),
            ).fetchall()
            return [self._hydrate(r) for r in rows]

    def list_for_project(self, owner: int, project_id: int) -> list[dict]:
        with self.lock:
            rows = self._conn().execute(
                "SELECT * FROM lab_notebooks WHERE user_id=? AND project_id=? ORDER BY updated_at DESC, id DESC",
                (owner, int(project_id)),
            ).fetchall()
            return [self._hydrate(r) for r in rows]

    def get(self, owner: int, project_id: int, slug: str) -> dict | None:
        with self.lock:
            row = self._conn().execute(
                "SELECT * FROM lab_notebooks WHERE user_id=? AND project_id=? AND slug=?",
                (owner, int(project_id), slug),
            ).fetchone()
            return self._hydrate(row) if row else None
