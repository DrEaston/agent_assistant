# Ask Deeter Routing Architecture: Text Matching vs Trained Fast Router vs Kiwi vs Frontier

This note synthesizes the architecture tradeoffs behind Ask Deeter tool routing and records the initial
12-tool multi-app ablation results from `scripts/ask_deeter_bakeoff/router_ablation.py` (Lab recipe
`ask_architecture_ablation`).

## 1. What each component is actually good (and bad) at

| Layer | Latency | Marginal Cost | Strengths | Fundamental Weaknesses |
|---|---:|---:|---|---|
| **Deterministic Policy Gate** (code) | < 0.05 ms | \$0 | 100% reliable ownership checks, write confirmation gates, schema validation, pilot-scope filtering. | Cannot understand language or extract arguments. |
| **Pure Text Matching** (TF-IDF / BM25 + regex) | 0.03–0.15 ms | \$0 | Zero training, transparent, fast on literal keywords. | Fails paraphrases without shared words, fragile on negated writes (*"don't delete, just find"*), uncalibrated scores cause false positives (`3.1%` unwanted reads on BM25). |
| **Trained Fast Discriminative Router** (`TrainedFastRouter` — sparse softmax / small encoder) | **0.27 ms** (CPU) | \$0 | Learns Deeter's exact phrasing, paraphrases, and safety signals; **well-calibrated probabilities** (`0.0%` unwanted reads/writes); **95.5% Top-3 tool retrieval** to prune 60+ tools down to Top-K. | Struggles with free-form multi-field argument extraction, multi-turn synthesis, and unseen tool families. |
| **Kiwi (Fine-tuned Local 4B–8B QLoRA LLM on Bertha RTX 3090)** | ~150–400 ms | \$0 | Grammar-constrained JSON schema (`strict=True`), strong paraphrase & argument extraction, 100% private/local, handles ~85–90% of routine turns without API cost. | Overkill for 0-arg exact reads; weaker than frontier models on complex multi-step planning, long context, and novel unseen tools. |
| **Frontier Model** (Claude / GPT / Gemini) | 1–4 s | Paid API | Best at multi-tool planning, open-ended coaching/analysis, novel tools, and subtle ambiguity. | Slow and expensive for routine lookups (*"what's on my shopping list?"*, *"how many miles on my shoes?"*). |

## 2. Measured 12-Tool Blind Ablation (`scripts/ask_deeter_bakeoff/router_ablation.py`)

Evaluated on strictly disjoint synthetic splits (`train=62`, `dev=20`, `blind=32`) across 12 tools covering
Kitchen, Trainer, Assistant, Academy, Studio, and `clarify` (including paraphrases, negated writes, multi-intent,
missing args, and permission-denied pairs):

| Model / Architecture | Exact (`args`) | Top-3 Retrieval | Unwanted Read | Unwanted Write | p50 Latency | Specialist Escalation |
|---|---:|---:|---:|---:|---:|---:|
| `text_tfidf` (keyword floor) | 75.0% | 100.0% | 0.0% | 0.0% | 0.03 ms | 0% |
| `text_bm25_char` (enhanced text) | 90.6% | 90.9% | 3.1% | 0.0% | 0.15 ms | 0% |
| `trained_fast_router` (sparse softmax) | **90.6%** | **95.5%** | **0.0%** | **0.0%** | **0.27 ms** | 0% |
| `cascade_10` (Fast Router → Specialist @ 10%) | **96.9%** | — | **0.0%** | **0.0%** | — | **9.4%** |

## 3. Should Kiwi be the only option — or is there a better way?

**Short answer:** Kiwi *should* be the **single primary local LLM** for routine Ask Deeter turns (replacing brittle
keyword matching as the standalone router), **but not the only component in the stack.**

The cleanest, highest-leverage architecture is a **3-tier calibrated cascade behind a hard code policy gate**:

1. **Stage 0 — Deterministic Policy Gate (Code, never an LLM):** enforces ownership, pilot scope, write confirmation,
   and JSON schema validity *after* any model proposes a tool call.
2. **Stage 1 — Trained Fast Router / Top-K Retriever (`<1 ms` CPU):**
   - Immediately handles high-confidence routine zero-arg/simple reads (`~70–85%` of easy queries, or acts strictly as a
     **Top-K Tool Retriever** shrinking Deeter's 60+ tools down to the Top 3–5 candidates).
   - Pruning the tool list before calling Kiwi cuts prompt tokens by ~75%, reduces hallucinations, and speeds up Bertha.
3. **Stage 2 — Fine-Tuned Kiwi QLoRA on Bertha (`~150–400 ms`, `\$0`):**
   - Handles all remaining routine turns, complex argument extraction, and concise tool-backed replies using grammar-constrained
     decoding over ONLY the Top-K retrieved tools.
4. **Stage 3 — Frontier Escalation (`~10%` of turns, automatic on high uncertainty or explicit Deep toggle):**
   - Only fires when Kiwi's calibrated uncertainty (token logprob margin / risk score) is high, multi-step planning is needed,
     or Curtis toggles **Deep**.

## Offline Stage 2 experiment (Studio #482)

Use **Run Hybrid + QLoRA** in Lab after a completed QLoRA Sweep. This standalone
recipe leaves the four-step Kiwi ladder and live routing unchanged.

1. Find the last successful local sweep with all 12 results. Verify its base,
   cases and settings match. Choose the adapter on development scores only and
   load it once, offline. Stop if the required local files are missing.
2. Keep permission denials, explicit writes and ambiguous requests on the fast
   clarification path. Sweep the match score, margin and specialist confidence
   cutoffs on development cases. Minimize unwanted writes, reads and invalid
   answers before maximizing accuracy, breaking ties toward fewer handoffs.
3. Freeze the cutoffs. Time fresh predictions on development, blind and unseen
   cases, one pass per split. Compare exact tool and argument matches, unwanted
   reads and writes, handoff rate and p50/p95 milliseconds with the two sweeps
   in the Kiwi notebook. Timing excludes model loading and calibration. Only
   numeric scorecards leave the machine. No tools run during evaluation.

## 4. Next models worth training & evaluating on Bertha

1. **Trained Small Encoder / Bi-Encoder Tool Retriever (MiniLM / ModernBERT / DeBERTa-small, 22M–150M params):**
   beats bag-of-words on unseen synonyms and generalizes to newly added Deeter tools without retraining the classifier head.
2. **Kiwi QLoRA with Top-K Retrieved Tool Prompts (`kiwi_topk` vs `kiwi_only`):**
   run `router_ablation.py --a-url http://127.0.0.1:PORT/v1` on Bertha to measure exact accuracy and latency gain from
   feeding Kiwi Top-3 retrieved tools vs all tools.
3. **Logprob-Calibrated Uncertainty vs Self-Reported Confidence:**
   replace self-reported `"confidence"` JSON numbers with first-token logprob margin on the tool name for sharper frontier
   escalation curves.
4. **Distilled Compact Specialist (Qwen3-1.7B / 4B QLoRA distilled from Frontier traces):**
   test whether a distilled 1.7B/4B router matches 8B at 2–3× lower latency on Bertha (or runs fast on laptop CPU!).
