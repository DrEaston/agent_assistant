"""Studio #421: the only things /lab can ever start on Bertha.

A recipe is a fixed id mapped to a fixed argument list. Nothing from a web form is ever put into a command: the
page sends a recipe id and nothing else. Placeholders in braces are filled in by Bertha's own companion from its own
environment (never from the website), so a local recording path stays on that computer.
"""

PLACEHOLDERS = ("{PY}", "{OUT}", "{P4_MOVIE}")
MAX_VRAM_GB = "20"

FAMILIES = (
    {"id": "ask", "title": "Ask Deeter / Kiwi routers",
     "about": "Picks the right Deeter tool for a request. Compares a constrained GPU router, a fast router plus a "
              "small trained specialist, and a plain baseline.",
     "choices": (("Choice A", "Constrained GPU LLM router"),
                 ("Choice B", "Two-stage fast router + QLoRA specialist"),
                 ("Baseline", "Keyword router")),
     "columns": (("first", "Exact"), ("top3", "Top-3"), ("args", "Args"), ("ask-P", "Clarify P"),
                 ("ask-R", "Clarify R"), ("p50-ms", "Latency ms"))},
    {"id": "calcium", "title": "Calcium imaging denoisers",
     "about": "Cleans noisy calcium movies. Compares a 3D blind-spot U-Net, a spatiotemporal conv-attention net, "
              "and simple Mean4 / Median4 baselines.",
     "choices": (("Choice A", "SUPPORT 3D blind-spot U-Net"),
                 ("Choice B", "Spatiotemporal conv-attention"),
                 ("Baselines", "Mean4 and Median4")),
     "columns": (("mse", "MSE"), ("psnr", "PSNR"), ("dff_snr_gain", "dF/F SNR"), ("abs_peak_shift", "Peak shift"),
                 ("amplitude_ratio", "Amplitude"), ("spike_correlation", "AR(1) spike corr"),
                 ("false_activity_rate", "Silent false activity"))},
)

RECIPES = {
    "ask_cpu_floor": {
        "family": "ask", "label": "Run CPU Floor Check", "gpu": False, "timeout": 600,
        "argv": ("{PY}", "-m", "scripts.ask_deeter_bakeoff.run_bakeoff", "--models", "baseline", "--out", "{OUT}"),
    },
    "ask_gpu_bakeoff": {
        "family": "ask", "label": "Run Local GPU Bake-Off", "gpu": True, "timeout": 3600,
        "argv": ("{PY}", "-m", "scripts.ask_deeter_bakeoff.run_bakeoff", "--out", "{OUT}"),
    },
    "calcium_synthetic_cuda": {
        "family": "calcium", "label": "Run Synthetic Bake-Off (CUDA)", "gpu": True, "timeout": 5400,
        "argv": ("{PY}", "-m", "scripts.calcium_bakeoff.run_bakeoff", "--synthetic", "--device", "cuda",
                 "--max-vram-gb", MAX_VRAM_GB, "--out", "{OUT}"),
    },
    "calcium_p4_cuda": {
        "family": "calcium", "label": "Run P4 Recording Bake-Off (CUDA)", "gpu": True, "timeout": 10800,
        "argv": ("{PY}", "-m", "scripts.calcium_bakeoff.run_bakeoff", "--movie", "{P4_MOVIE}", "--device", "cuda",
                 "--max-vram-gb", MAX_VRAM_GB, "--out", "{OUT}"),
    },
}


def recipe(recipe_id):
    """The recipe for an id, or None. Anything not in RECIPES is simply unknown."""
    return RECIPES.get(recipe_id) if isinstance(recipe_id, str) else None


def build_argv(recipe_id, *, python, out, p4_movie=""):
    """Fill the placeholders from Bertha's local values. Raises ValueError if a needed local value is missing."""
    spec = recipe(recipe_id)
    if not spec:
        raise ValueError("unknown recipe")
    values = {"{PY}": python, "{OUT}": out, "{P4_MOVIE}": p4_movie}
    argv = []
    for part in spec["argv"]:
        if part in values:
            if not values[part]:
                raise ValueError("missing local setting for " + part)
            part = values[part]
        argv.append(part)
    return argv
