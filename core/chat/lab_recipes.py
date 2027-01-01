"""Studio #421: the only things /lab can ever start on Bertha.

A recipe is a fixed id mapped to a fixed argument list. Nothing from a web form is ever put into a command: the
page sends a recipe id and nothing else. Placeholders in braces are filled in by Bertha's own companion from its own
environment (never from the website), so a local recording path stays on that computer.
"""

import hashlib
import json
import os
from pathlib import Path

PLACEHOLDERS = ("{PY}", "{OUT}", "{P4_MOVIE}", "{HELDOUT_DIR}", "{CASES}", "{BASE}")
HELDOUT = "calcium_heldout_k8"
HELDOUT_ADAPT = "calcium_heldout_adapt"
HELDOUT_HYBRID = "calcium_heldout_hybrid_loss"
UNSEEN_GUARD = "ask_unseen_guard"
MAX_VRAM_GB = "20"

FAMILIES = (
    {"id": "ask", "title": "Ask Deeter / Kiwi routers",
     "about": "Picks the right Deeter tool for a request. Compares a constrained GPU router, a fast router plus a "
              "small trained specialist, and a plain baseline.",
     "choices": (("Choice A", "Constrained GPU LLM router", ("a",)),
                 ("Choice B", "Two-stage fast router + QLoRA specialist", ("b",)),
                 ("Baseline", "Keyword router", ("baseline",))),
     "columns": (("first", "Exact"), ("top3", "Top-3"), ("args", "Args"), ("ask-P", "Clarify P"),
                 ("ask-R", "Clarify R"), ("p50-ms", "Latency ms"))},
    {"id": "calcium", "title": "Calcium imaging denoisers",
     "about": "Cleans noisy calcium movies. Compares a 3D blind-spot U-Net, a spatiotemporal conv-attention net, "
              "and simple Mean4 / Median4 baselines.",
     "choices": (("Choice A", "SUPPORT 3D blind-spot U-Net", ("SUPPORT",)),
                 ("Choice B", "Spatiotemporal conv-attention", ("ConvAttn",)),
                 ("Baselines", "Mean4 and Median4", ("Mean4", "Median4"))),
     "columns": (("mse", "MSE"), ("psnr", "PSNR"), ("dff_snr_gain", "dF/F SNR"), ("abs_peak_shift", "Peak shift"),
                 ("amplitude_ratio", "Amplitude"), ("spike_correlation", "AR(1) spike corr"),
                 ("false_activity_rate", "Silent false activity"))},
)

RECIPES = {
    "ask_cpu_floor": {
        "models": ("baseline",),
        "family": "ask", "label": "Run CPU Floor Check", "gpu": False, "timeout": 600,
        "argv": ("{PY}", "-m", "scripts.ask_deeter_bakeoff.run_bakeoff", "--models", "baseline", "--out", "{OUT}"),
    },
    "ask_gpu_bakeoff": {
        "models": ("baseline", "a", "b"),
        "family": "ask", "label": "Run Local GPU Bake-Off", "gpu": True, "timeout": 3600,
        "argv": ("{PY}", "-m", "scripts.ask_deeter_bakeoff.run_bakeoff", "--manage-servers", "--out", "{OUT}"),
    },
    "calcium_synthetic_cuda": {
        "models": ("SUPPORT", "ConvAttn", "Mean4", "Median4"),
        "family": "calcium", "label": "Run Synthetic Bake-Off (CUDA)", "gpu": True, "timeout": 5400,
        "argv": ("{PY}", "-m", "scripts.calcium_bakeoff.run_bakeoff", "--synthetic", "--device", "cuda",
                 "--max-vram-gb", MAX_VRAM_GB, "--out", "{OUT}"),
    },
    "calcium_p4_cuda": {
        "models": ("SUPPORT", "ConvAttn", "Mean4", "Median4"),
        "family": "calcium", "label": "Run P4 Recording Bake-Off (CUDA)", "gpu": True, "timeout": 10800,
        "argv": ("{PY}", "-m", "scripts.calcium_bakeoff.run_bakeoff", "--movie", "{P4_MOVIE}", "--device", "cuda",
                 "--max-vram-gb", MAX_VRAM_GB, "--out", "{OUT}"),
    },
    "calcium_v2_bakeoff": {
        "models": ("SUPPORT", "ConvAttn", "DenoiseUNet", "Mean4", "Median4"),
        "family": "calcium", "label": "Run P4 V2 Bake-Off (CUDA)", "gpu": True, "timeout": 43200,
        "argv": ("{PY}", "-m", "scripts.calcium_bakeoff.run_bakeoff", "--movie", "{P4_MOVIE}", "--device", "cuda",
                 "--max-vram-gb", MAX_VRAM_GB, "--preset", "v2_bakeoff", "--out", "{OUT}"),
    },
    "ask_hybrid_sweep": {
        "models": (), "family": "ask", "label": "Run Hybrid Sweep", "gpu": False, "timeout": 3600,
        "argv": ("{PY}", "-m", "scripts.ask_deeter_bakeoff.sweep_hybrid", "--cases", "{CASES}", "--out", "{OUT}"),
    },
    "ask_qlora_sweep": {
        "models": (), "family": "ask", "label": "Run QLoRA Sweep", "gpu": True, "timeout": 43200,
        # Ignore the companion's imaging PYTHONPATH. Keep user packages and
        # bytecode writes disabled explicitly because -E ignores those settings too.
        "argv": ("{PY}", "-E", "-s", "-B", "-m", "scripts.ask_deeter_bakeoff.train_qlora_router", "--sweep",
                 "--cases", "{CASES}", "--base", "{BASE}", "--out", "{OUT}"),
    },
    "ask_kiwi_cascade": {
        "models": (), "family": "ask", "label": "Run Hybrid + QLoRA", "gpu": True, "timeout": 3600,
        "argv": ("{PY}", "-E", "-s", "-B", "-m", "scripts.ask_deeter_bakeoff.kiwi_cascade",
                 "--cases", "{CASES}", "--base", "{BASE}", "--out", "{OUT}"),
    },
    UNSEEN_GUARD: {
        "models": tuple(f"{arm} {split}" for split in ("dev", "blind", "unseen")
                        for arm in ("Cascade", "Guard", "Masked")),
        "family": "ask", "label": "Run Kiwi Unseen Guard", "gpu": True, "timeout": 43200,
        "argv": ("{PY}", "-E", "-s", "-B", "-m", "scripts.ask_deeter_bakeoff.kiwi_unseen_guard",
                 "--cases", "{CASES}", "--base", "{BASE}", "--out", "{OUT}", "--masked-training"),
    },
    "ask_architecture_ablation": {
        "models": ("text_tfidf", "text_bm25_char", "trained_fast_router", "cascade_10", "cascade_20"),
        "family": "ask", "label": "Run Router Architecture Ablation", "gpu": False, "timeout": 600,
        "argv": ("{PY}", "-m", "scripts.ask_deeter_bakeoff.router_ablation", "--out", "{OUT}"),
    },
    "ask_semantic_router": {
        "models": ("semantic_prototype", "semantic_linear", "semantic_cascade"),
        "family": "ask", "label": "Run Local Semantic Router Bake-Off", "gpu": True, "timeout": 1800,
        "argv": ("{PY}", "-m", "scripts.ask_deeter_bakeoff.semantic_router", "--out", "{OUT}"),
    },
    HELDOUT: {
        "models": (), "family": "calcium", "label": "Run Held-out SUPPORT k8 (CUDA)",
        "gpu": True, "timeout": 10800,
        "argv": ("{PY}", "-m", "scripts.calcium_bakeoff.run_bakeoff", "--movie", "{P4_MOVIE}",
                 "--heldout-dir", "{HELDOUT_DIR}", "--device", "cuda", "--max-vram-gb", MAX_VRAM_GB,
                 "--preset", "context_sweep", "--iteration", "3", "--methods", "SUPPORT", "--out", "{OUT}"),
    },
    HELDOUT_ADAPT: {
        "models": (), "family": "calcium", "label": "Run Held-out SUPPORT Adapt (CUDA)",
        "gpu": True, "timeout": 43200,
        "argv": ("{PY}", "-m", "scripts.calcium_bakeoff.run_bakeoff", "--movie", "{P4_MOVIE}",
                 "--heldout-dir", "{HELDOUT_DIR}", "--device", "cuda", "--max-vram-gb", MAX_VRAM_GB,
                 "--preset", "heldout_adapt", "--window", "8", "--loss", "anscombe_l1",
                 "--methods", "SUPPORT", "--out", "{OUT}"),
    },
    HELDOUT_HYBRID: {
        "models": (), "family": "calcium", "label": "Run Held-out Hybrid Loss (CUDA)",
        "gpu": True, "timeout": 43200,
        "argv": ("{PY}", "-m", "scripts.calcium_bakeoff.run_bakeoff", "--movie", "{P4_MOVIE}",
                 "--heldout-dir", "{HELDOUT_DIR}", "--device", "cuda", "--max-vram-gb", MAX_VRAM_GB,
                 "--preset", "heldout_hybrid_loss", "--window", "8", "--loss", "hybrid_l1",
                 "--methods", "SUPPORT", "--out", "{OUT}"),
    },
    "calcium_eval_calibrate": {
        "models": (), "family": "calcium", "label": "Run Evaluation Calibration", "gpu": False, "timeout": 3600,
        "argv": ("{PY}", "-m", "scripts.calcium_bakeoff.calibrate_eval", "--movie", "{P4_MOVIE}", "--out", "{OUT}"),
    },
    **{f"calcium_{preset}_sweep": {
        "models": (), "family": "calcium", "label": f"Run {preset.replace('_', ' ').title()} Sweep (CUDA)",
        "gpu": True, "timeout": 43200,
        "argv": ("{PY}", "-m", "scripts.calcium_bakeoff.run_bakeoff", "--movie", "{P4_MOVIE}", "--device", "cuda",
                 "--max-vram-gb", MAX_VRAM_GB, "--preset", preset + "_sweep", "--out", "{OUT}"),
    } for preset in ("context", "loss", "support_deep")},
}

KIWI = ("ask_cpu_floor", "ask_gpu_bakeoff", "ask_hybrid_sweep", "ask_qlora_sweep")
CALCIUM = ("calcium_eval_calibrate", "calcium_synthetic_cuda", "calcium_p4_cuda", "calcium_context_sweep")
RULES = {
    "ask": {"metric": "args", "higher_is_better": True, "project_id": 29},
    "calcium": {"metric": "dff_snr_gain", "higher_is_better": True, "project_id": 18},
}
CAMPAIGNS = {
    "kiwi_autonomous_ladder": {"title": "Kiwi", "family": "ask", "steps": KIWI, "rules": {"ask": RULES["ask"]}},
    "calcium_autonomous_ladder": {"title": "Calcium", "family": "calcium", "steps": CALCIUM,
                                  "rules": {"calcium": RULES["calcium"]}},
    "full_dual_track": {"title": "Kiwi then Calcium", "family": "both", "steps": KIWI + CALCIUM, "rules": RULES},
}


def recipe(recipe_id):
    """The recipe for an id, or None. Anything not in RECIPES is simply unknown."""
    return RECIPES.get(recipe_id) if isinstance(recipe_id, str) else None


def recipe_version(recipe_id):
    """Compare the deployed recipe with the one actually executed, independent of OS and local settings."""
    spec = RECIPES[recipe_id]
    digest = hashlib.sha256(json.dumps([recipe_id, spec["argv"], spec["timeout"]]).encode())
    folder = Path(__file__).resolve().parents[2] / "scripts" / (
        "ask_deeter_bakeoff" if spec["family"] == "ask" else "calcium_bakeoff")
    try:
        sources = sorted(folder.glob("*.py"))
        if folder / "run_bakeoff.py" not in sources:
            return ""
        for path in sources:
            digest.update(path.name.encode() + b"\0" + path.read_text(encoding="utf-8").encode())
    except OSError:
        return ""
    return digest.hexdigest()


def build_argv(recipe_id, *, python, out, p4_movie="", cases="", base="", heldout_dir=""):
    """Fill the placeholders from Bertha's local values. Raises ValueError if a needed local value is missing."""
    spec = recipe(recipe_id)
    if not spec:
        raise ValueError("unknown recipe")
    values = {"{PY}": python, "{OUT}": out, "{P4_MOVIE}": p4_movie, "{CASES}": cases, "{BASE}": base}
    if recipe_id in (HELDOUT, HELDOUT_ADAPT, HELDOUT_HYBRID):
        # Installed companions already supply the local training path.
        values["{HELDOUT_DIR}"] = str(heldout_dir or os.getenv("DIETER_CALCIUM_HELDOUT_DIR")
                                       or Path(p4_movie).parent / "heldout")
    argv = []
    for part in spec["argv"]:
        if part == "{CASES}" and not cases and argv[-1] == "--cases":
            argv.pop()
            continue
        if part in values:
            if not values[part]:
                raise ValueError("missing local setting for " + part)
            part = values[part]
        argv.append(part)
    return argv
