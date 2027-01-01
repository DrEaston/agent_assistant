"""Compare the historical cascade with guarded routing on the same frozen cases."""
import argparse
from dataclasses import replace
import gc
from itertools import product
from pathlib import Path
from types import SimpleNamespace

from . import cases, kiwi_cascade as cascade, models, sweep_hybrid as hybrid, train_qlora_router as qlora
from scripts.research_artifacts import clean_card, outside_git, write_json


def masked_units(train, catalog):
    """Pair normal training with examples where the requested app is unavailable."""
    yield from qlora.units(train, 1, catalog)
    for app in sorted({entry[0] for name, entry in catalog.items() if name != "clarify"}):
        masked = {name: entry for name, entry in catalog.items() if name == "clarify" or entry[0] != app}
        for row in train:
            tool = row["expected"]
            if tool != "clarify" and catalog[tool][0] == app:
                # Permission alone cannot authorize a tool missing from the current schema.
                negative = dict(row, expected="clarify", args={})
                yield list(qlora.samples([negative], 1, masked))


def guarded(stage, specialist, cuts, minimum, cache=None):
    route = cascade.cascade(stage, specialist, cuts, cache)
    # Adapter targets all report confidence 1. Require independent support from
    # the active catalog too, especially when a new app competes with a familiar one.
    lex = models.Lexical({
        name: (app, shape, name.replace("_", " ") + " " + desc)
        for name, (app, shape, desc) in stage.catalog.items()
    })

    def predict(row):
        result, elapsed = route(row)
        tool = result.ranked[0]
        if tool == "clarify":
            return result, elapsed
        query = lex.vector(models.words(row["prompt"]))
        scores = {name: sum(query.get(w, 0) * x for w, x in doc.items())
                  for name, doc in lex.docs.items()}
        support = scores.pop(tool)
        if support < minimum or support <= max(scores.values(), default=0):
            return replace(models.ask(), escalated=result.escalated), elapsed
        return result, elapsed

    return predict


def calibrate(dev, specialist, catalog, cuts):
    stage = hybrid.FastStage(catalog)
    cache = {}

    def quality(params):
        confidence, minimum = params
        route = guarded(stage, specialist, (*cuts[:2], confidence), minimum, cache)
        return hybrid.quality(hybrid.evaluate(dev, route))

    # Prefer the stricter thresholds when the development scores tie.
    confidence, minimum = max(product((.95, .9, .7, .5), (.45, .3, .2, .1)), key=quality)
    return (*cuts[:2], confidence), minimum


def compare(splits, specialist, *, masked=False):
    dev = splits["dev"]
    catalog = hybrid.catalog_for("dev", splits)
    baseline = cascade.calibrate(dev, specialist, catalog, raw=True)
    cuts, minimum = calibrate(dev, specialist, catalog, baseline)
    card = {}
    for split in ("dev", "blind", "unseen"):
        stage = hybrid.FastStage(hybrid.catalog_for(split, splits))
        # Fresh timed passes. No cached responses or labels enter either router.
        if not masked:
            route = cascade.cascade(stage, specialist, baseline, raw=True)
            card[f"Cascade {split}"] = hybrid.evaluate(splits[split], route)
        label = "Masked" if masked else "Guard"
        card[f"{label} {split}"] = hybrid.evaluate(splits[split], guarded(stage, specialist, cuts, minimum))
    return card


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--masked-training", action="store_true")
    opts = parser.parse_args(argv)
    out = outside_git(opts.out)
    splits = cases.frozen_splits(opts.cases)
    folder = cascade.latest_adapter(out.parent.parent, opts.base, splits)
    if opts.masked_training:
        # Train one fixed adapter before measuring either holdout. No sweep or
        # champion marker: this checkpoint cannot be selected by the ladder.
        masked = out / "masked"
        masked.mkdir()
        job = SimpleNamespace(base=opts.base, out=masked, sweep=False, rank=qlora.CONFIG["rank"],
                              epochs=qlora.DEFAULT_EPOCHS, arm="paired")
        qlora.train(job, list(masked_units(splits["train"], hybrid.catalog_for("train", splits))))
        gc.collect()
    card = compare(splits, cascade.load_specialist(opts, folder))
    if opts.masked_training:
        gc.collect()
        card.update(compare(splits, cascade.load_specialist(opts, masked), masked=True))
    write_json(out / "scorecard.json", clean_card(card))


if __name__ == "__main__":
    main()
