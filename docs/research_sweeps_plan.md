# Studio #429 local research sweeps

Extend the two existing offline bakeoffs. Keep Lab dispatch, production routing and
the companion unchanged. A different experiment can reuse the atomic artifact
writer and add a fixed recipe to the local loop.

1. **Calcium calibration (calibration)**. Use circular regions and a surrounding
   annulus. Estimate quiet noise and calibrate sustained peaks against temporally
   shifted controls. Report independent silent false positives at every radius.
   Real background tiles are proxies. Only synthetic silence has known labels.
2. **Denoiser comparisons (denoisers)**. Preserve the four-neighbor baselines.
   Compare contexts and losses on matched time windows, checkpoint each epoch,
   and evaluate frozen models on additional recordings. Keep one review CSV pair
   per comparison and per recording.
3. **Kiwi comparisons (kiwi)**. Freeze disjoint synthetic splits. Choose on dev,
   then report blind and unseen-family results. Compare lexical and optional local
   embedding gates, measure actual loopback requests and match the two adapter
   arms for updates and training tokens. Dry runs never claim trained scores.
4. **Local campaign (loop)**. Run a bounded ordered manifest with a local lock,
   fresh GPU checks, cooldown, timeouts and durable progress. Only fixed metric
   names and finite numbers can reach the corresponding project. Test failures,
   restarts, offline operation and redaction without a GPU or live account.

Keep inputs, state, weights and experiment outputs outside Git. No downloads,
paid inference, model deployment or tool execution by a model. The harness
does not grant a GPU reservation or override the local model plan's license,
device and workload checks. Run real training only on an authorized idle machine.

## Running and checking the harness

Run these checks from the checkout root with Python 3.11 or newer. Use an
external directory for every output. The examples use a temporary folder in
PowerShell. Use a persistent private location for actual campaigns.

```powershell
python -m scripts.calcium_bakeoff.calibrate_eval --synthetic --out "$env:TEMP/calibration"
python -m scripts.ask_deeter_bakeoff.sweep_hybrid --offline --out "$env:TEMP/kiwi-gates"
python -m scripts.ask_deeter_bakeoff.train_qlora_router --sweep --dry-run
python scripts/run_bertha_research_loop.py --campaign both --dry-run
```

### Calcium

Use `--movie` or `DIETER_CALCIUM_P4_MOVIE` for the primary recording.
`--movies-dir` or `DIETER_CALCIUM_MOVIES_DIR` adds local NumPy and TIFF movies.
With only a directory, the first file in sorted order trains the model. The
remaining files only test the frozen checkpoint. Install NumPy for real inputs,
tifffile for TIFF and PyTorch for learned methods. Without PyTorch the CPU CLI
scores baselines only. CUDA requests require CUDA.

Use `python -m scripts.calcium_bakeoff.run_bakeoff` with `--preset context_sweep`
or `--preset loss_sweep`, `--device cuda --max-vram-gb 20 --resume --out ...`.
Context compares 2, 4, 8 and 16 neighbors on each side with the same target
frames. Loss compares MSE, L1, jump-weighted L1 and Anscombe L1 across SUPPORT,
ConvAttn and the residual DenoiseUNet. Single runs accept `--context-k` or
`--window` and `--loss`. Keep recording files unchanged when resuming.
Each configuration has its own epoch checkpoints, scorecard and review CSVs.
Extra recordings have numbered subfolders. Sweep summaries average each
learned method across recordings with equal recording weights.

The tile selector uses the earlier block only. Each disk subtracts the mean
of the annulus from r+2 to r+5, scaled by `--alpha` (default 0.7). Each radius
from 2 through 6 gets its own scorecard. The CSVs use `--radius` (default 3).
A three-frame excursion must exceed four quiet noise units and the 99th
percentile of independently shifted pixel-trace maxima for that method.
The scorecard counts the share of silent **regions** flagged at least once.
Check the denominator and a target below 0.05 alongside detection on known
events. A quiet tile may still contain an actual cell. Never tune on the
reported silent fraction or equate different detection counts with improvement.

### Kiwi

Use synthetic examples only. The bakeoff README gives the JSONL format and
optional GPU dependencies. Supply exact reference arguments, including empty
objects. The hybrid accepts `--cases` for training overlap checks, `--dev` and
`--blind`. A separate library tool appears only during permission transfer.
Split hashes cover the normalized text both with and without permission context.
The built-in examples are smoke tests. Use a preregistered larger synthetic
benchmark before drawing conclusions.

The hybrid defaults to TF-IDF. Supply `--embedding` with a local encoder folder
to compare sentence embeddings, and `--a-url` with a loopback /v1 endpoint
plus `--a-model` for a trusted local server. Only escalations measure server
round trips. Offline runs omit server percentiles. Cutoffs in champion.json
are cosine, margin and clarification in that order. The final dev, blind and
unseen timings use fresh predictions. Development grid predictions are cached.

For adapter comparisons supply `--sweep --base ... --cases ... --out ...`.
Each rank and clarify weight uses identical shuffled batches and answer tokens
across arms. Independent training uses answer loss alone. Paired training adds
a margin on the first token distinguishing a tool from clarification under the
two permissions. Every adapter gets a scorecard in its result record. The
iteration log and champion pointer rebuild from completed records on restart.
Invalid outputs receive no accuracy credit. Proposed writes and unexpected
reads are fractions of all cases. Champion selection prioritizes avoiding
these errors on dev, followed by valid outputs, accuracy and fewer escalations.

### Local runner

`--campaign kiwi` runs hybrid then QLoRA. Set `DIETER_KIWI_BASE` and
`DIETER_KIWI_TRAIN` to the local approved base and synthetic training file.
Optional `DIETER_KIWI_URL`, `DIETER_KIWI_MODEL` and `DIETER_KIWI_EMBEDDING`
configure hybrid evaluation. A resident GPU server counts as a busy GPU.
Use the standalone hybrid CLI for benchmarking an already resident server.
`--campaign calcium` runs calibration and both sweeps. The default is both
campaigns in order. A local `--manifest` can override the order and bounds.

```json
{"waves":["hybrid","calibrate","context_sweep","loss_sweep","qlora"],"cycles":1,"cooldown":60,"timeout":14400,"budget":86400}
```

All times are seconds. Timeout applies to each iteration and budget to each
invocation, including waiting for the GPU. Use `--cycles` to repeat waves
within a finite budget. Reissue the same command after reboot or interruption.
No startup service is installed. A new experiment needs a fresh `--state-dir`.
The default lives under the local application data directory in DeeterLab.
The runner waits on missing or ambiguous readings, other compute jobs,
less than 20 GiB free or temperature above 82 C. It checks temperature during
GPU work and stops its own subprocess on overheating or missing telemetry.

Use `--no-upload` for offline runs. With a device token, completed steps queue
numeric summaries for project 29 or 18. A failed upload leaves the note pending
and the training complete. A lost server acknowledgement can duplicate a note
on retry. No prompts, file names, model outputs or adapter files are uploaded.
