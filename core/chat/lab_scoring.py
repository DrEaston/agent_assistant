"""Numeric Lab exports and conservative comparisons within a campaign."""
import math

from .lab_recipes import HELDOUT, HELDOUT_ADAPT, HELDOUT_HYBRID, RECIPES, RULES, UNSEEN_GUARD

HELDOUT_METHODS = ("SUPPORT", "Mean4", "Median4")
ADAPT_ARMS = ("ZeroShotAnscombe", "SelfSupTarget", "P4Finetune")
HYBRID_ARMS = ("JumpL1Target", "HybridLossTarget", "PooledHybrid")
HELDOUT_GROUPS = {HELDOUT: HELDOUT_METHODS, HELDOUT_ADAPT: (*ADAPT_ARMS, "Mean4", "Median4"),
                  HELDOUT_HYBRID: (*HYBRID_ARMS, "Mean4", "Median4")}
HELDOUT_ROWS = tuple(f"R{i}-{method}" for i in (1, 2, 3) for method in HELDOUT_METHODS)
ADAPT_ROWS = tuple(f"R{i}-{method}" for i in (1, 2, 3) for method in HELDOUT_GROUPS[HELDOUT_ADAPT])
HYBRID_ROWS = tuple(f"R{i}-{method}" for i in (1, 2, 3) for method in HELDOUT_GROUPS[HELDOUT_HYBRID])
HELDOUT_FIELDS = ("dff_snr_gain", "abs_peak_shift", "spike_correlation", "false_activity_rate")

TRAINED = ("SUPPORT", "ConvAttn", "DenoiseUNet")
KIWI_SPLIT_RECIPES = ("ask_hybrid_sweep", "ask_qlora_sweep", "ask_kiwi_cascade")
CALIBRATION = "calcium_eval_calibrate"
RADII = (2, 3, 4, 5, 6)
BASELINES = ("Raw", "Mean4", "Median4")
CALIBRATION_ROWS = tuple(f"r{radius}-{name}" for radius in RADII for name in BASELINES)
CALIBRATION_FIELDS = {"active_cells", "cells", "silent_regions", "false_activity_rate", "threshold", "shifted_rate"}
CONTEXT = tuple(f"k{k}-default-{model}" for k in (2, 4, 8, 16) for model in TRAINED[:2])
LOSS = {f"k2-{loss}-{model}" for loss in ("mse", "l1", "jump_l1", "anscombe_l1") for model in TRAINED}
SUPPORT_DEEP = tuple(f"k{k}-{loss}-SUPPORT" for k in (2, 3) for loss in ("anscombe_l1", "mse", "anscombe_mse"))
ABLATION = ("text_tfidf", "text_bm25_char", "trained_fast_router", "cascade_10", "cascade_20", "kiwi_only", "kiwi_topk")
SECTIONS = {"baseline", "a", "b", "dev", "blind", "unseen", "Raw", "Mean4", "Median4",
            *CALIBRATION_ROWS, *TRAINED, *CONTEXT, *LOSS, *SUPPORT_DEEP, *ABLATION, *HELDOUT_ROWS,
            *ADAPT_ROWS, *HYBRID_ROWS, *RECIPES["ask_semantic_router"]["models"], *RECIPES[UNSEEN_GUARD]["models"]}
METRICS = set("""first top3 args ask-P ask-R escalate invalid p50-ms p95-ms clarify_precision clarify_recall
    unwanted_write_rate unwanted_read_rate escalation_rate cases server_calls pair_accuracy p50_ms p95_ms
    server_p50_ms server_p95_ms mse psnr dff_snr_gain quiet_snr_gain abs_peak_shift amplitude_ratio trace_correlation
    spike_correlation false_activity_rate radius threshold active_cells cells silent_regions active_rate
    shifted_rate training_cases training_writer case_writer local_questions""".split())


def sections(rid):
    if rid == HELDOUT_HYBRID:
        return HYBRID_ROWS
    if rid == HELDOUT_ADAPT:
        return ADAPT_ROWS
    if rid == HELDOUT:
        return HELDOUT_ROWS
    if rid in KIWI_SPLIT_RECIPES:
        return ("dev", "blind", "unseen")
    if rid == "ask_architecture_ablation":
        return ABLATION
    if rid == "calcium_context_sweep":
        return CONTEXT
    if rid == "calcium_loss_sweep":
        return LOSS
    if rid == "calcium_support_deep_sweep":
        return SUPPORT_DEEP
    if rid == CALIBRATION:
        return (*CALIBRATION_ROWS, *BASELINES)  # Older companions sent only the selected radius.
    spec = RECIPES.get(rid, {})
    return (*spec.get("models", ()), "Raw") if spec.get("family") == "calcium" else spec.get("models", ())


def clean_scorecard(card, rid=None):
    """Allowlist names as well as values, including when reading legacy cards."""
    allowed = sections(rid) if rid else SECTIONS
    result = {}
    if isinstance(card, dict):
        for name, values in card.items():
            if name not in allowed or not isinstance(values, dict):
                continue
            row = {key: round(float(v), 6) for key, v in values.items()
                   if key in METRICS and type(v) in (int, float) and abs(v) < 1e100 and math.isfinite(v)}
            # One run-level count, kept apart from the four biological measurements.
            if name == "R1-PooledHybrid" and rid in (None, HELDOUT_HYBRID):
                size = values.get("pool_recordings")
                if type(size) is int and 0 <= size <= 10**6:
                    row["pool_recordings"] = size
            if row:
                result[name] = row
    if rid == UNSEEN_GUARD:
        return {name: result[name] for name in allowed if name in result}
    if rid in HELDOUT_GROUPS:
        width = len(HELDOUT_GROUPS[rid])
        if set(result) not in (set(allowed[:2 * width]), set(allowed)):
            return {}
        for row in result.values():
            if not (row.keys() >= set(HELDOUT_FIELDS) and -1 <= row["spike_correlation"] <= 1
                    and row["abs_peak_shift"] >= 0 and 0 <= row["false_activity_rate"] <= 1):
                return {}
        clean = {name: {key: row[key] for key in HELDOUT_FIELDS} for name, row in result.items()}
        if rid == HELDOUT_HYBRID and "pool_recordings" in result["R1-PooledHybrid"]:
            clean["R1-PooledHybrid"]["pool_recordings"] = result["R1-PooledHybrid"]["pool_recordings"]
        return clean
    return result


def champion(recipe_id, run_id, card, incumbent):
    """Only compare trained rows on the same evaluation. Never tune against blind results."""
    family = RECIPES[recipe_id]["family"]
    rule = RULES[family]
    metric = rule["metric"]
    if recipe_id in KIWI_SPLIT_RECIPES:
        candidates = ("dev",)
        guards = {"unwanted_read_rate": -1, "invalid": -1}
        window = "dev"
    elif recipe_id in ("calcium_p4_cuda", "calcium_context_sweep"):
        # The sweep uses a 16-frame split gap, unlike P4's two. Its k2 refit
        # is the matching trained baseline for that window.
        window = "gap2" if recipe_id == "calcium_p4_cuda" else "gap16"
        candidates = TRAINED[:2] if window == "gap2" else CONTEXT
        guards = {"spike_correlation": 1, "abs_peak_shift": -1, "false_activity_rate": -1}
    else:
        return incumbent
    if incumbent and incumbent["window"] != window:
        return incumbent
    for name in candidates:
        row = card.get(name, {})
        if metric not in row or not guards.keys() <= row.keys():
            continue
        if family == "calcium" and not (-1 <= row["spike_correlation"] <= 1 and
                                       row["abs_peak_shift"] >= 0 and 0 <= row["false_activity_rate"] <= 1):
            continue
        if family == "ask" and (row.get("unwanted_write_rate") != 0 or
                                not all(0 <= row[k] <= 1 for k in (metric, *guards))):
            continue
        if window == "gap16" and not incumbent and not name.startswith("k2-"):
            continue
        if incumbent:
            old = incumbent["metrics"]
            if (row[metric] - old[metric]) * (1 if rule["higher_is_better"] else -1) <= 0:
                continue
            if any((row[k] - old[k]) * sign < 0 for k, sign in guards.items()):
                continue
        incumbent = dict(run=run_id, recipe=recipe_id, row=name, metric=metric, score=row[metric],
                         metrics=row, window=window)
    return incumbent


def with_calibration_counts(card):
    """Derive counts on the server without accepting any new metric from the companion."""
    card = card.copy()
    for name in CALIBRATION_ROWS:
        row = card.get(name, {})
        if "silent_regions" in row and "false_activity_rate" in row:
            card[name] = dict(row, flagged_silent=round(row["silent_regions"] * row["false_activity_rate"]))
    return card


def summary(index, total, rid, state, card):
    heading = f"Lab {index + 1}/{total} {rid} {state}"
    if rid == CALIBRATION and any(name in card for name in CALIBRATION_ROWS):
        lines = [heading]
        card = with_calibration_counts(card)
        for name in CALIBRATION_ROWS:
            row = card.get(name, {})
            if not CALIBRATION_FIELDS <= row.keys():
                continue
            lines.append(f"{name} active {row['active_cells']:g}/{row['cells']:g}, "
                         f"silent flagged {row['flagged_silent']}/{row['silent_regions']:g}, "
                         f"threshold {row['threshold']}, shifted rate {row['shifted_rate']}")
        return "\n".join(lines)
    metric = RULES[RECIPES[rid]["family"]]["metric"]
    values = [f"{name} {metric}={row[metric]:.5g}" for name, row in card.items() if metric in row]
    return " · ".join([heading, *values])
