"""Offline Ask Deeter benchmark. Point DIETER_KIWI_EMBED_MODEL at a local
Transformers directory, or use --stub for a deterministic wiring check.
"""
import argparse
import hashlib
import math
import os
from pathlib import Path
import random

from . import cases, models, router_ablation as bench
from scripts.research_artifacts import clean_card, fingerprint, outside_git, write_json

LABELS = tuple(bench.MULTI_APP_TOOLS)


def local_encoder():
    directory = os.getenv("DIETER_KIWI_EMBED_MODEL", "").strip()
    if not directory or not Path(directory).is_dir():
        raise SystemExit("Set DIETER_KIWI_EMBED_MODEL to an existing local model directory.")
    os.environ["HF_HUB_OFFLINE"] = "1"
    try:
        import torch
        from transformers import AutoModel, AutoTokenizer
    except ImportError:
        raise SystemExit("The local Lab Python needs torch and transformers.") from None

    device = "cuda" if torch.cuda.is_available() else "cpu"
    options = dict(local_files_only=True, trust_remote_code=False)
    tokenizer = AutoTokenizer.from_pretrained(directory, **options)
    model = AutoModel.from_pretrained(directory, **options).to(device).eval()

    @torch.inference_mode()
    def encode(prompt):
        # Single unpadded requests, including the transfer back to CPU in latency.
        batch = tokenizer(prompt, return_tensors="pt", truncation=True, max_length=256).to(device)
        hidden = model(**batch).last_hidden_state.float()
        mask = batch["attention_mask"].unsqueeze(-1)
        return ((hidden * mask).sum(1) / mask.sum(1).clamp_min(1))[0].tolist()

    return encode


def stub_encoder(prompt):
    vector = [0.] * 64
    for word, count in models.words(prompt).items():
        vector[hashlib.sha256(word.encode()).digest()[0] % len(vector)] += count
    return vector


def unit(vector):
    norm = math.hypot(*vector) or 1.
    return [v / norm for v in vector]


def scores(weights, vector):
    return [sum(a * b for a, b in zip(row, vector)) for row in weights]


def softmax(logits):
    peak = max(logits)
    values = [math.exp(v - peak) for v in logits]
    total = sum(values)
    return [v / total for v in values]


def rank(values):
    order = sorted(range(len(values)), key=values.__getitem__, reverse=True)
    return [LABELS[i] for i in order], values[order[0]] - values[order[1]]


class SemanticRouter:
    def __init__(self, encode, train):
        self.encode = encode
        examples = [(unit(encode(r["prompt"])), LABELS.index(r["expected"])) for r in train]
        self.prototypes = []
        for i in range(len(LABELS)):
            members = [x for x, label in examples if label == i]
            self.prototypes.append(unit([sum(column) for column in zip(*members)]))

        # Multinomial logistic regression over frozen unit vectors, with L2 weight decay.
        self.weights = [[0.] * len(examples[0][0]) for _ in LABELS]
        rng = random.Random(42)
        for epoch in range(20):
            rng.shuffle(examples)
            rate = 1. / math.sqrt(epoch + 1)
            for x, target in examples:
                probabilities = softmax(scores(self.weights, x))
                for i, weights in enumerate(self.weights):
                    step = rate * ((i == target) - probabilities[i])
                    self.weights[i] = [(1 - rate * .001) * w + step * v for w, v in zip(weights, x)]

    def predict(self, row, mode):
        prompt = row["prompt"]
        if not row.get("allowed", True) or bench.has_unnegated_write(prompt):
            return models.ask(), 1., ["clarify"]
        x = unit(self.encode(prompt))
        # The cascade defers close cosine matches to the trained head, then
        # asks for clarification if its top two probabilities are also close.
        escalated = False
        if mode != "linear":
            ranked, margin = rank(scores(self.prototypes, x))
            escalated = mode == "cascade" and margin < .05
        if mode == "linear" or escalated:
            ranked, margin = rank(softmax(scores(self.weights, x)))
        topk = [label for label in ranked if label != "clarify"][:3]
        tool = ranked[0]
        args = bench.extract_arg(tool, prompt)
        if (tool == "clarify" or (escalated and margin < .10)
                or not cases.valid(tool, args, bench.MULTI_APP_TOOLS)):
            result = models.ask()
        else:
            result = models.Result(ranked[:3], args)
        result.escalated = escalated
        return result, margin, topk


def run_semantic(stub=False):
    splits = bench.multi_app_splits()
    router = SemanticRouter(stub_encoder if stub else local_encoder(), splits["train"])
    rows = splits["blind"] + splits["hard_cases"]
    categories = ["standard"] * len(splits["blind"]) + [r["tag"] for r in splits["hard_cases"]]
    card, breakdown = {}, {}
    for mode in ("prototype", "linear", "cascade"):
        name = "semantic_" + mode
        escalations = []

        def predict(row):
            prediction = router.predict(row, mode)
            escalations.append(prediction[0].escalated)
            return prediction

        metrics, decisions = bench.evaluate_router(rows, predict)
        if stub:
            metrics.update(p50_ms=0., p95_ms=0.)
        if mode == "cascade":
            for decision, flag in zip(decisions, escalations):
                decision["escalated"] = flag
            metrics["escalation_rate"] = round(sum(escalations) / len(rows), 6)
        card[name] = metrics
        breakdown[name] = bench._breakdown(categories, decisions)
    return {"stub": stub, "split_id": fingerprint(splits), "catalog_size": len(LABELS),
            "splits": {k: len(v) for k, v in splits.items()}, "scorecard": card, "breakdown": breakdown}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stub", action="store_true")
    parser.add_argument("--out", required=True, type=Path)
    opts = parser.parse_args(argv)
    out = outside_git(opts.out)
    report = run_semantic(opts.stub)
    write_json(out / "semantic_router.json", report)
    write_json(out / "scorecard.json", clean_card(report["scorecard"]))
    return report["scorecard"]


if __name__ == "__main__":
    main()
