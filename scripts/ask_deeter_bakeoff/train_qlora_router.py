"""Optional single-GPU Qwen3 adapter training from local files only."""
import argparse
import json
import os
from pathlib import Path
import random

from .cases import load
from .models import messages

CONFIG = dict(bits=4, quant="nf4", rank=16, alpha=32, length=1024,
              accumulation=8, lr=2e-4, seed=42)


def samples(rows, repeats):
    for row in rows:
        tool = row["expected"]
        answer = dict(choice=dict(tool=tool, args=row["args"]), alternatives=[], confidence=1)
        for _ in range(repeats if tool == "clarify" else 1):
            yield messages(row["prompt"]), json.dumps(answer)


def train(opts, examples):
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    try:
        import torch
        from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
        from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
        import bitsandbytes  # noqa: F401
    except ImportError as exc:
        raise SystemExit("Install the optional GPU dependencies in README.md") from exc
    if not torch.cuda.is_available():
        raise SystemExit("CUDA required. Use --dry-run for CPU validation.")
    torch.manual_seed(CONFIG["seed"])
    dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    tokenizer = AutoTokenizer.from_pretrained(opts.base, local_files_only=True)
    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type=CONFIG["quant"],
                               bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=dtype)
    base = AutoModelForCausalLM.from_pretrained(
        opts.base, local_files_only=True, device_map={"": 0}, torch_dtype=dtype,
        quantization_config=quant)
    base.config.use_cache = False
    model = get_peft_model(prepare_model_for_kbit_training(base), LoraConfig(
        task_type="CAUSAL_LM", target_modules="all-linear", r=CONFIG["rank"],
        lora_alpha=CONFIG["alpha"], lora_dropout=.05))
    model.train()
    optimizer = torch.optim.AdamW((p for p in model.parameters() if p.requires_grad), lr=CONFIG["lr"])
    rng = random.Random(CONFIG["seed"])
    batch = CONFIG["accumulation"]
    for _ in range(opts.epochs):
        rng.shuffle(examples)
        for start in range(0, len(examples), batch):
            group = examples[start:start + batch]
            optimizer.zero_grad()
            for chat, answer in group:
                prefix = tokenizer.apply_chat_template(chat, add_generation_prompt=True,
                                                       enable_thinking=False, tokenize=False)
                ids = tokenizer.encode(prefix, add_special_tokens=False)
                target = tokenizer.encode(answer, add_special_tokens=False) + [tokenizer.eos_token_id]
                if len(ids) + len(target) > CONFIG["length"]:
                    raise SystemExit("Example too long. Shorten it before training.")
                inputs = torch.tensor([ids + target], device="cuda")
                labels = torch.tensor([[-100] * len(ids) + target], device="cuda")
                loss = model(input_ids=inputs, labels=labels).loss
                (loss / len(group)).backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.)
            optimizer.step()
    model.save_pretrained(opts.out)
    tokenizer.save_pretrained(opts.out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--base", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--epochs", type=int, default=2)
    parser.add_argument("--clarify-weight", type=int, default=3)
    opts = parser.parse_args(argv)
    if opts.epochs < 1 or opts.clarify_weight < 1:
        parser.error("Epochs and clarify weight must be positive")
    examples = list(samples(load(opts.cases, training=True), opts.clarify_weight))
    print(json.dumps(dict(CONFIG, examples=len(examples), epochs=opts.epochs,
                          clarify_weight=opts.clarify_weight)))
    if opts.dry_run:
        return
    if not opts.base or not opts.base.is_dir() or not opts.out or not opts.cases:
        parser.error("Supply --base (local folder), --cases (training set) and --out")
    if opts.out.resolve().is_relative_to(Path(__file__).resolve().parents[2]):
        parser.error("Keep adapters outside the repository")
    opts.out.mkdir(parents=True)
    train(opts, examples)


if __name__ == "__main__":
    main()
