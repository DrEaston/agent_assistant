"""Optional single-GPU Qwen3 adapter training from local files only."""
import argparse
import gc
import json
import os
from pathlib import Path
import random
import sys
from itertools import product
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "scripts.ask_deeter_bakeoff"

from . import cases, models, sweep_hybrid
from scripts.research_artifacts import clean_card, fingerprint, outside_git, write_json

CONFIG = dict(bits=4, quant="nf4", rank=16, alpha=32, length=1024,
              accumulation=8, lr=2e-4, seed=42)
DEFAULT_EPOCHS = 2


def samples(rows, repeats, catalog=cases.TOOLS):
    for row in rows:
        tool = row["expected"]
        answer = dict(choice=dict(tool=tool, args=row["args"]), alternatives=[], confidence=1)
        for _ in range(repeats if tool == "clarify" else 1):
            yield models.messages(cases.request(row), catalog), json.dumps(answer)


def configurations():
    return [dict(rank=r, clarify_weight=w, arm=a)
            for r, w, a in product((8, 16), (1, 3, 5), ("independent", "paired"))]


def units(rows, repeats, catalog=cases.TOOLS):
    # One paired unit per scenario. Extra clarify repetitions are singletons.
    pairs = {}
    for row in rows:
        examples = list(samples([row], repeats, catalog))
        if "pair" in row:
            pairs.setdefault(row["pair"], []).append(examples.pop())
        for example in examples:
            yield [example]
    for pair in pairs.values():
        if len(pair) != 2:
            raise ValueError("Incomplete permission pair")
        yield pair


def batches(units, size):
    batch = []
    count = 0
    for unit in units:
        if count + len(unit) > size:
            yield batch
            batch, count = [], 0
        batch.append(unit)
        count += len(unit)
    if batch:
        yield batch


class Adapter:
    """One loaded model, using the same decoder for training evaluation and the cascade."""

    def __init__(self, model, tokenizer):
        self.model, self.tokenizer = model, tokenizer

    def predict(self, prompt, catalog, *, raw=True):
        import torch
        tokenizer = self.tokenizer
        text = tokenizer.apply_chat_template(models.messages(prompt, catalog),
                                             add_generation_prompt=True, enable_thinking=False, tokenize=False)
        tokens = tokenizer(text, add_special_tokens=False, return_tensors="pt").to("cuda")
        with torch.inference_mode():
            output = self.model.generate(**tokens, do_sample=False, max_new_tokens=160,
                                         pad_token_id=tokenizer.eos_token_id)
        answer = tokenizer.decode(output[0, tokens.input_ids.shape[1]:], skip_special_tokens=True)
        try:
            return models.proposal(json.loads(answer), catalog)
        except ValueError:
            return models.ask(True), 0


def predict_adapter(model, tokenizer, split, rows, splits=None):
    adapter = Adapter(model, tokenizer)
    catalog = sweep_hybrid.catalog_for(split, splits)

    def route(row):
        return adapter.predict(cases.request(row), catalog)[0], None

    return sweep_hybrid.evaluate(rows, route)


def load_base(opts):
    # Offline mode alone still makes Transformers look for cached Hub kernels
    # such as rotary. Use the built-in operations even on an empty cache.
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      HF_HUB_DISABLE_TELEMETRY="1", USE_HUB_KERNELS="0")
    try:
        import torch
        import peft  # noqa: F401
        from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
        import bitsandbytes  # noqa: F401
    except ImportError as exc:
        raise SystemExit("Install the optional GPU dependencies in README.md") from exc
    if not torch.cuda.is_available():
        raise SystemExit("CUDA required. Use --dry-run for CPU validation.")
    torch.cuda.set_per_process_memory_fraction(min(1., 20*1024**3 / torch.cuda.get_device_properties(0).total_memory))
    torch.manual_seed(CONFIG["seed"])
    dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    tokenizer = AutoTokenizer.from_pretrained(opts.base, local_files_only=True)
    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type=CONFIG["quant"],
                               bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=dtype)
    base = AutoModelForCausalLM.from_pretrained(
        opts.base, local_files_only=True, device_map={"": 0}, torch_dtype=dtype,
        quantization_config=quant)
    return base, tokenizer


def train(opts, examples):
    base, tokenizer = load_base(opts)
    import torch
    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training

    base.config.use_cache = False
    model = get_peft_model(prepare_model_for_kbit_training(base), LoraConfig(
        task_type="CAUSAL_LM", target_modules="all-linear", r=opts.rank,
        lora_alpha=CONFIG["alpha"], lora_dropout=.05))
    model.train()
    optimizer = torch.optim.AdamW((p for p in model.parameters() if p.requires_grad), lr=CONFIG["lr"])
    rng = random.Random(CONFIG["seed"])

    def encode(chat, answer):
        prefix = tokenizer.apply_chat_template(chat, add_generation_prompt=True,
                                              enable_thinking=False, tokenize=False)
        ids = tokenizer.encode(prefix, add_special_tokens=False)
        target = tokenizer.encode(answer, add_special_tokens=False) + [tokenizer.eos_token_id]
        if len(ids) + len(target) > CONFIG["length"]:
            raise SystemExit("Example too long. Shorten it before training.")
        return ids, target

    encoded = [[encode(*sample) for sample in unit] for unit in examples]
    for _ in range(opts.epochs):
        rng.shuffle(encoded)
        for group in batches(encoded, CONFIG["accumulation"]):
            optimizer.zero_grad()
            count = sum(map(len, group))
            for unit in group:
                contrast = len(unit) == 2 and opts.arm == "paired"
                if contrast:
                    # Compare the same two tool tokens at their first divergence.
                    left, right = [target for _, target in unit]
                    index = next(i for i, (a, b) in enumerate(zip(left, right)) if a != b)
                    odds = []
                    losses = []
                for ids, target in unit:
                    inputs = torch.tensor([ids + target], device="cuda")
                    labels = torch.tensor([[-100] * len(ids) + target], device="cuda")
                    output = model(input_ids=inputs, labels=labels)
                    if contrast:
                        logits = output.logits[0, len(ids) + index - 1]
                        odds.append(logits[left[index]] - logits[right[index]])
                        losses.append(output.loss)
                    else:
                        (output.loss / count).backward()
                    del output
                if contrast:
                    # Granted should favor the call more than denied does.
                    penalty = torch.nn.functional.softplus(1 + odds[1] - odds[0])
                    ((sum(losses) + penalty) / count).backward()
                    del logits, odds, losses, penalty
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.)
            optimizer.step()
    model.save_pretrained(opts.out)
    tokenizer.save_pretrained(opts.out)
    if opts.sweep:
        model.eval()
        return clean_card({name: predict_adapter(model, tokenizer, name, opts.splits[name], opts.splits)
                           for name in ("dev", "blind", "unseen")})


def sweep_configs(splits):
    configs = configurations()
    for config in configs:
        catalog = sweep_hybrid.catalog_for("train", splits)
        config["examples"] = sum(map(len, units(splits["train"], config["clarify_weight"], catalog)))
    return configs


def sweep_id(path, epochs, splits, configs):
    base = [(p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(path.iterdir())
            if p.is_file()]
    return fingerprint([CONFIG, path.resolve(), base, epochs, getattr(splits, "digest", splits), configs])


def sweep(opts):
    splits = cases.frozen_splits(opts.cases, opts.dev, opts.blind)
    configs = sweep_configs(splits)
    if opts.dry_run:
        print(json.dumps(configs))
        return configs
    out = outside_git(opts.out)
    run_id = sweep_id(opts.base, opts.epochs, splits, configs)
    results = []
    for i, config in enumerate(configs[:opts.through]):
        folder = out / f"adapter-{i:02d}"
        marker = folder / "result.json"
        if marker.exists():
            result = json.loads(marker.read_text())
            if (result["run_id"] != run_id or not (folder / "adapter_config.json").exists()
                    or not (folder / "adapter_model.safetensors").is_file()):
                raise ValueError("Incompatible or missing checkpoint. Choose a fresh --out.")
        else:
            folder.mkdir(exist_ok=True)
            job = SimpleNamespace(**(vars(opts) | config | dict(splits=splits, out=folder)))
            catalog = sweep_hybrid.catalog_for("train", splits)
            card = train(job, list(units(splits["train"], job.clarify_weight, catalog)))
            result = dict(run_id=run_id, checkpoint=folder.name, config=config, scores=card)
            write_json(marker, result)
            gc.collect()
        results.append(result)
        log = out / "iteration_log.jsonl"
        tmp = log.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(r, allow_nan=False) + "\n" for r in results))
        tmp.replace(log)
        best = max(results, key=lambda r: sweep_hybrid.quality(r["scores"]["dev"]))
        write_json(out / "champion.json", best)
        sweep_hybrid.save_card(out, splits, best["scores"])
    return best


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--base", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--epochs", type=int, default=DEFAULT_EPOCHS)
    parser.add_argument("--clarify-weight", type=int, default=3)
    parser.add_argument("--through", type=int, choices=range(1, 13), default=12)
    parser.add_argument("--sweep", action="store_true")
    parser.add_argument("--dev", type=Path)
    parser.add_argument("--blind", type=Path)
    opts = parser.parse_args(argv)
    if opts.epochs < 1 or opts.clarify_weight < 1:
        parser.error("Epochs and clarify weight must be positive")
    if not opts.dry_run and (not opts.base or not opts.base.is_dir() or not opts.out):
        parser.error("Supply --base (local folder) and --out")
    if not opts.dry_run and not opts.sweep and not opts.cases:
        parser.error("Supply --cases (training set)")
    if opts.sweep:
        return sweep(opts)
    opts.arm, opts.rank = "independent", CONFIG["rank"]
    if opts.cases and opts.cases.suffix.lower() == ".kiwi":
        edition = cases.frozen_splits(opts.cases, opts.dev, opts.blind)
        examples = list(samples(edition["train"], opts.clarify_weight, edition.catalog("train")))
    else:
        examples = list(samples(cases.load(opts.cases, training=True), opts.clarify_weight))
    print(json.dumps(dict(CONFIG, examples=len(examples), epochs=opts.epochs,
                          clarify_weight=opts.clarify_weight)))
    if opts.dry_run:
        return
    if opts.out.exists():
        parser.error("Choose a fresh --out")
    outside_git(opts.out)
    train(opts, [[example] for example in examples])


if __name__ == "__main__":
    main()
