"""Numeric Lab exports and conservative comparisons within a campaign."""
import math

from .lab_recipes import RECIPES, RULES

TRAINED = ("SUPPORT", "ConvAttn", "DenoiseUNet")
CONTEXT = tuple(f"k{k}-default-{model}" for k in (2, 4, 8, 16) for model in TRAINED[:2])
LOSS = {f"k2-{loss}-{model}" for loss in ("mse", "l1", "jump_l1", "anscombe_l1") for model in TRAINED}
ABLATION = ("text_tfidf", "text_bm25_char", "trained_fast_router", "cascade_10", "cascade_20", "kiwi_only", "kiwi_topk")
SECTIONS = {"baseline", "a", "b", "dev", "blind", "unseen", "Raw", "Mean4", "Median4",
            *TRAINED, *CONTEXT, *LOSS, *ABLATION}
METRICS = set("""first top3 args ask-P ask-R escalate invalid p50-ms p95-ms clarify_precision clarify_recall
    unwanted_write_rate unwanted_read_rate escalation_rate cases server_calls pair_accuracy p50_ms p95_ms
    server_p50_ms server_p95_ms mse psnr dff_snr_gain abs_peak_shift amplitude_ratio trace_correlation
    spike_correlation false_activity_rate radius threshold active_cells cells silent_regions active_rate
    shifted_rate""".split())


def sections(rid):
    if rid in ("ask_hybrid_sweep", "ask_qlora_sweep"):
        return ("dev", "blind", "unseen")
    if rid == "ask_architecture_ablation":
        return ABLATION
    if rid == "calcium_context_sweep":
        return CONTEXT
    if rid == "calcium_loss_sweep":
        return LOSS
    if rid == "calcium_eval_calibrate":
        return ("Mean4", "Median4", "Raw")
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
            if row:
                result[name] = row
    return result


def champion(recipe_id, run_id, card, incumbent):
    """Only compare trained rows on the same evaluation. Never tune against blind results."""
    family = RECIPES[recipe_id]["family"]
    rule = RULES[family]
    metric = rule["metric"]
    if recipe_id in ("ask_hybrid_sweep", "ask_qlora_sweep"):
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


def summary(index, total, rid, state, card):
    metric = RULES[RECIPES[rid]["family"]]["metric"]
    values = [f"{name} {metric}={row[metric]:.5g}" for name, row in card.items() if metric in row]
    return " · ".join([f"Lab {index + 1}/{total} {rid} {state}", *values])
