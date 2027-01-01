"""Measure the fast matcher with a trained, local QLoRA fallback."""
import argparse
from itertools import product
import json
from pathlib import Path

from . import cases, models, sweep_hybrid as hybrid, train_qlora_router as qlora
from scripts.research_artifacts import outside_git, write_json


def latest_adapter(state, base, splits):
    # Lab keeps each supervised run in a sibling directory. The sweep writes
    # champion.json after *every* iteration, including interrupted sweeps.
    configs = qlora.sweep_configs(splits)
    folders = [f"adapter-{i:02d}" for i in range(len(configs))]
    completed = []
    for marker in state.glob("dieter-lab-*/exit.json"):
        root = marker.parent
        out = root / "out"
        if (root.is_symlink() or out.is_symlink() or (root / "cancel").exists()
                or not (out / folders[-1] / "result.json").is_file()
                or not (out / "champion.json").is_file()):
            continue
        if marker.read_text().strip() == "0":
            completed.append((marker.stat().st_mtime_ns, out))
    if not completed:
        raise ValueError("Complete a local QLoRA Sweep before running Hybrid + QLoRA.")
    _, out = max(completed)
    run_id = qlora.sweep_id(base, qlora.DEFAULT_EPOCHS, splits, configs)
    candidates = []
    for name, config in zip(folders, configs):
        folder = out / name
        result = json.loads((folder / "result.json").read_text(encoding="utf8"))
        if (result["run_id"] != run_id or result["checkpoint"] != name
                or result["config"] != config or folder.resolve().parent != out):
            raise ValueError("QLoRA sweep settings changed. Run a new sweep with the current base and cases.")
        candidates.append((hybrid.quality(result["scores"]["dev"]), folder))
    _, winner = max(candidates, key=lambda item: item[0])
    for name in ("adapter_config.json", "adapter_model.safetensors"):
        path = winner / name
        if not path.is_file() or path.is_symlink() or not path.stat().st_size:
            raise ValueError("Missing local QLoRA checkpoint. Run a new sweep.")
    return winner


def load_specialist(opts, folder):
    model, tokenizer = qlora.load_base(opts)
    from peft import PeftModel

    model = PeftModel.from_pretrained(model, str(folder), local_files_only=True, is_trainable=False)
    return qlora.Adapter(model.eval(), tokenizer)


def cascade(stage, specialist, cuts, cache=None, *, raw=False):
    route = hybrid.router(stage, specialist, cuts, cache, raw=raw)

    def predict(row):
        # A policy clarification is final, even though FastStage scores it zero.
        if (not row.get("allowed", True) or models.WRITE.search(row["prompt"])
                or models.AMBIGUOUS.search(row["prompt"])):
            return models.ask(), None
        return route(row)

    return predict


def calibrate(dev, specialist, catalog=cases.TOOLS, *, raw=False):
    stage = hybrid.FastStage(catalog)
    cache = {}
    grid = product((.45, .55, .65, .75), (.05, .10, .15, .20, .25), (.5, .7, .9))

    def quality(cuts):
        return hybrid.quality(hybrid.evaluate(dev, cascade(stage, specialist, cuts, cache, raw=raw)))

    return max(grid, key=quality)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    opts = parser.parse_args(argv)
    out = outside_git(opts.out)
    splits = cases.frozen_splits(opts.cases)
    folder = latest_adapter(out.parent.parent, opts.base, splits)
    specialist = load_specialist(opts, folder)
    # Keep the original recipe's raw proposal metrics comparable with prior sweeps.
    cuts = calibrate(splits["dev"], specialist, hybrid.catalog_for("dev", splits), raw=True)
    # No calibration cache on the timed pass, even for dev.
    card = {}
    for split in ("dev", "blind", "unseen"):
        stage = hybrid.FastStage(hybrid.catalog_for(split, splits))
        card[split] = hybrid.evaluate(splits[split], cascade(stage, specialist, cuts, raw=True))
    write_json(out / "champion.json", dict(checkpoint=folder.name, sweep=folder.parent.parent.name,
                                           thresholds=cuts))
    hybrid.save_card(out, splits, card)


if __name__ == "__main__":
    main()
