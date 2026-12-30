"""Check Kiwi under the companion account without starting a GPU job."""
import json
import os
from pathlib import Path
import subprocess

from scripts.lab_runner import LabRunner, ROOT
from .local_server import llama_files


def check_base(folder):
    if not folder:
        return False
    root = Path(folder)
    if not all((root / name).is_file() for name in ("config.json", "tokenizer.json")):
        return False
    index = root / "model.safetensors.index.json"
    if index.is_file():
        shards = set(json.loads(index.read_text(encoding="utf8"))["weight_map"].values())
    else:
        shards = {"model.safetensors"}
    return bool(shards) and all(
        Path(name).name == name and name.endswith(".safetensors") and
        (root / name).is_file() and (root / name).stat().st_size for name in shards)


def problems():
    runner = LabRunner()
    if os.getenv("DIETER_KIWI_GGUF"):
        try:
            llama_files()
        except (OSError, ValueError) as exc:
            yield str(exc)
    else:
        yield "DIETER_KIWI_GGUF unset (Ollama mode)"
    try:
        valid = check_base(runner.base)
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        valid = False
    if not valid:
        yield "Check DIETER_KIWI_BASE for local config, tokenizer and safetensors shards"
    cases = []
    if runner.cases:
        if not Path(runner.cases).is_file():
            yield "DIETER_KIWI_CASES file missing"
        cases = ["--cases", runner.cases]
    else:
        print("Using built-in frozen splits")
    try:
        runner._settings("ask_cpu_floor", {})
        env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
        def check(*args):
            return subprocess.run([runner.python, *args], env=env, cwd=ROOT, timeout=120,
                                  capture_output=True).returncode == 0

        if not check("-c", "pass"):
            yield "DIETER_LAB_PYTHON could not run Python"
            return
        if not check("-c", "import torch, transformers, peft, bitsandbytes, accelerate"):
            yield "Check torch, transformers, peft, bitsandbytes and accelerate in Lab Python"
        if not check("-m", "scripts.ask_deeter_bakeoff.train_qlora_router", "--sweep", "--dry-run", *cases):
            yield "QLoRA dry run failed. Check frozen splits and Lab runtime version"
    except (ValueError, OSError, subprocess.TimeoutExpired):
        yield "Check DIETER_LAB_PYTHON and interpreter access"


if __name__ == "__main__":
    issues = list(problems())
    print("\n".join(issues) or "Local setup checks passed. GPU execution still needs verification.")
    raise SystemExit(bool(issues))
