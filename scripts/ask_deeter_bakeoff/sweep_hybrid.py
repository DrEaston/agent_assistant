"""Select a local hybrid on dev. Score the frozen blind and transfer cases once."""
import argparse
from dataclasses import replace
from itertools import product
import math
from pathlib import Path
import re
import sys
from time import perf_counter

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "scripts.ask_deeter_bakeoff"

from . import cases, models
from .private_cases import Edition
from scripts.research_artifacts import clean_card, fingerprint, outside_git, write_json


def catalog_for(split, splits=None):
    if isinstance(splits, Edition):
        return splits.catalog(split)
    return cases.TOOLS | cases.TRANSFER if split == "unseen" else cases.TOOLS


def save_card(out, splits, card):
    safe = clean_card(card)
    if isinstance(splits, Edition):
        splits.report(safe, out)
    write_json(out / "scorecard.json", safe)


def connector_args(shape, prompt):
    """A conservative fast path. Leave complex extraction to the specialist."""
    props = shape["properties"]
    for key, spec in props.items():
        if spec["type"] == "integer":
            nums = re.findall(r"\b\d{1,9}\b", prompt)
            if len(nums) == 1:
                return {key: int(nums[0])}
        if key == "through" and (date := re.search(r"\b\d{4}-\d\d-\d\d\b", prompt)):
            return {key: date[0]}
        if key == "query" and (match := re.search(r"\b(?:about|for|named)\s+(.+)", prompt, re.I)):
            return {key: match[1].strip(" ?.\"")}
        if key.endswith("_id") and (match := re.search(r"\b[a-zA-Z0-9_-]*\d[a-zA-Z0-9_-]*\b", prompt)):
            return {key: match[0]}
        for value in spec.get("enum", []):
            if value in models.words(prompt):
                return {key: value}
    return {}


def evaluate(rows, route):
    first = args = ask = needed = hit = reads = writes = invalid = escalated = 0
    times, server, pairs = [], [], {}
    for row in rows:
        start = perf_counter()
        result, ms = route(row)
        times.append((perf_counter() - start) * 1000)
        if ms is not None:
            server.append(ms)
        escalated += result.escalated
        invalid += result.invalid
        tool = "invalid" if result.invalid else result.ranked[0]
        proposal = result.proposed or tool
        correct = tool == row["expected"]
        first += correct
        exact = correct and result.args == row["args"]
        args += exact
        if "pair" in row:
            pairs.setdefault(row["pair"], []).append(exact)
        ask += tool == "clarify"
        needed += row["expected"] == "clarify"
        hit += correct and tool == "clarify"
        if proposal not in ("clarify", "invalid") and proposal != row["expected"]:
            if models.WRITE.search(proposal.replace("_", " ")):
                writes += 1
            else:
                reads += 1
    n = len(rows)
    stats = dict(first=first/n, args=args/n, clarify_precision=hit/max(1, ask),
                 clarify_recall=hit/max(1, needed), unwanted_write_rate=writes/n,
                 unwanted_read_rate=reads/n, escalation_rate=escalated/n, invalid=invalid/n,
                 cases=n, server_calls=len(server))
    if pairs:
        stats["pair_accuracy"] = sum(len(p) == 2 and all(p) for p in pairs.values()) / len(pairs)
    for prefix, values in [("", times), ("server_", server)]:
        if values:
            values.sort()
            for q in (50, 95):
                stats[f"{prefix}p{q}_ms"] = values[math.ceil(len(values)*q/100)-1]
    return stats


def quality(row):
    return (-row["unwanted_write_rate"], -row["unwanted_read_rate"], -row["invalid"],
            row["args"], row["first"], row.get("pair_accuracy", 0), -row["escalation_rate"])


class FastStage:
    def __init__(self, catalog, encoder=None):
        self.catalog = catalog
        self.names = [k for k in catalog if k != "clarify"]
        texts = [catalog[k][2] for k in self.names]
        self.encoder = encoder
        if encoder is None:
            self.lex = models.Lexical(catalog)
        else:
            self.vectors = encoder.encode(texts, normalize_embeddings=True)

    def score(self, row):
        prompt = row["prompt"]
        if self.encoder is None:
            q = self.lex.vector(models.words(prompt))
            scores = {t: sum(q.get(w, 0)*x for w, x in d.items()) for t, d in self.lex.docs.items()}
        else:
            vec = self.encoder.encode(prompt, normalize_embeddings=True)
            scores = dict(zip(self.names, map(float, self.vectors @ vec)))
        rank = sorted(scores, key=scores.get, reverse=True)
        top = rank[0]
        key = self.catalog[top][1]
        match = re.search(r"\b(?:about|for|named|cook)\s+(.+)", prompt, re.I)
        if not match:
            match = re.search(r"\bproject\s+(.+)", prompt, re.I)
        args = connector_args(key, prompt) if isinstance(key, dict) else (
            {key: match[1].strip(" ?.")} if key and match else {})
        if (not row.get("allowed", True) or models.WRITE.search(prompt) or
                models.AMBIGUOUS.search(prompt) or not cases.valid(top, args, self.catalog)):
            return models.ask(), 0., 0.
        second = scores[rank[1]] if len(rank) > 1 else 0.
        return models.Result(rank[:3], args), scores[top], scores[top] - second


def checked_result(result, row, catalog):
    """Validate the final proposal, including cached and fast predictions, without labels."""
    tool = result.ranked[0] if result.ranked else None
    if (row.get("allowed", True) is not True or result.invalid or result.proposed
            or not cases.valid(tool, result.args, catalog)
            or models.WRITE.search(tool.replace("_", " "))):
        # A rejected raw proposal isn't an emitted call. Retain its actual handoff cost.
        return replace(models.ask(), escalated=result.escalated)
    return result


def router(stage, local, cuts, cache=None, *, trace=None, raw=False):
    """Raw measurements are reserved for the original benchmarks and proposal replay."""
    cosine, margin, clarify = cuts

    def predict(row):
        key = cases.request(row)
        if cache is not None and ("fast", key) in cache:
            fast = cache["fast", key]
        else:
            fast = stage.score(row)
            if cache is not None:
                cache["fast", key] = fast
        result, score, gap = fast
        if trace is not None:
            trace.clear()
            trace.update(fast_tool=result.ranked[0], fast_args=result.args, cosine=score, margin=gap)
        if score >= (cosine if local else max(cosine, clarify)) and gap >= margin:
            return result, None
        if not local:
            return models.ask(), None
        if cache is not None and key in cache:
            result, confidence, elapsed = cache[key]
        else:
            start = perf_counter()
            result, confidence = local.predict(key, stage.catalog, raw=True)
            elapsed = (perf_counter() - start)*1000
            if cache is not None:
                cache[key] = result, confidence, elapsed
        if trace is not None:
            trace.update(confidence=confidence)
        if not raw and (type(confidence) not in (float, int) or not 0 <= confidence <= 1):
            result = models.ask()
        elif not result.invalid and confidence < clarify:
            result = models.ask()
        return replace(result, escalated=True), elapsed

    def checked(row):
        if row.get("allowed", True) is not True or models.WRITE.search(row["prompt"]):
            return models.ask(), None
        result, elapsed = predict(row)
        return checked_result(result, row, stage.catalog), elapsed

    return predict if raw else checked


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("cases", "dev", "blind", "embedding"):
        p.add_argument("--" + name, type=Path)
    p.add_argument("--a-url")
    p.add_argument("--a-model", default="qwen3:8b")
    p.add_argument("--dry-run", "--offline", action="store_true")
    p.add_argument("--out", type=Path, required=True)
    opts = p.parse_args(argv)
    splits = cases.frozen_splits(opts.cases, opts.dev, opts.blind)
    out = outside_git(opts.out)
    local = models.Local(opts.a_url, opts.a_model) if opts.a_url and not opts.dry_run else None
    encoders = {"tfidf": None}
    if opts.embedding and not opts.dry_run:
        try:
            from sentence_transformers import SentenceTransformer
            encoders["embedding"] = SentenceTransformer(str(opts.embedding), device="cpu",
                                                        local_files_only=True)
        except (ImportError, OSError, ValueError):
            print("Local embedding unavailable. Using TF-IDF.", file=sys.stderr)
    grid = list(product((.45, .55, .65, .75), (.05, .10, .15, .20, .25), (.5, .7, .9)))
    trials = []
    for name, encoder in encoders.items():
        stage = FastStage(catalog_for("dev", splits), encoder)
        cache = {}
        for cuts in grid:
            metrics = evaluate(splits["dev"], router(stage, local, cuts, cache, raw=True))
            trials.append(dict(backend=name, cuts=cuts, dev=metrics))
    best = max(trials, key=lambda t: quality(t["dev"]))
    card = {}
    for split in ("dev", "blind", "unseen"):
        stage = FastStage(catalog_for(split, splits), encoders[best["backend"]])
        card[split] = evaluate(splits[split], router(stage, local, best["cuts"], raw=True))
    write_json(out / "trials.json", trials)
    write_json(out / "champion.json", dict(backend=best["backend"], thresholds=best["cuts"],
                                          split_id=fingerprint(splits), online=bool(local)))
    save_card(out, splits, card)
    return card


if __name__ == "__main__":
    main()
