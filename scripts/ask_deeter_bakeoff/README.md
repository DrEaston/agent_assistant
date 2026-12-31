# Ask Deeter router bake-off

Run from the repository root in PowerShell with Python 3.11+. Predictions only.
The small invented read catalog in `cases.py` covers recipes, notes, projects and
workout history. This is a smoke test, not a reproduction of a larger benchmark.
No Deeter account, model download, paid API or tool execution is involved.

## Frozen connector editions

Build with the site's Python environment on the research PC. Keep all inputs and
outputs outside Git. Supply a private JSON object keyed by train, dev, blind and
unseen. Each has a writer (Codex or Qwen3-8B) and requests. Each request has a
tool and a pattern with named placeholders, plus a list of argument dictionaries
in values. Use paired for a permission twin. Clarifications have an app and no
arguments. A new app can add its read-only scalar tools to READS and the catalog
builder. Review the connector projection before refreshing CATALOG_ID.

Use separate authors and scenarios. Keep real text out of synthetic editions.
Use only local aggregate wording features. For a purely synthetic edition eligible
for the opt-in Drive archive, run the following with private paths.

~~~powershell
python -m scripts.ask_deeter_bakeoff.private_cases $source $edition --archive-synthetic
~~~

Choose a fresh .kiwi file each time. Before use, have a non-builder sample labels
from every split and record the edition digest. Set DIETER_KIWI_CASES to that file
for a new campaign. Hybrid, QLoRA and the cascade use the embedded catalog, with
Logbook visible only for unseen evaluation. Only numeric counts and writer codes
travel to Lab. Keep the source file in place through backup verification.

To add new real questions periodically, use a local SQLite snapshot and the
correct owner ID. The next edition keeps the previous splits, appends only
unambiguous automatic labels to evaluation, and disables Drive export. Repeat
the independent spot check locally. Never forward raw questions to a hosted model.

~~~powershell
python -m scripts.ask_deeter_bakeoff.private_cases $edition $next --database $snapshot --owner $owner
~~~

## CPU check

```powershell
python -m scripts.ask_deeter_bakeoff.run_bakeoff --models baseline --out "$HOME/kiwi-floor"
python -m scripts.ask_deeter_bakeoff.train_qlora_router --dry-run
python -m unittest discover -s tests -p test_ask_deeter_bakeoff.py
```

Each run needs a fresh folder outside the checkout. The first command writes
`synthetic_cases.jsonl` there from the built-in examples. Keep exports private.
They contain prompts and reference labels.

## Compare on the GPU

For the Lab recipe, set `DIETER_KIWI_GGUF` to the absolute path of the local
Qwen3-8B-Q4_K_M.gguf and `DIETER_KIWI_LLAMA_SERVER` to the absolute path of
llama-server (optional on PATH). Managed mode starts one loopback server
for A and stops it after scoring. Without a specialist on B, the hybrid
router uses that same server. Unset GGUF retains the Ollama workflow.

Before queuing, run `python -m scripts.ask_deeter_bakeoff.preflight` from
the runtime root under the companion account with the launcher's Lab
environment. Use the research environment's python for `DIETER_LAB_PYTHON`.
Leave `DIETER_KIWI_CASES` unset for the frozen splits. A stale override must
be corrected in the launcher too. Set `DIETER_KIWI_BASE` to the separate
local Hugging Face Qwen3-8B folder. Preflight checks files, imports and the
sweep dry run without loading weights or testing GPU capacity.

### One-time Windows setup for the pinned Lab v2 companion

After the idle stability trial, wait until Lab and Ask are idle. From the
companion user's clean checkout of main, run the following in PowerShell
with Python 3.11 or newer.

```powershell
git pull --ff-only origin main
if ($LASTEXITCODE -eq 0) { python -B -m scripts.setup_kiwi_lab --install }
```

The command checks the local research environment, model files and QLoRA
dry run. If the pinned runner requires a cases path, it writes the existing
synthetic training split under the user's Deeter research folder and sets
`DIETER_KIWI_CASES` for that Windows user. The sweep still adds permission
pairs once. An existing override stays in place. New runners can use
the defaults directly.

For the original [b13759 Windows CPU package](https://github.com/ggml-org/llama.cpp/releases/tag/b13759)
with no CUDA device, setup downloads about 784 MB of CUDA 12.4 software,
verifies both archives by SHA-256 and adds only missing libraries. Allow
3 GB of free space. Weights stay local. The normal idle sync backs up
the companion, updates modules and restarts the scheduled task. The
custom runner and desktop GPU gate stay in place. Launch a Kiwi campaign
separately after setup succeeds.

### Manual comparison

Start two trusted, offline, OpenAI-compatible servers with **already installed**
weights and strict JSON schema support. Disable cloud routing, request logging
and thinking mode. Use a local Ollama Qwen3 8B on port 11434 for A and a
specialist on port 8080 for B. For example, with llama.cpp and an already
converted matching base and adapter, launch B in another terminal.

```powershell
llama-server -m D:/models/qwen3-4b.gguf --lora D:/models/router.gguf --alias specialist --host 127.0.0.1 --port 8080 -ngl 99 -c 4096
```

Run the comparison in one command.

```powershell
python -m scripts.ask_deeter_bakeoff.run_bakeoff --out "$HOME/kiwi-pair"
```

Open `scripts/kiwi_review/index.html` locally. Select `a.json` and `b.json`,
or use `baseline.json` as the first file. Use `--a-model qwen3:14b` or a
local Gemma alias to change A. Use `--b-url http://127.0.0.1:8000/v1 --b-model router`
for another specialist. If both models won't fit, run `--models baseline a`
then `--models b` in separate output directories with identical cases.

Private `--cases D:/private/eval.jsonl` and `--calibration D:/private/dev.jsonl`
take one object per line, like this example.

```json
{"id":"r1","app":"kitchen","prompt":"Find recipes for peas","expected":"recipe_search","args":{"dish":"peas"}}
```

Use unique IDs. For clarify and workout_history use empty arguments. For
note_search use topic and for project_search use name. Keep training, calibration
and evaluation prompts disjoint. Omit args only for schema-only evaluation.
The model sees the prompt and catalog, never the label.

Calibration uses a small separate synthetic set by default. It selects a confidence
cutoff for each server and a cosine margin and normalized entropy cutoff for B,
penalizing missed clarifications most. B sends uncertain prompts and potential
writes to its specialist. Conservative keyword rules can over-abstain.
The sub-15 ms goal applies to the lexical path only. The table includes server
round trips and excludes calibration. Times are nearest-rank milliseconds.
Other columns are fractions. First and top3 check tool names. Args checks schema
and, when supplied, exact tool and argument equality. Ask-P and ask-R measure
precision and recall for all clarify labels including writes. A dash means
no denominator. Escalate counts specialist calls. Invalid outputs fail closed
and appear as invalid in Kiwi so they earn no credit.

## Optional QLoRA training

Use a separate environment with CUDA-enabled PyTorch and a local Qwen3 4B or
8B Hugging Face directory. Start with 4B on a 24 GB card. Install optional
libraries separately, then check the training file before starting.

```powershell
python -m pip install "transformers>=4.51,<5" "peft>=0.15" "bitsandbytes>=0.46" accelerate
python -m scripts.ask_deeter_bakeoff.train_qlora_router --dry-run --cases D:/private/train.jsonl
python -m scripts.ask_deeter_bakeoff.train_qlora_router --base D:/models/Qwen3-4B --cases D:/private/train.jsonl --out D:/private/router --epochs 2 --clarify-weight 3
```

Include ambiguous and write examples labeled clarify with explicit args.
Training uses NF4, rank 16, one sequence at a time, gradient accumulation and
answer-only loss. Dry run checks examples and weighting without importing ML
libraries. The output is a PEFT adapter. Serve with the same base on a local
adapter-capable server, or convert with llama.cpp's local converter before
using the command above.

```powershell
python D:/llama.cpp/convert_lora_to_gguf.py --base D:/models/Qwen3-4B --outfile D:/models/router.gguf D:/private/router
```

Training targets carry a single tool and fixed confidence. Inspect calibration
and top-three performance on held-out prompts before interpreting the scores.
