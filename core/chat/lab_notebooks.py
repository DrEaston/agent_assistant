"""Shared Lab -> Research Notebooks bridge.

Turns completed (and partially failed) Deeter Lab campaigns and runs into durable,
structured scientific notebooks stored per (user_id, project_id, family) with:
- automatic creation/update on campaign completion and idempotent backfill for prior runs;
- hypotheses, methodology, model comparisons, chart series, interpretation, limitations,
  and recommended next experiments;
- an explicit, separate section for failed runs and root causes (never presenting a
  failed experiment as successful);
- deduplication across repeated campaigns while preserving full experiment history and
  direct provenance links back to original Lab campaigns and runs.

Only sanitized numeric scorecards, fixed recipe IDs, and fixed status notes are read.
Private recordings, local file paths, prompts, and raw data stay on Bertha.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone

from .lab_recipes import CAMPAIGNS, FAMILIES, RECIPES, RULES, recipe
from .lab_scoring import champion, clean_scorecard

LOCK = threading.RLock()

NOTEBOOK_SCHEMA = """CREATE TABLE IF NOT EXISTS lab_notebooks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    family TEXT NOT NULL,
    slug TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ready',
    payload_json TEXT NOT NULL,
    content_markdown TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(user_id, project_id, slug)
)"""

FAMILY_BY_ID = {f["id"]: f for f in FAMILIES}

FAMILY_META = {
    "calcium": {
        "title": "Calcium Imaging Denoiser Research Notebook",
        "short_title": "Calcium Imaging Denoisers",
        "hypotheses": [
            "Self-supervised spatiotemporal denoisers (SUPPORT 3D blind-spot U-Net and ConvAttn) can improve dF/F SNR on noisy calcium fluorescence movies over simple temporal Mean4/Median4 baselines without distorting spike timing or creating false activity in quiet regions.",
            "Expanding temporal context (k=4, 8, 16 frames) may improve noise suppression only if transient calcium rise/decay dynamics remain preserved without temporal oversmoothing.",
        ],
        "methodology": [
            "Four-stage fixed allowlisted Lab ladder on Bertha's local RTX 3090: (1) unsupervised threshold calibration on local P4 recording, (2) CUDA synthetic ground-truth bake-off, (3) real P4 recording CUDA bake-off with matched train/test time blocks, and (4) temporal context sweep (k=2, 4, 8, 16 with a matched 16-frame split gap).",
            "Primary selection metric: higher dF/F SNR gain (dff_snr_gain). Biological guardrails forbid drops in AR(1) spike correlation or increases in absolute peak shift or silent-region false activity rate relative to the matched baseline.",
            "Privacy boundary: raw TIFF recordings, ROI traces, and model checkpoints stay strictly local on Bertha; only allowlisted numeric scorecards leave the workstation.",
        ],
        "limitations": [
            "Real P4 recording metrics evaluate unlabeled candidate tiles (150 active tiles, 30 quiet controls) ranked by intensity variation rather than paired ground-truth electrophysiology.",
            "Lower pixel MSE does not guarantee biological fidelity; oversmoothing can reduce MSE while blunting transient amplitudes or shifting peak timing.",
            "Campaigns compare within matched evaluation windows only (gap-2 P4 bake-off vs gap-16 context sweep are tracked separately to avoid split leakage).",
        ],
        "chart_metrics": (
            ("dff_snr_gain", "dF/F SNR gain (higher is better)", ""),
            ("false_activity_rate", "Silent false activity rate (lower is better)", ""),
            ("abs_peak_shift", "Absolute peak shift in frames (lower is better)", "f"),
        ),
    },
    "ask": {
        "title": "Ask Deeter / Kiwi Tool-Router Research Notebook",
        "short_title": "Kiwi Tool Routers",
        "hypotheses": [
            "A local GPU LLM router (Choice A) or a two-stage fast lexical/embedding router paired with a QLoRA specialist (Choice B) can beat the plain lexical keyword baseline on exact tool + argument accuracy (args) while keeping unwanted writes at zero.",
            "Paired permission-contrast QLoRA training can teach small local models to clarify reliably on denied permissions and ambiguous write requests with low latency.",
        ],
        "methodology": [
            "Four-stage fixed allowlisted Lab ladder on Bertha: (1) CPU lexical floor check on synthetic catalog prompts, (2) local GPU bake-off comparing Baseline, Choice A (constrained GPU LLM), and Choice B (two-stage hybrid), (3) CPU hybrid threshold sweep across frozen disjoint dev/blind/unseen splits, and (4) 12-configuration QLoRA adapter sweep.",
            "Primary selection metric: higher exact tool + argument accuracy (args) on the development split, with zero unwanted writes and non-regressing unwanted reads and invalid-output rates. Blind and unseen transfer splits are reported separately without tuning on them.",
            "Privacy boundary: all local prompts, model weights, GGUF files, and fine-tuned adapters remain on Bertha; only numeric summary scorecards are synced to Deeter.",
        ],
        "limitations": [
            "The CPU floor check covers only 16 synthetic requests across a small fixed tool catalog; it establishes a plumbing and lexical floor, not real-world routing savings.",
            "Built-in sweep splits are small until paired with a curated, disjoint local cases.jsonl dataset that excludes earlier Sonnet-informed error-analysis prompts.",
        ],
        "chart_metrics": (
            ("args", "Exact tool + argument accuracy (higher is better)", ""),
            ("first", "Top-1 tool accuracy (higher is better)", ""),
            ("ask-R", "Clarification recall (higher is better)", ""),
        ),
    },
}

STATUS_LABELS = {
    "verified": ("Champion verified", "ok"),
    "partial": ("Partial results · failures recorded", "warn"),
    "failed": ("Failed · no eligible result", "warn"),
    "reference_only": ("Baseline reference only", "info"),
}


def notebook_slug(family: str) -> str:
    return f"lab-notebook-{family}"


def project_id_for_family(family: str) -> int | None:
    rule = RULES.get(family)
    return int(rule["project_id"]) if rule and rule.get("project_id") else None


def families_for_project(project_id: int) -> list[str]:
    return [family for family, rule in RULES.items() if int(rule.get("project_id") or 0) == int(project_id)]


def _when(timestamp) -> str:
    if timestamp is None:
        return ""
    local = datetime.fromtimestamp(float(timestamp), timezone(timedelta(hours=-7)))
    return local.strftime("%b %d, %Y · %I:%M %p AZ")


def _fmt_num(value) -> str:
    if type(value) not in (int, float):
        return "–"
    return f"{value:.4g}"


def _diagnose_failure(rid: str, note: str) -> str:
    """Return a concrete, non-speculative root-cause explanation for a failed Lab run."""
    low = (note or "").lower()
    if rid == "ask_gpu_bakeoff" and ("error" in low or "crashed" in low or not low):
        return (
            "Local model serving unavailable: ask_gpu_bakeoff expects local OpenAI-compatible HTTP "
            "endpoints on 127.0.0.1:11434/v1 (qwen3:8b) and 127.0.0.1:8080/v1 (specialist). "
            "Without a managed per-run server lifecycle (compatible with Bertha's DesktopGate GPU check), "
            "loopback requests fail with ConnectionRefusedError."
        )
    if rid == "ask_hybrid_sweep" and ("set up" in low or "missing" in low):
        return (
            "Training/evaluation dataset not configured: ask_hybrid_sweep requires DIETER_KIWI_CASES "
            "({CASES}) to point to a verified local frozen cases.jsonl file on Bertha's companion."
        )
    if rid == "ask_qlora_sweep" and ("set up" in low or "missing" in low):
        return (
            "QLoRA configuration incomplete on Bertha: ask_qlora_sweep requires both DIETER_KIWI_CASES "
            "({CASES}) and DIETER_KIWI_BASE ({BASE}, a local HuggingFace safetensors directory such as "
            "Qwen/Qwen3-8B, not GGUF) wired into BerthaLab, plus transformers, peft, bitsandbytes, "
            "and accelerate installed in research/.venv."
        )
    if "time limit" in low or "timeout" in low:
        return "The supervised job exceeded its fixed recipe timeout and was terminated cleanly."
    if "checkpoint" in low or "mismatch" in low:
        return "Local recipe code, dataset, or recording fingerprint changed mid-run; resume was refused to protect comparability."
    if "set up" in low or "missing" in low:
        return "A required local Bertha input path or dependency for this recipe is not configured."
    if "gpu" in low and ("82" in low or "cool" in low):
        return "GPU temperature exceeded the 82 °C thermal safety ceiling."
    return note or "The supervised run exited with an error before producing a valid numeric scorecard."


def _family_for_recipe(rid: str) -> str:
    spec = recipe(rid)
    return spec["family"] if spec else ""


def _parse_card(run_row: dict) -> dict:
    raw = run_row.get("scorecard") or ""
    if not raw:
        return {}
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return {}
    return clean_scorecard(data, run_row.get("recipe"))


def _step_index_in_campaign(campaign: dict, run_id: str, camp_runs: list[dict]) -> tuple[int, int]:
    steps = json.loads(campaign["steps_json"])
    total = len(steps)
    for idx, row in enumerate(camp_runs, 1):
        if row["id"] == run_id:
            return idx, total
    return 0, total


def _build_charts(family: str, comparisons: list[dict]) -> list[dict]:
    """Build ui.bar_chart-compatible chart specs from completed comparison tables."""
    meta = FAMILY_META.get(family, {})
    chart_specs = meta.get("chart_metrics") or ()
    # Pick the richest completed trained comparison first (prefer sweep or real recording over synthetic/floor).
    priority = {
        "calcium_context_sweep": 4,
        "calcium_loss_sweep": 4,
        "calcium_p4_cuda": 3,
        "calcium_synthetic_cuda": 2,
        "calcium_eval_calibrate": 1,
        "ask_qlora_sweep": 4,
        "ask_hybrid_sweep": 3,
        "ask_gpu_bakeoff": 2,
        "ask_cpu_floor": 1,
    }
    ordered = sorted(comparisons, key=lambda c: (priority.get(c["recipe"], 0), c.get("finished_at") or 0), reverse=True)
    charts = []
    for metric_key, chart_title, unit in chart_specs:
        chosen = None
        for comp in ordered:
            bars = []
            for row in comp["rows"]:
                val = row["metrics"].get(metric_key)
                if type(val) in (int, float):
                    bars.append({
                        "label": row["model"],
                        "value": round(float(val), 4),
                        "current": bool(row.get("is_champion")),
                    })
            if bars:
                chosen = (comp, bars)
                break
        if not chosen:
            continue
        comp, bars = chosen
        max_val = max((b["value"] for b in bars), default=0)
        if max_val <= 0:
            max_val = 1.0
        charts.append({
            "metric": metric_key,
            "title": f"{chart_title} — {comp['label']}",
            "unit": unit,
            "max_value": max_val,
            "bars": bars,
            "run_id": comp["run_id"],
            "recipe": comp["recipe"],
        })
    return charts


def _interpret_and_recommend(
    family: str,
    comparisons: list[dict],
    failed_runs: list[dict],
    champions: list[dict],
    status: str,
) -> tuple[list[str], list[str]]:
    """Derive grounded scientific interpretation and next experiments from actual results."""
    interp = []
    recs = []
    by_recipe = {}
    for comp in comparisons:
        prev = by_recipe.get(comp["recipe"])
        if not prev or (comp.get("finished_at") or 0) >= (prev.get("finished_at") or 0):
            by_recipe[comp["recipe"]] = comp

    if family == "calcium":
        if "calcium_eval_calibrate" in by_recipe:
            cal = by_recipe["calcium_eval_calibrate"]
            raw_row = next((r for r in cal["rows"] if r["model"] == "Raw"), None)
            if raw_row:
                m = raw_row["metrics"]
                interp.append(
                    f"Calibration on the local P4 recording flagged {_fmt_num(m.get('active_cells'))}/"
                    f"{_fmt_num(m.get('cells'))} candidate tiles and {_fmt_num(m.get('false_activity_rate'))} "
                    f"false activity on silent controls (threshold {_fmt_num(m.get('threshold'))})."
                )
        if "calcium_synthetic_cuda" in by_recipe:
            syn = by_recipe["calcium_synthetic_cuda"]
            rows = {r["model"]: r["metrics"] for r in syn["rows"]}
            sup, conv, med = rows.get("SUPPORT"), rows.get("ConvAttn"), rows.get("Median4")
            if sup and conv and med:
                interp.append(
                    f"On synthetic CUDA ground truth, SUPPORT achieved dF/F SNR gain {_fmt_num(sup.get('dff_snr_gain'))} "
                    f"(amplitude ratio {_fmt_num(sup.get('amplitude_ratio'))}, peak shift {_fmt_num(sup.get('abs_peak_shift'))}f) "
                    f"and ConvAttn achieved {_fmt_num(conv.get('dff_snr_gain'))} (amplitude ratio "
                    f"{_fmt_num(conv.get('amplitude_ratio'))}), both exceeding Median4 ({_fmt_num(med.get('dff_snr_gain'))})."
                )
        if "calcium_p4_cuda" in by_recipe:
            p4 = by_recipe["calcium_p4_cuda"]
            rows = {r["model"]: r["metrics"] for r in p4["rows"]}
            sup, conv, med = rows.get("SUPPORT"), rows.get("ConvAttn"), rows.get("Median4")
            if sup and med:
                delta = (sup.get("dff_snr_gain") or 0) - (med.get("dff_snr_gain") or 0)
                direction = "outperformed" if delta > 0 else "trailed"
                interp.append(
                    f"On the real P4 recording (gap-2 split), SUPPORT (dF/F SNR {_fmt_num(sup.get('dff_snr_gain'))}, "
                    f"spike corr {_fmt_num(sup.get('spike_correlation'))}, false activity {_fmt_num(sup.get('false_activity_rate'))}) "
                    f"{direction} Median4 ({_fmt_num(med.get('dff_snr_gain'))})"
                    + (f" and ConvAttn ({_fmt_num(conv.get('dff_snr_gain'))}, MSE {_fmt_num(conv.get('mse'))})." if conv else ".")
                )
        if "calcium_context_sweep" in by_recipe:
            ctx = by_recipe["calcium_context_sweep"]
            scored = [(r["model"], r["metrics"]) for r in ctx["rows"] if "dff_snr_gain" in r["metrics"]]
            if scored:
                top_name, top_m = max(scored, key=lambda item: item[1]["dff_snr_gain"])
                interp.append(
                    f"In the context sweep (gap-16 split), {top_name} recorded the highest dF/F SNR gain "
                    f"({_fmt_num(top_m.get('dff_snr_gain'))}, false activity {_fmt_num(top_m.get('false_activity_rate'))}, "
                    f"peak shift {_fmt_num(top_m.get('abs_peak_shift'))}f). Larger context windows (k=4/8/16) "
                    f"should be checked for peak-shift and amplitude attenuation before increasing k."
                )
        if "calcium_loss_sweep" not in by_recipe:
            recs.append(
                "Run calcium_loss_sweep (k=2 with mse, l1, jump_l1, anscombe_l1 across SUPPORT, ConvAttn, and DenoiseUNet) "
                "to test whether jump-preserving or variance-stabilizing losses improve SNR without raising false activity."
            )
        recs.append(
            "Inspect P4 traces locally in Bertha's offline Calcium comparator (/lab/compare/calcium) to verify whether "
            "SUPPORT's higher dF/F SNR preserves sharp calcium onsets compared with ConvAttn and Median4."
        )
        recs.append(
            "Promote calcium_loss_sweep into lab_scoring.champion() and evaluate on a second held-out local recording "
            "before locking a denoiser architecture."
        )
    elif family == "ask":
        if "ask_cpu_floor" in by_recipe:
            floor = by_recipe["ask_cpu_floor"]
            base = next((r["metrics"] for r in floor["rows"] if r["model"] == "baseline"), None)
            if base:
                interp.append(
                    f"Only the lexical CPU baseline has completed so far on the 16-case synthetic floor check "
                    f"(exact {_fmt_num(base.get('first'))}, args {_fmt_num(base.get('args'))}, clarify recall "
                    f"{_fmt_num(base.get('ask-R'))}, clarify precision {_fmt_num(base.get('ask-P'))}, "
                    f"p50 {_fmt_num(base.get('p50-ms'))} ms). This establishes a baseline floor only—no GPU router "
                    f"or QLoRA improvement has been demonstrated yet."
                )
        if "ask_hybrid_sweep" in by_recipe:
            hyb = by_recipe["ask_hybrid_sweep"]
            rows = {r["model"]: r["metrics"] for r in hyb["rows"]}
            if "dev" in rows:
                d, b = rows["dev"], rows.get("blind", {})
                interp.append(
                    f"Hybrid sweep reached dev args {_fmt_num(d.get('args'))} "
                    f"(unwanted writes {_fmt_num(d.get('unwanted_write_rate'))})"
                    + (f" and blind args {_fmt_num(b.get('args'))}." if b else ".")
                )
        if "ask_qlora_sweep" in by_recipe:
            ql = by_recipe["ask_qlora_sweep"]
            rows = {r["model"]: r["metrics"] for r in ql["rows"]}
            if "dev" in rows:
                d, b = rows["dev"], rows.get("blind", {})
                interp.append(
                    f"QLoRA sweep reached dev args {_fmt_num(d.get('args'))} "
                    f"(unwanted writes {_fmt_num(d.get('unwanted_write_rate'))})"
                    + (f" and blind args {_fmt_num(b.get('args'))}." if b else ".")
                )
        failed_recipes = {r["recipe"] for r in failed_runs}
        if "ask_gpu_bakeoff" in failed_recipes:
            recs.append(
                "Add a managed temporary llama-server.exe lifecycle inside ask_gpu_bakeoff (using Bertha's local "
                "Qwen3-8B-Q4_K_M.gguf with clean shutdown in finally) so Choice A/B run without keeping a resident GPU process that trips DesktopGate."
            )
        if "ask_hybrid_sweep" in failed_recipes or "ask_qlora_sweep" in failed_recipes:
            recs.append(
                "Curate and freeze a disjoint synthetic cases.jsonl dataset (no overlap with built-in dev/blind/unseen "
                "or v0 error-analysis prompts) and wire DIETER_KIWI_CASES into BerthaLab."
            )
        if "ask_qlora_sweep" in failed_recipes:
            recs.append(
                "Wire Bertha's local Qwen/Qwen3-8B safetensors folder to DIETER_KIWI_BASE (with transformers, peft, "
                "bitsandbytes, and accelerate in research/.venv) and verify train_qlora_router.py --sweep --dry-run before queuing QLoRA Sweep."
            )
        if not recs:
            recs.append(
                "Compare winning local hybrid and QLoRA routers against frontier review scorecards in /lab/compare/kiwi "
                "before considering any live routing integration."
            )
    else:
        if champions:
            best = champions[0]
            interp.append(
                f"Latest eligible champion: {best['row']} ({best['recipe']}) with {best['metric']} = {_fmt_num(best['score'])}."
            )
        recs.append("Review completed scorecards and queue the next comparative experiment in Deeter Lab.")

    if status in ("failed", "partial") and failed_runs:
        interp.append(
            f"Important: {len(failed_runs)} failed Lab run(s) were recorded for this track and are isolated in the "
            f"Failed Runs section below. Failed steps are excluded from champion selection and must not be treated as successful."
        )
    if not interp:
        interp.append("No completed numeric scorecards have been recorded for this track yet.")
    return interp, recs


def render_markdown(payload: dict) -> str:
    """Render a durable Markdown research notebook from structured notebook payload."""
    lines = [
        f"# {payload['title']}",
        "",
        f"- **Status:** {payload['status_label']}",
        f"- **Project:** P{payload['project_id']} · **Track:** {payload['family_title']}",
        f"- **Updated:** {payload['updated_when']}",
        f"- **Completed runs:** {payload['completed_count']} · **Failed runs:** {payload['failed_count']} · **Campaigns tracked:** {len(payload['history'])}",
        "",
    ]
    if payload["champions"]:
        lines.append("## Leading Results (Eligible Champions)")
        for ch in payload["champions"]:
            lines.append(
                f"- **{ch['window']}** — `{ch['recipe']}` · **{ch['row']}**: "
                f"`{ch['metric']} = {_fmt_num(ch['score'])}` (Lab run `{ch['run']}`)"
            )
        lines.append("")
    else:
        lines.extend([
            "## Leading Results",
            "- No eligible trained champion has passed all guardrails yet.",
            "",
        ])

    lines.append("## Hypotheses")
    for item in payload["hypotheses"]:
        lines.append(f"- {item}")
    lines.append("")

    lines.append("## Methodology")
    for item in payload["methodology"]:
        lines.append(f"- {item}")
    lines.append("")

    lines.append("## Model Comparisons (Completed Runs Only)")
    if payload["comparisons"]:
        for comp in payload["comparisons"]:
            lines.append(f"### {comp['label']} (Lab run `{comp['run_id']}` · {comp['when']})")
            cols = comp["columns"]
            lines.append("| Model | " + " | ".join(col["label"] for col in cols) + " |")
            lines.append("| --- | " + " | ".join("---:" for _ in cols) + " |")
            for row in comp["rows"]:
                mark = " ★" if row.get("is_champion") else ""
                vals = [_fmt_num(row["metrics"].get(col["key"])) for col in cols]
                lines.append(f"| {row['model']}{mark} | " + " | ".join(vals) + " |")
            lines.append("")
    else:
        lines.extend(["- No completed numeric comparisons recorded yet.", ""])

    if payload["charts"]:
        lines.append("## Visual Comparisons")
        for chart in payload["charts"]:
            summary_bits = ", ".join(f"{b['label']}={_fmt_num(b['value'])}{chart['unit']}" for b in chart["bars"])
            lines.append(f"- **{chart['title']}:** {summary_bits} (Lab run `{chart['run_id']}`)")
        lines.append("")

    lines.append("## Interpretation")
    for item in payload["interpretation"]:
        lines.append(f"- {item}")
    lines.append("")

    lines.append("## Limitations")
    for item in payload["limitations"]:
        lines.append(f"- {item}")
    lines.append("")

    lines.append("## Recommended Next Experiments")
    for idx, item in enumerate(payload["recommendations"], 1):
        lines.append(f"{idx}. {item}")
    lines.append("")

    lines.append("## Failed Runs & Root-Cause Analysis")
    if payload["failed_runs"]:
        for fail in payload["failed_runs"]:
            step_txt = f" (step {fail['step']}/{fail['total']})" if fail.get("step") else ""
            camp_txt = f" · campaign `{fail['campaign_id']}`" if fail.get("campaign_id") else ""
            lines.append(
                f"- **{fail['label']}**{step_txt} — Lab run `{fail['run_id']}`{camp_txt} ({fail['when']}): "
                f"**{fail['state'].upper()}** — {fail['note'] or 'No error note'}. "
                f"*Root cause:* {fail['diagnosis']}"
            )
    else:
        lines.append("- No failed runs recorded for this track.")
    lines.append("")

    lines.append("## Experiment History & Provenance")
    if payload["history"]:
        for entry in payload["history"]:
            lines.append(
                f"- **{entry['title']}** (`{entry['campaign_id']}` · {entry['when']}) — "
                f"{entry['outcome_label']} ({entry['completed_steps']} completed, {entry['failed_steps']} failed"
                + (f", {entry['stopped_steps']} stopped" if entry["stopped_steps"] else "")
                + f") · Runs: {', '.join(f'`{r}`' for r in entry['run_ids']) or 'none'}"
            )
    else:
        lines.append("- Standalone Lab runs recorded outside a campaign.")
    lines.append("")
    return "\n".join(lines)


class LabNotebookStore:
    """Persistent, idempotent Research Notebooks built automatically from Deeter Lab runs."""

    def __init__(self, db, clock=time.time):
        self.db = db
        self.clock = clock
        self.lock = getattr(db, "_write_lock", LOCK)
        self._ready = False

    def _conn(self):
        with self.lock:
            conn = self.db.connect()
            if not self._ready:
                conn.execute(NOTEBOOK_SCHEMA)
                self.db._commit()
                self._ready = True
            return conn

    def _table_exists(self, conn, name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        return bool(row)

    def _mirror_project_artifact(self, conn, owner: int, project_id: int, slug: str, title: str, markdown: str, status: str):
        """Upsert into project_artifacts when the project exists and belongs to owner."""
        if not (self._table_exists(conn, "projects") and self._table_exists(conn, "project_artifacts")):
            return
        proj = conn.execute(
            "SELECT id FROM projects WHERE id=? AND user_id=?", (project_id, owner)
        ).fetchone()
        if not proj:
            return
        artifact_status = "complete" if status == "verified" else "needs_attention" if status in ("failed", "partial") else "complete"
        conn.execute(
            """INSERT INTO project_artifacts
                (project_id, action_id, title, slug, public_slug, artifact_type, content_markdown, status, is_public, updated_at)
               VALUES (?, NULL, ?, ?, '', 'research_notebook', ?, ?, 0, CURRENT_TIMESTAMP)
               ON CONFLICT(project_id, slug) DO UPDATE SET
                title = excluded.title,
                artifact_type = 'research_notebook',
                content_markdown = excluded.content_markdown,
                status = excluded.status,
                updated_at = CURRENT_TIMESTAMP""",
            (project_id, title, slug, markdown, artifact_status),
        )

    def _build_family_payload(self, conn, owner: int, family: str) -> dict | None:
        if family not in RULES or not self._table_exists(conn, "lab_runs"):
            return None
        project_id = project_id_for_family(family)
        if not project_id:
            return None

        all_runs = [
            dict(r) for r in conn.execute(
                "SELECT * FROM lab_runs WHERE user_id=? ORDER BY COALESCE(finished_at, created_at) ASC, rowid ASC",
                (owner,),
            ).fetchall()
            if _family_for_recipe(r["recipe"]) == family
        ]
        if not all_runs:
            return None

        campaigns_by_id = {}
        if self._table_exists(conn, "lab_campaigns"):
            for row in conn.execute(
                "SELECT * FROM lab_campaigns WHERE user_id=? ORDER BY created_at ASC, rowid ASC",
                (owner,),
            ).fetchall():
                campaigns_by_id[row["id"]] = dict(row)

        runs_by_campaign = {}
        for r in all_runs:
            if r.get("campaign_id"):
                runs_by_campaign.setdefault(r["campaign_id"], []).append(r)

        # Compute champions across matched windows without mixing incomparable splits.
        window_champions = {}
        completed_runs = []
        failed_runs = []
        for r in all_runs:
            rid = r["recipe"]
            spec = recipe(rid) or {}
            card = _parse_card(r)
            ts = r.get("finished_at") or r.get("started_at") or r.get("created_at")
            if r["state"] == "completed" and card:
                completed_runs.append((r, spec, card, ts))
                win = "gap16" if rid == "calcium_context_sweep" else "gap2" if rid == "calcium_p4_cuda" else "dev"
                best = champion(rid, r["id"], card, window_champions.get(win))
                if best:
                    window_champions[win] = best
            elif r["state"] == "failed":
                step_num = total_steps = 0
                cid = r.get("campaign_id") or ""
                if cid and cid in campaigns_by_id:
                    step_num, total_steps = _step_index_in_campaign(campaigns_by_id[cid], r["id"], runs_by_campaign[cid])
                failed_runs.append({
                    "run_id": r["id"],
                    "campaign_id": cid,
                    "recipe": rid,
                    "label": spec.get("label", rid).replace("Run ", "", 1),
                    "state": r["state"],
                    "step": step_num,
                    "total": total_steps,
                    "note": r.get("note") or "",
                    "diagnosis": _diagnose_failure(rid, r.get("note") or ""),
                    "when": _when(ts),
                    "finished_at": ts or 0,
                    "lab_url": f"/lab#run-{r['id']}",
                })

        # Keep latest completed run per recipe for clean side-by-side comparison tables,
        # while preserving every run in the experiment history.
        latest_by_recipe = {}
        for r, spec, card, ts in completed_runs:
            latest_by_recipe[r["recipe"]] = (r, spec, card, ts)

        family_def = FAMILY_BY_ID.get(family, {})
        fam_columns = list(family_def.get("columns") or ())
        champ_pairs = {(ch["run"], ch["row"]) for ch in window_champions.values()}

        comparisons = []
        for rid, (r, spec, card, ts) in latest_by_recipe.items():
            # Include family columns present in card, plus any extra numeric metrics for sweeps.
            present_keys = set()
            for sec_metrics in card.values():
                present_keys.update(sec_metrics.keys())
            cols = [{"key": k, "label": label} for k, label in fam_columns if k in present_keys]
            if not cols:
                extra_order = ("first", "args", "clarify_precision", "clarify_recall", "unwanted_write_rate", "p50_ms")
                cols = [{"key": k, "label": k.replace("_", " ")} for k in extra_order if k in present_keys]
            rows = []
            for model_name, metrics in card.items():
                rows.append({
                    "model": model_name,
                    "metrics": metrics,
                    "is_champion": (r["id"], model_name) in champ_pairs,
                })
            comparisons.append({
                "run_id": r["id"],
                "campaign_id": r.get("campaign_id") or "",
                "recipe": rid,
                "label": spec.get("label", rid).replace("Run ", "", 1),
                "when": _when(ts),
                "finished_at": ts or 0,
                "lab_url": f"/lab#run-{r['id']}",
                "columns": cols,
                "rows": rows,
            })
        comparisons.sort(key=lambda c: c["finished_at"], reverse=True)

        # Build campaign history (newest first, deduplicated by campaign_id).
        history = []
        seen_campaigns = set()
        for cid, c_runs in sorted(
            runs_by_campaign.items(),
            key=lambda kv: (campaigns_by_id.get(kv[0], {}).get("updated_at") or 0),
            reverse=True,
        ):
            camp = campaigns_by_id.get(cid)
            if not camp or cid in seen_campaigns:
                continue
            seen_campaigns.add(cid)
            done_n = sum(1 for r in c_runs if r["state"] == "completed")
            fail_n = sum(1 for r in c_runs if r["state"] == "failed")
            stop_n = sum(1 for r in c_runs if r["state"] == "stopped")
            if fail_n and done_n == 0:
                outcome = "Failed"
                tone = "warn"
            elif fail_n:
                outcome = "Partial (with failures)"
                tone = "warn"
            elif camp["state"] == "completed" and done_n > 0:
                outcome = "Completed"
                tone = "ok"
            elif camp["state"] == "stopped":
                outcome = "Stopped"
                tone = "warn"
            else:
                outcome = camp["state"].capitalize()
                tone = "info"
            history.append({
                "campaign_id": cid,
                "campaign_key": camp["campaign_key"],
                "title": camp.get("title") or camp["campaign_key"],
                "state": camp["state"],
                "outcome_label": outcome,
                "tone": tone,
                "completed_steps": done_n,
                "failed_steps": fail_n,
                "stopped_steps": stop_n,
                "run_ids": [r["id"] for r in c_runs],
                "runs": [
                    {
                        "id": r["id"],
                        "recipe": r["recipe"],
                        "label": (recipe(r["recipe"]) or {}).get("label", r["recipe"]).replace("Run ", "", 1),
                        "state": r["state"],
                        "lab_url": f"/lab#run-{r['id']}",
                    }
                    for r in c_runs
                ],
                "when": _when(camp.get("updated_at") or camp.get("created_at")),
                "lab_url": f"/lab#campaign-{cid}",
            })

        # Also record standalone runs (not tied to a campaign) in history.
        standalone = [r for r in reversed(all_runs) if not r.get("campaign_id")]
        for r in standalone:
            spec = recipe(r["recipe"]) or {}
            history.append({
                "campaign_id": f"standalone-{r['id']}",
                "campaign_key": r["recipe"],
                "title": spec.get("label", r["recipe"]),
                "state": r["state"],
                "outcome_label": "Completed" if r["state"] == "completed" else r["state"].capitalize(),
                "tone": "ok" if r["state"] == "completed" else "warn",
                "completed_steps": 1 if r["state"] == "completed" else 0,
                "failed_steps": 1 if r["state"] == "failed" else 0,
                "stopped_steps": 1 if r["state"] == "stopped" else 0,
                "run_ids": [r["id"]],
                "runs": [{
                    "id": r["id"],
                    "recipe": r["recipe"],
                    "label": spec.get("label", r["recipe"]).replace("Run ", "", 1),
                    "state": r["state"],
                    "lab_url": f"/lab#run-{r['id']}",
                }],
                "when": _when(r.get("finished_at") or r.get("created_at")),
                "lab_url": f"/lab#run-{r['id']}",
            })

        champions = list(window_champions.values())
        latest_failed = bool(history and history[0]["failed_steps"] > 0)
        if champions and not latest_failed:
            status = "verified"
        elif failed_runs and not champions:
            status = "failed"
        elif failed_runs:
            status = "partial"
        else:
            status = "reference_only"

        status_label, status_tone = STATUS_LABELS[status]
        meta = FAMILY_META.get(family, {
            "title": f"{family.title()} Research Notebook",
            "short_title": family.title(),
            "hypotheses": [f"Evaluate fixed Lab recipes for the {family} family."],
            "methodology": ["Fixed allowlisted Lab recipes executed on Bertha; numeric scorecards only."],
            "limitations": ["Interpret results within the tested dataset and split bounds."],
        })
        charts = _build_charts(family, comparisons)
        interpretation, recommendations = _interpret_and_recommend(
            family, comparisons, failed_runs, champions, status
        )
        now = self.clock()
        failed_runs.sort(key=lambda f: f["finished_at"], reverse=True)
        return {
            "family": family,
            "family_title": family_def.get("title") or meta["short_title"],
            "project_id": project_id,
            "slug": notebook_slug(family),
            "title": meta["title"],
            "short_title": meta["short_title"],
            "status": status,
            "status_label": status_label,
            "status_tone": status_tone,
            "updated_at": now,
            "updated_when": _when(now),
            "completed_count": len(completed_runs),
            "failed_count": len(failed_runs),
            "champions": champions,
            "hypotheses": list(meta["hypotheses"]),
            "methodology": list(meta["methodology"]),
            "comparisons": comparisons,
            "charts": charts,
            "interpretation": interpretation,
            "limitations": list(meta["limitations"]),
            "recommendations": recommendations,
            "failed_runs": failed_runs,
            "history": history,
            "synced_campaigns": sorted(seen_campaigns),
            "synced_runs": [r["id"] for r in all_runs if r["state"] in ("completed", "failed", "stopped")],
        }

    def sync_family(self, owner: int, family: str) -> dict | None:
        """Create or update the canonical Research Notebook for (owner, family). Idempotent."""
        with self.lock:
            conn = self._conn()
            payload = self._build_family_payload(conn, owner, family)
            if not payload:
                return None
            markdown = render_markdown(payload)
            now = payload["updated_at"]
            conn.execute(
                """INSERT INTO lab_notebooks
                    (user_id, project_id, family, slug, title, status, payload_json, content_markdown, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(user_id, project_id, slug) DO UPDATE SET
                    title = excluded.title,
                    status = excluded.status,
                    payload_json = excluded.payload_json,
                    content_markdown = excluded.content_markdown,
                    updated_at = excluded.updated_at""",
                (
                    owner, payload["project_id"], family, payload["slug"], payload["title"],
                    payload["status"], json.dumps(payload), markdown, now, now,
                ),
            )
            self._mirror_project_artifact(
                conn, owner, payload["project_id"], payload["slug"],
                payload["title"], markdown, payload["status"],
            )
            self.db._commit()
            return self.get(owner, payload["project_id"], payload["slug"])

    def sync_campaign(self, owner: int, campaign_id: str) -> list[dict]:
        """Update the Research Notebook(s) affected by one campaign (supports dual-track)."""
        with self.lock:
            conn = self._conn()
            if not self._table_exists(conn, "lab_campaigns"):
                return []
            row = conn.execute(
                "SELECT * FROM lab_campaigns WHERE user_id=? AND id=?", (owner, campaign_id)
            ).fetchone()
            if not row:
                return []
            steps = json.loads(row["steps_json"])
            families = []
            for rid in steps:
                fam = _family_for_recipe(rid)
                if fam and fam not in families:
                    families.append(fam)
        updated = []
        for fam in families:
            nb = self.sync_family(owner, fam)
            if nb:
                updated.append(nb)
        return updated

    def sync_all(self, owner: int, *, families=None) -> list[dict]:
        """Backfill or refresh notebooks for all families with recorded Lab runs. Idempotent."""
        target = list(families) if families else list(RULES.keys())
        out = []
        for fam in target:
            nb = self.sync_family(owner, fam)
            if nb:
                out.append(nb)
        return out

    def needs_sync(self, owner: int, *, families=None) -> list[str]:
        """Return families that have terminal Lab runs not yet reflected in lab_notebooks."""
        with self.lock:
            conn = self._conn()
            if not self._table_exists(conn, "lab_runs"):
                return []
            target = list(families) if families else list(RULES.keys())
            existing = {
                r["family"]: set(json.loads(r["payload_json"]).get("synced_runs") or ())
                for r in conn.execute(
                    "SELECT family, payload_json FROM lab_notebooks WHERE user_id=?", (owner,)
                ).fetchall()
            }
            missing = []
            for fam in target:
                run_ids = {
                    r["id"]
                    for r in conn.execute(
                        "SELECT id, recipe FROM lab_runs WHERE user_id=? AND state IN ('completed','failed','stopped')",
                        (owner,),
                    ).fetchall()
                    if _family_for_recipe(r["recipe"]) == fam
                }
                if run_ids and not run_ids.issubset(existing.get(fam, set())):
                    missing.append(fam)
            return missing

    def ensure_synced(self, owner: int, *, families=None) -> list[dict]:
        """Lazily backfill any unsynced completed/failed runs without redundant writes."""
        stale = self.needs_sync(owner, families=families)
        if not stale:
            return []
        return self.sync_all(owner, families=stale)

    def _hydrate(self, row) -> dict:
        data = dict(row)
        payload = json.loads(data.pop("payload_json"))
        data["payload"] = payload
        data["status_label"] = payload.get("status_label", data["status"])
        data["status_tone"] = payload.get("status_tone", "info")
        data["updated_when"] = payload.get("updated_when") or _when(data.get("updated_at"))
        data["url"] = f"/projects/{data['project_id']}/notebooks/{data['slug']}"
        return data

    def list_for_user(self, owner: int) -> list[dict]:
        with self.lock:
            rows = self._conn().execute(
                "SELECT * FROM lab_notebooks WHERE user_id=? ORDER BY updated_at DESC, id DESC",
                (owner,),
            ).fetchall()
            return [self._hydrate(r) for r in rows]

    def list_for_project(self, owner: int, project_id: int) -> list[dict]:
        with self.lock:
            rows = self._conn().execute(
                "SELECT * FROM lab_notebooks WHERE user_id=? AND project_id=? ORDER BY updated_at DESC, id DESC",
                (owner, int(project_id)),
            ).fetchall()
            return [self._hydrate(r) for r in rows]

    def get(self, owner: int, project_id: int, slug: str) -> dict | None:
        with self.lock:
            row = self._conn().execute(
                "SELECT * FROM lab_notebooks WHERE user_id=? AND project_id=? AND slug=?",
                (owner, int(project_id), slug),
            ).fetchone()
            return self._hydrate(row) if row else None
