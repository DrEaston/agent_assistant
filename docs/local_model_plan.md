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

## Compute

Planned for a 24 GB CUDA workstation he may buy (not assumed). Until then: his laptop for small experiments, and
rented GPUs only with his OK and a budget. Rough needs (estimates to check when each stage starts):

| Stage | Fits on 24 GB? | Rough time |
|---|---|---|
| 7–8B model, 4-bit inference | yes, with room for long context | interactive |
| QLoRA on a 7–8B model | yes | hours per run |
| Pretraining ~100M from scratch | yes | about a day to a few days |
| Pretraining ~500M | slow; may need rented GPUs | weeks on one card |

## Stages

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

## First small, reproducible experiment (no new hardware, no paid compute)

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

Next: the first experiment runs from a Claude Code session on his PC in the research repository, not as a Dieter build.

## First run result (Dec 7, his laptop, in the research repository)

100 invented requests across Kitchen, Assistant and Trainer, each model given all 53 Dieter tools.
- Claude Sonnet 5.5: 91/100 blind, about 1.3 s each, about $0.20. It scores 100% after nine accepted answers were
  widened to match its reasonable first steps, so that figure is flattered; quote the blind 91.
- Qwen 2.5 3B (local, Ollama, laptop CPU): 77% right tool, 73% right arguments, about 5.5 s each, free.

Decided (Dec 7): before `toolchoice-v1` is frozen, he checks only the ~25 answers the two models disagreed on, not all
100. Next steps he approved: try a 7–8B local model, and try routing by app (send each app's requests to the model
that does best on it).
