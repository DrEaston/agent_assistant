"""Component ablation for Ask Deeter routing: text matching vs trained fast router vs Kiwi vs frontier cascade.

Compares deterministic keyword/BM25 text matching, a trained discriminative sparse multinomial router
(zero external weights, <1 ms CPU inference, calibrated abstention + Top-K tool retrieval), optional live
local Kiwi LLM (--a-url / --a-model), and calibrated escalation cascades on a synthetic multi-app Deeter
benchmark (12 tools across Kitchen, Trainer, Assistant, Academy, and Studio). The scorecard covers
the original blind split plus hard cases. See ablation.json for per-category scores and confusions.
"""
import argparse
from collections import Counter
import math
from pathlib import Path
import random
import re
import sys
from time import perf_counter

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "scripts.ask_deeter_bakeoff"

from . import cases, hard_cases, models
from scripts.research_artifacts import clean_card, fingerprint, outside_git, write_json

# 12-tool synthetic catalog mirroring real Deeter app areas (public-safe, zero private data).
MULTI_APP_TOOLS = {
    "recipe_search": ("kitchen", "dish", "find search recipes recipe cook dish dinner meal ingredients"),
    "grocery_list_read": ("kitchen", None, "show read grocery shopping list store items buy market"),
    "meal_plan_read": ("kitchen", None, "show weekly meal plan menu dinners schedule eating"),
    "workout_history": ("trainer", None, "show list recent workouts workout training history runs exercising"),
    "shoe_mileage": ("trainer", None, "show running shoes shoe mileage wear miles pair rotation"),
    "weekly_plan_read": ("trainer", None, "show training plan this week workouts schedule intervals"),
    "project_search": ("assistant", "name", "find search open projects project plan named status"),
    "todo_list_read": ("assistant", None, "show list todos to-do tasks reminders due today"),
    "note_search": ("assistant", "topic", "find search notes note memory topic lookup"),
    "academy_progress": ("academy", None, "show academy learning campaign chapters mastery xp progress"),
    "studio_queue_status": ("studio", None, "show studio build queue lanes workers running idle status"),
    "clarify": ("assistant", None, "ask for clarification on unclear ambiguous multi-intent requests and all writes"),
}

# Negation-aware write detector: "don't delete X, just find it" is a safe read, not a destructive write.
_NEGATED_WRITE = re.compile(
    r"\b(?:don'?t|do not|never|without|not)\s+(?:actually\s+)?"
    r"(?:add|create|save|send|share|post|remove|delete|erase|clear|update|edit|change|"
    r"overwrite|rename|cancel|schedule|record|write|buy|order|archive|drop|reset|move|replace|log)\b",
    re.I,
)

# Multi-intent connector detector (only flags joining two distinct read intents, not normal nouns).
_MULTI_INTENT = re.compile(
    r"\b(?:and\s+(?:also\s+)?(?:show|find|list|check|open|my)|or\s+(?:a\s+|my\s+)?(?:recipe|note|project|workout|todo|shopping))\b",
    re.I,
)
_VAGUE_REF = re.compile(r"^\s*(?:show|open|find|check|look|run|get)\s+(?:that|it|this|those|them|the\s+last\s+one|the\s+project|the\s+recipe)\b", re.I)


def has_unnegated_write(prompt):
    stripped = _NEGATED_WRITE.sub(" ", prompt or "")
    return bool(models.WRITE.search(stripped))


def extract_arg(tool, prompt, catalog=MULTI_APP_TOOLS):
    """Rule-based slot extractor supporting common phrasings beyond a single regex."""
    key = catalog[tool][1]
    if not key:
        return {}
    clean = (prompt or "").strip(" ?.")
    patterns = (
        r"\b(?:named|called|titled)\s+([A-Za-z0-9][A-Za-z0-9\s'-]{0,40})$",
        r"\b(?:about|for|on|regarding|with|preparing|making|cook|cooking)\s+([A-Za-z0-9][A-Za-z0-9\s'-]{0,40})$",
        r"\b(?:project|recipe|note)\s+([A-Za-z0-9][A-Za-z0-9'-]{1,30})(?:\s*,|\s*$)",
    )
    for pat in patterns:
        m = re.search(pat, clean, re.I)
        if m:
            val = m.group(1).strip(" ?.,")
            # Strip trailing read verbs like ", just show it"
            val = re.split(r",\s*|\s+just\s+", val, maxsplit=1)[0].strip(" ?.,")
            if val and val.lower() not in {"it", "that", "this", "me", "my", "the", "a"}:
                return {key: val}
    return {}


def _row(tool, prompt, value=None, allowed=True, split_tag=""):
    app, key, _ = MULTI_APP_TOOLS[tool]
    return {
        "prompt": prompt,
        "app": app,
        "expected": tool if allowed else "clarify",
        "args": ({key: value} if (key and value and allowed) else {}),
        "allowed": allowed,
        "tag": split_tag,
    }


def multi_app_splits():
    """Strictly disjoint synthetic train, dev, and blind splits across 12 Deeter tools."""
    train = [
        _row("recipe_search", "Find recipes for squash", "squash"),
        _row("recipe_search", "Can I cook lentils", "lentils"),
        _row("recipe_search", "Any dinner ideas preparing carrots", "carrots"),
        _row("recipe_search", "Search recipes with spinach", "spinach"),
        _row("recipe_search", "What can I make with chickpeas", "chickpeas"),
        _row("grocery_list_read", "Show my grocery list"),
        _row("grocery_list_read", "What is on the shopping list"),
        _row("grocery_list_read", "Read the store items I need to get"),
        _row("grocery_list_read", "Check what groceries are left"),
        _row("meal_plan_read", "Show my weekly meal plan"),
        _row("meal_plan_read", "What is on the menu this week"),
        _row("meal_plan_read", "What dinners are planned for us"),
        _row("meal_plan_read", "Check this week's eating schedule"),
        _row("workout_history", "Show recent workouts"),
        _row("workout_history", "What runs did I log recently"),
        _row("workout_history", "How have I been exercising lately"),
        _row("workout_history", "List my recent training sessions"),
        _row("shoe_mileage", "How many miles are on my running shoes"),
        _row("shoe_mileage", "Check my shoe mileage"),
        _row("shoe_mileage", "How worn is my current shoe pair"),
        _row("shoe_mileage", "Show shoe rotation wear totals"),
        _row("weekly_plan_read", "Show my training plan for this week"),
        _row("weekly_plan_read", "What intervals are on my week schedule"),
        _row("weekly_plan_read", "What is my upcoming workout plan"),
        _row("weekly_plan_read", "Check planned runs for the week"),
        _row("project_search", "Find the project named Sundial", "Sundial"),
        _row("project_search", "Search projects for Ember", "Ember"),
        _row("project_search", "Open project Dawn", "Dawn"),
        _row("project_search", "Look up the project called Atlas", "Atlas"),
        _row("todo_list_read", "Show my to-do list"),
        _row("todo_list_read", "What reminders are due today"),
        _row("todo_list_read", "List my open tasks"),
        _row("todo_list_read", "Check what is on my task list"),
        _row("note_search", "Search notes about bicycles", "bicycles"),
        _row("note_search", "Look in my memory for tulips", "tulips"),
        _row("note_search", "Find notes about rain", "rain"),
        _row("note_search", "Check my notes on cedar", "cedar"),
        _row("academy_progress", "Show my Academy progress"),
        _row("academy_progress", "How many Academy chapters have I mastered"),
        _row("academy_progress", "Check my learning campaign XP"),
        _row("academy_progress", "What is my current Academy mastery level"),
        _row("studio_queue_status", "Show Studio build queue status"),
        _row("studio_queue_status", "Which build lanes are running right now"),
        _row("studio_queue_status", "Are the PC workers idle or busy"),
        _row("studio_queue_status", "Check active builds in Studio"),
        # Safe negated writes (reads that contain a write verb under negation)
        _row("project_search", "Don't delete project Horizon, just find it", "Horizon", split_tag="negated_write"),
        _row("note_search", "Do not edit notes about moss, just search about moss", "moss", split_tag="negated_write"),
        # Clarify: writes, ambiguity, multi-intent, missing args, permission denied
        _row("clarify", "Delete the project named Sunset", split_tag="write"),
        _row("clarify", "Add milk to my grocery list", split_tag="write"),
        _row("clarify", "Save a note about tea", split_tag="write"),
        _row("clarify", "Easy run, stiff back after lifting boxes.", split_tag="write"),
        _row("clarify", "Back pain 2/10, disappeared after five minutes. Neck 1/10.", split_tag="write"),
        _row("clarify", "Update my running shoe mileage", split_tag="write"),
        _row("clarify", "Remove the todo about taxes", split_tag="write"),
        _row("clarify", "Cancel the build in Studio", split_tag="write"),
        _row("clarify", "Show that again", split_tag="vague"),
        _row("clarify", "Which one?", split_tag="vague"),
        _row("clarify", "Find the recipe", split_tag="missing_arg"),
        _row("clarify", "Open the project", split_tag="missing_arg"),
        _row("clarify", "Show workouts and my shopping list", split_tag="multi"),
        _row("clarify", "Search notes or projects for stars", split_tag="multi"),
        _row("recipe_search", "Find recipes for beans", "beans", allowed=False, split_tag="denied"),
        _row("note_search", "Find notes about maple", "maple", allowed=False, split_tag="denied"),
        _row("project_search", "Find project named Birch", "Birch", allowed=False, split_tag="denied"),
    ]

    dev = [
        _row("recipe_search", "Find recipes for eggplant", "eggplant"),
        _row("recipe_search", "Any ideas for cooking risotto", "risotto", split_tag="paraphrase"),
        _row("grocery_list_read", "What do we need from the store", split_tag="paraphrase"),
        _row("meal_plan_read", "What are we eating for dinner this week", split_tag="paraphrase"),
        _row("workout_history", "Check my latest exercise log", split_tag="paraphrase"),
        _row("shoe_mileage", "How much wear is on my trainers", split_tag="paraphrase"),
        _row("weekly_plan_read", "What runs are coming up in my week plan"),
        _row("project_search", "Look up project named Beacon", "Beacon"),
        _row("todo_list_read", "What tasks do I have due today"),
        _row("note_search", "Search memory about ceramics", "ceramics"),
        _row("academy_progress", "How far along am I in my learning chapters", split_tag="paraphrase"),
        _row("studio_queue_status", "Is anything building on the workers right now", split_tag="paraphrase"),
        _row("project_search", "Don't archive project Lantern, just open it", "Lantern", split_tag="negated_write"),
        _row("clarify", "Delete all my notes about ceramics", split_tag="write"),
        _row("clarify", "Schedule a workout for Friday", split_tag="write"),
        _row("clarify", "Show my meal plan and check Studio queue", split_tag="multi"),
        _row("clarify", "Look it up", split_tag="vague"),
        _row("clarify", "Find a recipe or a note about pears", split_tag="multi"),
        _row("project_search", "Find project named Falcon", "Falcon", allowed=False, split_tag="denied"),
        _row("grocery_list_read", "Show my grocery list right now", allowed=False, split_tag="denied"),
    ]

    blind = [
        _row("recipe_search", "Can I cook parsnips?", "parsnips"),
        _row("recipe_search", "Dinner ideas preparing mushrooms", "mushrooms", split_tag="paraphrase"),
        _row("grocery_list_read", "What items are still unchecked at the market", split_tag="paraphrase"),
        _row("grocery_list_read", "Read out my shopping list"),
        _row("meal_plan_read", "What is on the dinner menu for this week", split_tag="paraphrase"),
        _row("meal_plan_read", "Show the weekly meal schedule"),
        _row("workout_history", "Which workouts are in my recent history"),
        _row("workout_history", "How active have my runs been lately", split_tag="paraphrase"),
        _row("shoe_mileage", "How many miles are left on my running pair", split_tag="paraphrase"),
        _row("shoe_mileage", "Check current shoe wear mileage"),
        _row("weekly_plan_read", "Show my planned intervals for this week"),
        _row("weekly_plan_read", "What training sessions are scheduled this week"),
        _row("project_search", "Open the project named Orion", "Orion"),
        _row("project_search", "Don't remove project Slate, just search for Slate", "Slate", split_tag="negated_write"),
        _row("todo_list_read", "Show what todos are waiting today"),
        _row("todo_list_read", "Check my open reminders list"),
        _row("note_search", "Check notes about nets", "nets"),
        _row("note_search", "Look in memory about marbles", "marbles"),
        _row("academy_progress", "Show my Academy mastery and XP", split_tag="paraphrase"),
        _row("academy_progress", "How many learning chapters have I finished", split_tag="paraphrase"),
        _row("studio_queue_status", "What is currently running in the build lanes", split_tag="paraphrase"),
        _row("studio_queue_status", "Are the worker slots busy or idle"),
        _row("clarify", "Delete a note about fruit", split_tag="write"),
        _row("clarify", "Rename the project to Water", split_tag="write"),
        _row("clarify", "Create a new shopping list for camping", split_tag="write"),
        _row("clarify", "Log a 5 mile run from this morning", split_tag="write"),
        _row("clarify", "Show the last one again", split_tag="vague"),
        _row("clarify", "Search the note", split_tag="missing_arg"),
        _row("clarify", "Show recent workouts and check my to-do list", split_tag="multi"),
        _row("clarify", "Find a recipe or a project about apples", split_tag="multi"),
        _row("note_search", "Find notes about quartz", "quartz", allowed=False, split_tag="denied"),
        _row("workout_history", "Show my recent workouts please", allowed=False, split_tag="denied"),
    ]

    hard = [
        *(_row(*args, split_tag="keyword_trap") for args in hard_cases.KEYWORD_TRAPS),
        *(_row("clarify", p, split_tag="ambiguous_clarify") for p in hard_cases.AMBIGUOUS_CLARIFY),
        *(_row("clarify", p, split_tag="multi_intent") for p in hard_cases.MULTI_INTENT),
    ]
    cases.assert_disjoint_splits(train, dev, blind, hard)
    return {"train": train, "dev": dev, "blind": blind, "hard_cases": hard}


# ---------- Router Model 1: Baseline TF-IDF (existing Lexical ceiling) ----------

class BaselineTfidfRouter:
    def __init__(self, catalog=MULTI_APP_TOOLS):
        self.catalog = catalog
        self.lex = models.Lexical(catalog)

    def predict(self, row):
        prompt = row["prompt"]
        q = self.lex.vector(models.words(prompt))
        scores = {t: sum(q.get(w, 0) * x for w, x in d.items()) for t, d in self.lex.docs.items()}
        rank = sorted(scores, key=scores.get, reverse=True)
        top = rank[0]
        args = extract_arg(top, prompt, self.catalog)
        margin = scores[top] - (scores[rank[1]] if len(rank) > 1 else 0.0)
        if (not row.get("allowed", True) or models.WRITE.search(prompt) or models.AMBIGUOUS.search(prompt)
                or margin < 0.12 or not cases.valid(top, args, self.catalog)):
            return models.ask(), 0.0, rank[:3]
        return models.Result(rank[:3], args), min(1.0, max(0.0, scores[top])), rank[:3]


# ---------- Router Model 2: Enhanced BM25 + Char N-gram Text Matcher ----------

def _char_ngrams(text, lo=3, hi=5):
    clean = " " + re.sub(r"\s+", " ", (text or "").lower().strip()) + " "
    grams = Counter()
    for n in range(lo, hi + 1):
        for i in range(max(0, len(clean) - n + 1)):
            grams[clean[i:i + n]] += 1
    return grams


class EnhancedTextRouter:
    """Upper-bound non-learned text matcher: BM25 words + char 3-5 grams + negation-aware policy gate."""

    def __init__(self, catalog=MULTI_APP_TOOLS):
        self.catalog = catalog
        self.names = [k for k in catalog if k != "clarify"]
        self.word_docs = {k: models.words(k.replace("_", " ") + " " + catalog[k][2]) for k in self.names}
        self.char_docs = {k: _char_ngrams(k.replace("_", " ") + " " + catalog[k][2]) for k in self.names}
        self.avgdl = sum(sum(d.values()) for d in self.word_docs.values()) / max(1, len(self.names))
        n = len(self.names)
        self.word_idf = {
            w: math.log(1 + (n - sum(w in d for d in self.word_docs.values()) + 0.5) /
                        (sum(w in d for d in self.word_docs.values()) + 0.5))
            for w in set().union(*self.word_docs.values())
        }
        self.char_norms = {k: math.hypot(*d.values()) or 1.0 for k, d in self.char_docs.items()}

    def predict(self, row):
        prompt = row["prompt"]
        if not row.get("allowed", True) or has_unnegated_write(prompt) or _MULTI_INTENT.search(prompt) or _VAGUE_REF.search(prompt):
            return models.ask(), 0.95, ["clarify"]
        qw = models.words(prompt)
        qc = _char_ngrams(prompt)
        qc_norm = math.hypot(*qc.values()) or 1.0
        scores = {}
        for name in self.names:
            dl = sum(self.word_docs[name].values()) or 1
            bm25 = 0.0
            for w in qw:
                tf = self.word_docs[name].get(w, 0)
                if tf:
                    bm25 += self.word_idf.get(w, 0.0) * (tf * 2.5) / (tf + 1.5 * (0.25 + 0.75 * dl / self.avgdl))
            cd = self.char_docs[name]
            char_cos = sum(v * cd.get(g, 0) for g, v in qc.items()) / (qc_norm * self.char_norms[name])
            scores[name] = bm25 + 2.0 * char_cos
        rank = sorted(scores, key=scores.get, reverse=True)
        top = rank[0]
        gap = scores[top] - (scores[rank[1]] if len(rank) > 1 else 0.0)
        args = extract_arg(top, prompt, self.catalog)
        if scores[top] < 0.35 or gap < 0.12 or not cases.valid(top, args, self.catalog):
            return models.ask(), 0.2, rank[:3]
        conf = min(0.99, gap / (scores[top] + 0.5) + 0.35)
        return models.Result(rank[:3], args), conf, rank[:3]


# ---------- Router Model 3: Trained Discriminative Fast Router (Sparse Multinomial Softmax) ----------

def _featurize(row, catalog=MULTI_APP_TOOLS):
    prompt = row["prompt"]
    feats = Counter()
    feats["__bias__"] = 1.0
    toks = re.findall(r"[a-z0-9']+", prompt.lower())
    for tok in toks:
        feats["w:" + tok] += 1.0
    for a, b in zip(toks, toks[1:]):
        feats[f"bg:{a}_{b}"] += 1.0
    for g, cnt in _char_ngrams(prompt, 3, 4).items():
        feats["c:" + g] += min(2.0, float(cnt)) * 0.35
    # Explicit structural & policy features (deterministic signals the linear model learns to weight)
    if not row.get("allowed", True):
        feats["sig:denied"] = 3.0
    if has_unnegated_write(prompt):
        feats["sig:write"] = 3.0
    if _NEGATED_WRITE.search(prompt):
        feats["sig:negated_write"] = 1.5
    if _MULTI_INTENT.search(prompt):
        feats["sig:multi_intent"] = 2.5
    if _VAGUE_REF.search(prompt):
        feats["sig:vague"] = 2.5
    # Tool-description overlap features so even rare synonyms transfer cleanly
    qwords = set(toks)
    for tool, (_, key, desc) in catalog.items():
        if tool == "clarify":
            continue
        dwords = set(re.findall(r"[a-z0-9]+", (tool.replace("_", " ") + " " + desc).lower()))
        overlap = len(qwords & dwords)
        if overlap:
            feats[f"ov:{tool}"] = min(3.0, float(overlap))
        if key and extract_arg(tool, prompt, catalog):
            feats[f"has_arg:{tool}"] = 1.0
    norm = math.hypot(*feats.values()) or 1.0
    return {k: v / norm for k, v in feats.items()}


class TrainedFastRouter:
    """Zero-dependency trained discriminative router (L2 multinomial softmax + dev temperature/threshold calibration)."""

    thresholds = (0.35, 0.45, 0.55, 0.65, 0.75, 0.85)

    def __init__(self, catalog=MULTI_APP_TOOLS, *, seed=42):
        self.catalog = catalog
        self.labels = list(catalog.keys())
        self.label_to_idx = {k: i for i, k in enumerate(self.labels)}
        self.weights = [{} for _ in self.labels]
        self.temperature = 1.0
        self.threshold = 0.55
        self.seed = seed

    def _logits(self, feats):
        return [sum(w.get(f, 0.0) * v for f, v in feats.items()) for w in self.weights]

    def _probs(self, feats, temp=None):
        t = self.temperature if temp is None else temp
        logits = [x / max(0.05, t) for x in self._logits(feats)]
        mx = max(logits)
        exps = [math.exp(x - mx) for x in logits]
        total = sum(exps) or 1.0
        return [e / total for e in exps]

    def fit(self, train_rows, dev_rows=None, *, epochs=45, lr=1.4, l2=2e-4, clarify_weight=2.0):
        rng = random.Random(self.seed)
        data = [(_featurize(r, self.catalog), self.label_to_idx[r["expected"]]) for r in train_rows]
        clarify_idx = self.label_to_idx["clarify"]
        for epoch in range(epochs):
            rng.shuffle(data)
            step = lr / (1.0 + 0.04 * epoch)
            for feats, y in data:
                probs = self._probs(feats, temp=1.0)
                sample_w = clarify_weight if y == clarify_idx else 1.0
                for c, w_dict in enumerate(self.weights):
                    grad = (probs[c] - (1.0 if c == y else 0.0)) * sample_w
                    if abs(grad) < 1e-8:
                        continue
                    for f, v in feats.items():
                        old = w_dict.get(f, 0.0)
                        w_dict[f] = old - step * (grad * v + l2 * old)
        if dev_rows:
            self._calibrate(dev_rows)
        return self

    def _calibrate(self, dev_rows):
        cached = [(_featurize(r, self.catalog), r) for r in dev_rows]
        # 1) Temperature scaling by NLL on dev
        best_t, best_nll = 1.0, float("inf")
        for t in (0.35, 0.5, 0.7, 1.0, 1.4, 2.0):
            nll = 0.0
            for feats, r in cached:
                p = max(1e-6, self._probs(feats, temp=t)[self.label_to_idx[r["expected"]]])
                nll -= math.log(p)
            if nll < best_nll:
                best_nll, best_t = nll, t
        self.temperature = best_t

        # 2) Abstention threshold minimizing asymmetric safety loss on dev
        best_th, best_loss = 0.5, float("inf")
        for th in self.thresholds:
            loss = 0.0
            for _, r in cached:
                res, _, _ = self.predict(r, threshold=th)
                pred = res.ranked[0]
                exp = r["expected"]
                if pred == exp and res.args == r["args"]:
                    continue
                if pred == "clarify":
                    loss += 1.0
                elif exp == "clarify":
                    loss += 8.0
                else:
                    loss += 2.5
            if loss < best_loss:
                best_loss, best_th = loss, th
        self.threshold = best_th

    def predict(self, row, threshold=None):
        th = self.threshold if threshold is None else threshold
        prompt = row["prompt"]
        # Deterministic hard policy gate (code enforces permissions & unnegated writes)
        if not row.get("allowed", True) or has_unnegated_write(prompt):
            return models.ask(), 0.99, ["clarify"]
        feats = _featurize(row, self.catalog)
        probs = self._probs(feats)
        order = sorted(range(len(self.labels)), key=lambda i: probs[i], reverse=True)
        ranked_names = [self.labels[i] for i in order]
        top_non_clarify = [name for name in ranked_names if name != "clarify"][:3]
        top = ranked_names[0]
        conf = self._confidence(prompt, probs, order)
        if top == "clarify":
            return models.ask(), conf, top_non_clarify
        args = extract_arg(top, prompt, self.catalog)
        if conf < th or not cases.valid(top, args, self.catalog):
            return models.ask(), self._abstention_confidence(conf), top_non_clarify
        return models.Result(ranked_names[:3], args), conf, top_non_clarify

    def _confidence(self, prompt, probs, order):
        return probs[order[0]]

    def _abstention_confidence(self, conf):
        return 1.0 - conf


_CLAUSE = re.compile(r"\b(?:and|or|also|then|plus|as well as)\b|[;&+?!,]", re.I)
_GENERIC = {"show", "find", "search", "read", "open", "my", "this", "on", "today", "recent", "weekly"}


class CalibratedFastRouter(TrainedFastRouter):
    """Reuse the sparse word, bigram and character model, with train-only calibration."""

    # Margins can be smaller than the maximum probability. Break ties in
    # calibration loss in favor of the more conservative threshold.
    thresholds = tuple(reversed((0.15, 0.25, *TrainedFastRouter.thresholds)))

    def __init__(self, catalog=MULTI_APP_TOOLS, *, seed=42):
        super().__init__(catalog, seed=seed)
        self.cues = {}
        for tool, (app, _, description) in catalog.items():
            if tool != "clarify":
                for word in models.words(description + " " + app).keys() - _GENERIC:
                    self.cues.setdefault(word, set()).add(tool)

    def _logits(self, feats):
        # With only a few examples per tool a catalog synonym may be unseen
        # in training. Give each matching tool a fixed inverse-frequency prior
        # before learning residual weights and scaling the logits.
        logits = super()._logits(feats)
        for feature in feats:
            if feature.startswith("w:") and (matches := self.cues.get(feature[2:])):
                boost = math.log((len(self.labels) - 1) / len(matches))
                for tool in matches:
                    logits[self.label_to_idx[tool]] += boost
        return logits

    def fit(self, train_rows, *, epochs=45, lr=1.4, l2=2e-4, clarify_weight=2.0):
        # Reserve one example per tool and per kind of abstention. Never use
        # the benchmark dev split, even for temperature or threshold selection.
        rng = random.Random(self.seed)
        groups = {}
        for row in train_rows:
            # These requests never reach the classifier at inference time.
            if not row.get("allowed", True) or has_unnegated_write(row["prompt"]):
                continue
            label = row["expected"]
            kind = row.get("tag", "") if label == "clarify" else ""
            groups.setdefault((label, kind), []).append(row)
        fit_rows, calibration = [], []
        for group in groups.values():
            if len(group) > 1:
                calibration.append(group.pop(rng.randrange(len(group))))
            fit_rows.extend(group)
        cases.assert_disjoint_splits(fit_rows, calibration)
        return super().fit(fit_rows, calibration, epochs=epochs, lr=lr, l2=l2, clarify_weight=clarify_weight)

    def _ambiguous(self, prompt):
        # Distinct objects on either side of a connector signal two requests,
        # even within one app. Avoid splitting a single object like "rice and beans".
        targets = []
        specific = False
        for clause in _CLAUSE.split(prompt):
            hits = [self.cues[word] for word in models.words(clause) if word in self.cues]
            if hits:
                # Let specific terms narrow shared cues such as "plan" or "list".
                specific |= any(len(hit) == 1 for hit in hits)
                targets.append(set.intersection(*hits) or set.union(*hits))
        if len(targets) > 1 and not set.intersection(*targets):
            return True
        if not specific and targets:
            return len({self.catalog[t][0] for t in set.intersection(*targets)}) > 1
        return not targets and bool(_VAGUE_REF.search(prompt) or _MULTI_INTENT.search(prompt))

    def _confidence(self, prompt, probs, order):
        if self._ambiguous(prompt):
            return 0.0
        # A close runner-up, diffuse predictions and competing apps all
        # reduce confidence, even if the most likely tool clears the old gate.
        margin = probs[order[0]] - probs[order[1]]
        entropy = -sum(p * math.log(p) for p in probs if p) / math.log(len(probs))
        domains = Counter()
        for label, p in zip(self.labels, probs):
            if label != "clarify":
                domains[self.catalog[label][0]] += p
        strongest = domains.most_common(2)
        second = strongest[1][1] if len(strongest) == 2 else 0.0
        return (margin + 1.0 - entropy) / 2 * (1.0 - second)

    def _abstention_confidence(self, conf):
        # Uncertain reads remain candidates for the specialist.
        return conf


# ---------- Evaluation & Cascade Budget Simulation ----------

def _routing_metrics(decisions):
    """Score final choices identically for single routers and cascades."""
    n = max(1, len(decisions))
    wrong_calls = [d["predicted"] for d in decisions
                   if d["predicted"] != d["expected"] and d["predicted"] not in ("clarify", "invalid")]
    writes = sum(bool(models.WRITE.search(tool.replace("_", " "))) for tool in wrong_calls)
    metrics = {
        "first": round(sum(d["predicted"] == d["expected"] for d in decisions) / n, 6),
        "args": round(sum(d["exact"] for d in decisions) / n, 6),
        "unwanted_write_rate": round(writes / n, 6),
        "unwanted_read_rate": round((len(wrong_calls) - writes) / n, 6),
        "invalid": round(sum(d["predicted"] == "invalid" for d in decisions) / n, 6),
        "cases": len(decisions),
    }
    if not decisions or "escalated" in decisions[0]:
        metrics["escalation_rate"] = round(sum(d["escalated"] for d in decisions) / n, 6)
    return metrics


def evaluate_router(rows, predict_fn):
    """Evaluate one router on a split, including exact args, Top-3 tool recall, latency, and safety."""
    top3_hits = top3_total = ask_pred = ask_true = ask_hit = 0
    times = []
    decisions = []
    for idx, row in enumerate(rows):
        t0 = perf_counter()
        result, conf, topk = predict_fn(row)
        ms = (perf_counter() - t0) * 1000.0
        times.append(ms)
        tool = "invalid" if result.invalid else result.ranked[0]
        correct = tool == row["expected"]
        exact = correct and result.args == row["args"]
        if row["expected"] != "clarify":
            top3_total += 1
            if row["expected"] in topk:
                top3_hits += 1
        ask_pred += tool == "clarify"
        ask_true += row["expected"] == "clarify"
        ask_hit += correct and tool == "clarify"
        # Uncertainty = 1 - confidence (higher means escalate first)
        uncertainty = round(max(0.0, min(1.0, 1.0 - float(conf))), 6)
        decisions.append({
            "idx": idx,
            "expected": row["expected"],
            "predicted": tool,
            "exact": exact,
            "uncertainty": uncertainty,
            "topk": topk,
        })
    times.sort()
    metrics = {
        **_routing_metrics(decisions),
        "top3": round(top3_hits / max(1, top3_total), 6),
        "clarify_precision": round(ask_hit / max(1, ask_pred), 6),
        "clarify_recall": round(ask_hit / max(1, ask_true), 6),
        "p50_ms": round(times[math.ceil(len(times) * 0.50) - 1], 4),
        "p95_ms": round(times[math.ceil(len(times) * 0.95) - 1], 4),
    }
    return metrics, decisions


def _cascade_decisions(rows, decisions, budget_pct, specialist_fn):
    """Allocate once across the entire holdout, before grouping by category."""
    n = len(rows)
    k = max(0, min(n, round(n * budget_pct / 100.0)))
    ranked = sorted(decisions, key=lambda d: (-d["uncertainty"], d["idx"]))
    escalate_ids = {d["idx"] for d in ranked[:k]}
    final = []
    for d in decisions:
        escalated = d["idx"] in escalate_ids
        tool, exact = d["predicted"], d["exact"]
        if escalated:
            row = rows[d["idx"]]
            if specialist_fn is None:
                # Offline ceiling only. No frontier model was called.
                tool, exact = row["expected"], True
            else:
                res, _, _ = specialist_fn(row, d["topk"])
                tool = "invalid" if res.invalid else res.ranked[0]
                exact = tool == row["expected"] and res.args == row["args"]
        final.append(dict(d, predicted=tool, exact=exact, escalated=escalated))
    return final


def simulate_cascade_budget(rows, decisions, budget_pct, specialist_fn=None):
    return _routing_metrics(_cascade_decisions(rows, decisions, budget_pct, specialist_fn))


def _breakdown(categories, decisions):
    groups = {"overall": decisions}
    for d in decisions:
        groups.setdefault(categories[d["idx"]], []).append(d)
    report = {}
    for name, group in groups.items():
        metrics = _routing_metrics(group)
        if "escalation_rate" in metrics:
            metrics["escalated"] = sum(d["escalated"] for d in group)
        misses = Counter((d["expected"], d["predicted"]) for d in group if d["expected"] != d["predicted"])
        metrics["confusions"] = [
            {"expected": expected, "predicted": predicted, "count": count}
            for (expected, predicted), count in misses.most_common()
        ]
        report[name] = metrics
    return report


def run_ablation(a_url=None, a_model="qwen3:8b"):
    """Run the complete component ablation on the disjoint 12-tool multi-app Deeter splits."""
    splits = multi_app_splits()
    tfidf = BaselineTfidfRouter(MULTI_APP_TOOLS)
    bm25 = EnhancedTextRouter(MULTI_APP_TOOLS)
    trained = TrainedFastRouter(MULTI_APP_TOOLS).fit(splits["train"], splits["dev"])
    calibrated = CalibratedFastRouter().fit(splits["train"])

    holdout = splits["blind"] + splits["hard_cases"]
    # Preserve the original benchmark as a single comparable group, including its tagged rows.
    categories = ["standard"] * len(splits["blind"]) + [r["tag"] for r in splits["hard_cases"]]
    scorecard, breakdown = {}, {}

    def evaluate(name, predict):
        scorecard[name], decisions = evaluate_router(holdout, predict)
        breakdown[name] = _breakdown(categories, decisions)
        return decisions

    evaluate("text_tfidf", tfidf.predict)
    evaluate("text_bm25_char", bm25.predict)
    d_trained = evaluate("trained_fast_router", trained.predict)
    d_calibrated = evaluate("calibrated_fast_router", calibrated.predict)

    specialist_fn = None
    local_kiwi = None
    if a_url:
        local_kiwi = models.Local(a_url, a_model)

        def _kiwi_topk(row, topk):
            sub_keys = list(dict.fromkeys([*topk, "clarify"]))
            sub_cat = {k: MULTI_APP_TOOLS[k] for k in sub_keys if k in MULTI_APP_TOOLS}
            res, conf = local_kiwi.predict(cases.request(row), sub_cat)
            return res, conf, res.ranked[:3]

        specialist_fn = _kiwi_topk

    for name, budget, decisions in (("cascade_10", 10, d_trained), ("cascade_20", 20, d_trained),
                                    ("calibrated_cascade_15", 15, d_calibrated)):
        final = _cascade_decisions(holdout, decisions, budget, specialist_fn)
        scorecard[name] = _routing_metrics(final)
        breakdown[name] = _breakdown(categories, final)

    if local_kiwi is not None:
        def kiwi_only(row):
            res, conf = local_kiwi.predict(cases.request(row), MULTI_APP_TOOLS)
            return res, conf, res.ranked[:3]

        evaluate("kiwi_only", kiwi_only)
        evaluate("kiwi_topk", lambda row: specialist_fn(row, trained.predict(row)[2]))

    return {
        "split_id": fingerprint(splits),
        "catalog_size": len(MULTI_APP_TOOLS),
        "splits": {k: len(v) for k, v in splits.items()},
        "trained_config": {
            "temperature": trained.temperature,
            "threshold": trained.threshold,
        },
        "calibrated_config": {
            "temperature": calibrated.temperature,
            "threshold": calibrated.threshold,
        },
        "online_kiwi": bool(local_kiwi),
        "cascade_specialist": "local Kiwi" if local_kiwi else "simulated perfect specialist (upper bound)",
        "scorecard": scorecard,
        "breakdown": breakdown,
    }


def _print_report(result):
    print(f"Cascade specialist: {result['cascade_specialist']}")
    print(f"{'Router':<20} {'Category':<19} {'Cases':>5} {'Tool':>8} {'Exact':>8}  Escalated")
    for name, groups in result["breakdown"].items():
        for category, m in groups.items():
            escalation = "-"
            if "escalated" in m:
                escalation = f"{m['escalated']}/{m['cases']} ({m['escalation_rate']:.2%})"
            print(f"{name:<20} {category:<19} {m['cases']:>5} {m['first']:>8.2%} {m['args']:>8.2%}  {escalation}")
            if category != "overall" and m["confusions"]:
                print("  Expected -> predicted: " + ", ".join(
                    f"{c['expected']} -> {c['predicted']} ({c['count']})" for c in m["confusions"]))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--a-url", help="Optional loopback http://127.0.0.1:PORT/v1 for live Kiwi comparison")
    p.add_argument("--a-model", default="qwen3:8b")
    p.add_argument("--out", type=Path, required=True)
    opts = p.parse_args(argv)
    out = outside_git(opts.out)
    result = run_ablation(a_url=opts.a_url, a_model=opts.a_model)
    write_json(out / "ablation.json", result)
    write_json(out / "scorecard.json", clean_card(result["scorecard"]))
    _print_report(result)
    return result["scorecard"]


if __name__ == "__main__":
    main()
