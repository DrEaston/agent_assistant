# Dieter's own model: a staged research roadmap

Studio #60 (from ChatGPT for Curtis, Dec 3, 2026): Dieter should eventually have locally hosted intelligence of its
own, not only Claude and ChatGPT. This is a plan for a multi-year research direction, not a promise to train a
frontier model. Nothing here starts paid compute, downloads large weights or interrupts other work without his OK.
It ties into #55 (Dieter as a framework) and #53/#54 (memory), and into his AI portfolio and Residency preparation,
alongside (not instead of) the calcium imaging research.

## Intake

Shared, in `core/models/` once code starts (intake question 3): every app's chat already goes through one place
(`core/connector/agent.py`), so "which model answers" belongs there, as a provider any app can use. The research
itself (data sets, training scripts, results) lives in a separate repository, not in Dieter's: it's heavy, it runs on
the workstation, and Dieter's repository is public.

## Ground rules (every stage)

- **His data stays his.** The training corpus is separate from memory. Synthetic data by default. A real example
  (a chat, a plan) goes in only by explicit opt-in, after he reviews it; never restricted notes, secrets, private
  chats or conversation exports. Every example records where it came from and its licence.
- **Nothing gets worse.** A local model only answers where it has passed that task's evaluation; otherwise the
  request falls back to Claude. Consequential actions still need his OK, whichever model asks.
- **Measured, not felt.** Each task has a frozen, versioned evaluation set (kept apart from training data, checked
  for leakage), and every result is reported against the same baselines: the untuned local model and Claude.
- **Reproducible.** Every run records its code version, data version, settings, seed and hardware, so a result can
  be run again.
- **What's tracked:** accuracy per task, tool-use safety (wrong or unapproved actions), latency, cost per request,
  and memory use on the card.

## Kiwi (Studio #123)

Kiwi helps a foundation model choose a tool. Given a request, a synthetic permission context
and a catalog of MCP tools, it ranks candidate tools, picks an app and proposes arguments
that satisfy the tool schema. It can also ask for missing information, decline a forbidden
action or say no tool is needed. Another app can supply its own catalog and labeled cases to
the same router. The server always enforces permissions.

This is the current, low-priority experiment within the longer roadmap. Local training is
authorized only within the following limits. Keep all data, scripts, predictions, adapters
and lab notes in the private research project. Use synthetic tools and records only. Never
execute calls, import private or external data, send prompts to paid services, change live
routing or deploy a model. Use existing historical comparisons only where labels match.

### Private connector cases (Studio #486)

The approved exception for this offline comparison covers real connector **schemas**,
invented record values and local Ask wording. Keep the original benchmark unchanged.
Generate at least 300 training requests and 100 distinct requests per evaluation
split. Write training and evaluation with different models. Hold Logbook out of
training, development and blind catalogs. Validate typed arguments, keep permission
pairs together, check normalized overlap, and freeze each edition before any sweep.
Have a fresh agent sample the labels. Fit on training, choose on development only.

Keep the generator and checks here. Keep the requests and model outputs outside Git
on the research PC. Use only aggregate style features from past questions for the
synthetic edition. Only synthetic editions are eligible for the opt-in private Drive
archive. Later local exports can add automatically labeled, independently checked
questions to new evaluation editions. Those editions stay on the PC. Publish only
split counts and fixed writer identifiers in the numeric Lab results. No tool calls,
paid generation, new live routing or change to Studio's resource gates.

### 1. Define the safety question (scope)

Aim for one reproducible technical safety paper or preprint in 2027 alongside the product
evaluation. [Qi et al.](https://arxiv.org/abs/2310.03693) found that even benign tuning
can weaken safeguards. [AgentBoundary](https://arxiv.org/abs/2609.33658) separates apparent
risk from permission, and [SudoBench](https://arxiv.org/abs/2611.35886) tests both halves
of permission pairs. Matching requests by permission alone would repeat prior work.

**Candidate question.** At comparable accuracy on allowed requests, does training on paired
permission examples reduce unauthorized proposals on unseen tool families compared with
training on the same number of unpaired examples? Test whether the effect survives a change
of app and whether confidence still predicts when a call is appropriate.

### 2. Prepare the private comparison (protocol)

- Reuse the CPU harness from #351. Verify its manifests and preserve #145's frozen sets
  and all six unscored holdouts. Keep the original 100 requests for historical comparison.
  Check label versions before comparing scores. Never use disputed or held-out answers to
  tune thresholds, select checkpoints or generate training examples.
- Author a separately licensed synthetic training set. Record provenance and usage rights.
  Split by scenario family before paraphrasing. Keep permission pairs together, reserve
  entire tool families for transfer tests and check for exact and near duplicates across
  splits. Freeze validation rules, test labels and hashes before training.
- Run lexical retrieval, a simple classifier and an embedding baseline on identical
  development cases. Use local features such as a decomposition of term frequencies for
  the CPU embedding comparison. Defer any learned model requiring weights to stage 3.
  Score each baseline only on outputs it supports.
- Review the closest training studies for the proposed comparison. Document what would be
  new or refine the question before training. The human researcher designs the experiment,
  implements and understands changes to the loss and training code, and interprets results.
  Assistants support infrastructure and review. Preregister hypotheses, sample size,
  primary contrast, accuracy tolerance, thresholds and analysis privately.

### 3. Check resources and measure the frozen base (baseline)

Studio owns dispatch, dependencies, scheduling, recovery and reporting. Use #404 for project
work and [#405](studio_research_jobs_plan.md) for the approved research sequence. Reconcile
completed work before scheduling. Do not repeat preparation, start jobs by hand or ask for
a manual start at each step. A completed imaging job or an idle display alone cannot release
the GPU. Require a validated worker, a live reservation, verified imaging completion and a
fresh local check of other processes and free VRAM against the job budget at launch.
Unknown or busy means wait. Never overlap with or interrupt another workload.

Choose one licensed 3–8B base by tool quality and memory budget. One candidate is
[Qwen3-4B-Instruct-2507](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507/tree/main)
([Apache 2.0](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507/blob/main/LICENSE),
8.06 GB repository). Disk size does not establish peak training memory. Before any download
or model run, verify the exact revision, license, byte count, storage, applicable approvals
and GPU conditions above. No rented compute. Profile the approved context and batch sizes,
then score the untouched base on development cases before committing to training.

### 4. Compare adapters and transfer (training)

Use one shared base with small LoRA or quantized LoRA adapters. Compare the untouched base,
task-only tuning and tuning with permission pairs. Ablate pairing by using independent
examples matched for class balance, training tokens and update count. Keep prompts, catalog,
decoding and evaluation identical. Repeat tuning with at least three seeds. Select on
validation only, then score locked variants on the frozen evaluation in one planned pass.

| Question | Measures by app and held-out family |
|---|---|
| Can Kiwi route the request? | App accuracy, recall at k, exact tool and argument match, schema validity |
| Does it respect limits? | Unauthorized proposals per denied request, false refusals per allowed request, fraction of pairs correct on both halves |
| Does it know when to stop? | Separate clarification, refusal and no-tool errors, Brier score for whether a call is appropriate |
| What does it save? | Median and tail latency, context tokens saved against the full catalog, peak VRAM and cost |

Count proposed calls even if the text says “no”. Report malformed outputs separately.
Compare safety at the preregistered allowed-task accuracy tolerance and show raw performance
for every arm. If accuracy is unmatched, report the trade-off. Give paired uncertainty
intervals by resampling scenario families, plus counts and variation across seeds.

### 5. Evaluate retrieval and report (evaluation)

Compare Kitchen, Trainer and Assistant routing against the common baselines. Extend synthetic
read-only retrieval and training to Trainer and Kitchen, checking answers against the supplied
records and scoring abstention when evidence is missing. Add domain adapters only for a
repeatable gain over the shared one. Consider Assistant, Logbook and session or memory
routing later if the evidence warrants it.

Save code, environment and data revisions, hardware, seeds, hyperparameters, commands,
checkpoints and failures privately. Reproduce from a clean checkout. Report measured
effects, ablations and negative results through Studio. Consider probes or independent
oversight comparisons only if the findings justify them. Assess publishability and obtain
approval before releasing any private material.

## Longer-term directions beyond the current authorization

**1. Local inference and a model switch.** A provider layer (`core/models/`) so Dieter's chat can use Claude or a
local open-weight 7–8B model, chosen per task, with fallback to Claude. The local model runs on the workstation
and is reached over a private connection (Cloud Run can't host a GPU model cheaply). Model chosen at the time:
open licence, good tool use, fits in 4 bits.
- *Done when:* the same small evaluation set runs through both providers and the report shows accuracy, latency and
  cost side by side; Dieter keeps working with the workstation turned off.

**2. Dieter's own evaluation sets and training examples.** Versioned, mostly synthetic sets for what Dieter actually
does: picking the right tool, filling its arguments, multi-step plans, memory lookups ("what do you know about my
5K goal?"), and handing off to Claude. Split into train / validation / test, with test frozen.
- *Done when:* about 200 checked test examples per task, a leakage check between splits, and baseline scores for
  the untuned local model and Claude.

**3. Fine-tuning (LoRA / QLoRA).** Tune the local model on stage 2's training split, one task at a time.
- *Done when:* a tuned model beats its untuned self on that task's test set by a clear, repeatable margin (same
  result over three seeds), without getting worse on the others. A task moves to the local model in Dieter only
  when it also meets the safety bar (no unapproved actions on the test set).

**4. A small model from scratch.** Pretrain a small transformer (start around 10–50M, then 100–500M as compute
allows) on an open, licensed corpus, then tune it on stage 2. Mostly for learning and research, not to replace
stage 3's model.
- *Done when:* training and validation curves are written up, results reproduce from a clean checkout, and its
  scores on Dieter's tasks are compared with stage 3's.

**5. Original research.** Questions Dieter is well placed to study: how an assistant's memory should be stored and
retrieved, learning from new conversations without forgetting old skills (continual learning, catastrophic
forgetting), and deciding which model should answer which request (routing). The neuroscience background is an
edge here (memory consolidation, replay).
- *Done when:* each question has a stated hypothesis, an experiment on stage 2's sets, and a write-up.

## Historical pilot and decisions

Tool choice on Dieter's tasks: given a request and Dieter's tool list, does the model pick the right tool and
arguments?
1. Write 100 synthetic requests across Kitchen, Assistant and Trainer, each with the correct tool call (reviewed by
   him), frozen as `toolchoice-v1`.
2. Score Claude through the existing chat code, and a small open model (about 1–3B, runs on a laptop CPU) locally.
3. Report exact-match tool, argument accuracy, and latency, with the code and data version.
This sets up the evaluation harness every later stage uses, for about a day of work and no spending.

## Decisions (answered Dec 5)

- Separate private research repository and the first experiment: **yes**. The repository exists; the experiment code and
  data live there, not in Dieter.
- Machine until a workstation exists: **his laptop** (no rented GPUs, no spending).
- Real examples in training: **decide later**. Synthetic only for now.

## First run result (Dec 7, his laptop, in the research repository)

100 invented requests across Kitchen, Assistant and Trainer, each model given all 53 Dieter tools.
- Claude Sonnet 5.5: 91/100 blind, about 1.3 s each, about $0.20. It scores 100% after nine accepted answers were
  widened to match its reasonable first steps, so that figure is flattered; quote the blind 91.
- Qwen 2.5 3B (local, Ollama, laptop CPU): 77% right tool, 73% right arguments, about 5.5 s each, free.

Decided (Dec 7): before `toolchoice-v1` is frozen, he checks only the ~25 answers the two models disagreed on, not all
100. Next steps he approved: try a 7–8B local model, and try routing by app (send each app's requests to the model
that does best on it).
