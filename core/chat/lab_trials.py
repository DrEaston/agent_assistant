"""Versioned numeric evidence. Separate acknowledgements never change a Lab run."""
import hashlib
import json
import math
import re

from .lab_recipes import HELDOUT_HYBRID, RECIPES
from .lab_scoring import ADAPT_ARMS, HELDOUT_GROUPS, HYBRID_ARMS, METRICS, BASELINES, TRAINED, RADII, sections

BATCH = 8
MAX_ROWS = 4096
METHODS = BASELINES + TRAINED + ADAPT_ARMS + HYBRID_ARMS  # Append only, preserving stored method indices.
CLIP_RECIPES = {rid for rid, spec in RECIPES.items() if spec["family"] == "calcium"
                and spec["gpu"] and "{P4_MOVIE}" in spec["argv"]}
LOSSES = ("default", "mse", "l1", "jump_l1", "anscombe_l1", "anscombe_mse", "charbonnier_jump", "hybrid_l1")
ARMS = ("independent", "paired")
BACKENDS = ("tfidf", "embedding")
SPLITS = ("dev", "blind", "unseen")
RATES = set("args first top3 ask-R ask-P clarify_precision clarify_recall escalate invalid unwanted_read_rate "
            "unwanted_write_rate escalation_rate pair_accuracy false_activity_rate shifted_rate active_rate".split())
DIGEST = re.compile("[a-f0-9]{64}")
REVISION = re.compile("[a-f0-9]{40}")
BACKUP = {"verified": "Verified", "account": "Paused · wrong account", "privacy": "Paused · check privacy",
          "capacity": "Paused · capacity unknown", "space": "Paused · insufficient space",
          "conflict": "Paused · conflicting files", "corrupt": "Paused · checksum mismatch",
          "missing": "No recoverable files found", "authorization": "Paused · Drive authorization needed",
          "unsafe": "Paused · unsafe files", "retry": "Retry pending"}
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS lab_backup_status (
       user_id INTEGER, run TEXT, status TEXT, shortfall INTEGER, PRIMARY KEY(user_id, run))""",
    """CREATE TABLE IF NOT EXISTS lab_trial_sets (
       user_id INTEGER, run TEXT, revision TEXT, expected INTEGER, complete INTEGER, conflict INTEGER DEFAULT 0,
       PRIMARY KEY(user_id,run))""",
    """CREATE TABLE IF NOT EXISTS lab_trials (
       user_id INTEGER, run TEXT, ordinal INTEGER, evaluation TEXT, position INTEGER, data TEXT,
       PRIMARY KEY(user_id,run,ordinal,evaluation), UNIQUE(user_id,run,position))""",
)


def integer(n, high):
    return type(n) is int and 0 <= n <= high


def numbers(values):
    if not isinstance(values, dict) or not values or not values.keys() <= METRICS:
        return False
    for key, value in values.items():
        low, high = 0, 1 if key in RATES else 1e20
        if key in ("trace_correlation", "spike_correlation"):
            low, high = -1, 1
        if key in ("psnr", "quiet_snr_gain", "dff_snr_gain", "amplitude_ratio"):
            low = -1e20
        if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
            return False
    return True


def valid_row(rid, row):
    if not isinstance(row, dict) or set(row) != {"ordinal", "evaluation", "settings", "metrics", "selected"}:
        return False
    ordinal, group, settings = row["ordinal"], row["evaluation"], row["settings"]
    if not (integer(ordinal, MAX_ROWS - 1) and isinstance(group, str) and isinstance(settings, dict)
            and type(row["selected"]) is bool and numbers(row["metrics"])
            and all(type(v) in (int, float) and 0 <= v <= 1e8 for v in settings.values())):
        return False
    if rid == "ask_qlora_sweep":
        return (ordinal < 12 and group in SPLITS and set(settings) == {"rank", "clarify_weight", "arm", "examples"}
                and settings["rank"] in (8, 16) and settings["clarify_weight"] in (1, 3, 5)
                and integer(settings["arm"], 1) and integer(settings["examples"], 10**7))
    if rid == "ask_hybrid_sweep":
        return (ordinal < 120 and group in SPLITS and (group == "dev" or row["selected"])
                and set(settings) == {"backend", "cosine", "margin", "clarify"} and integer(settings["backend"], 1)
                and all(settings[k] <= 1 for k in ("cosine", "margin", "clarify")))
    if RECIPES[rid]["family"] == "calcium":
        methods = HELDOUT_GROUPS.get(rid, BASELINES + TRAINED)
        if not integer(settings.get("method"), len(METHODS)-1) or METHODS[settings["method"]] not in methods:
            return False
        if rid == "calcium_eval_calibrate":
            return (group == "calibration" and set(settings) == {"radius", "method"}
                    and settings["radius"] in RADII and METHODS[settings["method"]] in BASELINES)
        return (group == "recording" and set(settings) == {"recording", "method", "window", "loss"}
                and integer(settings["recording"], 999) and settings["window"] in (2, 3, 4, 8, 16)
                and integer(settings["loss"], len(LOSSES)-1)
                and (rid == HELDOUT_HYBRID or LOSSES[settings["loss"]] != "hybrid_l1"))
    return not settings and group in sections(rid)


def valid(batch):
    if not isinstance(batch, dict) or set(batch) != {
        "schema", "run", "recipe", "version", "revision", "offset", "total", "complete", "rows"
    }:
        return False
    rid, total, start, rows = (batch[k] for k in ("recipe", "total", "offset", "rows"))
    return (type(batch["schema"]) is int and batch["schema"] == 1 and isinstance(rid, str) and rid in RECIPES
            and isinstance(batch["run"], str) and re.fullmatch("[a-f0-9]{16}", batch["run"]) is not None
            and isinstance(batch["version"], str) and DIGEST.fullmatch(batch["version"]) is not None
            and isinstance(batch["revision"], str) and (batch["revision"] == "" or REVISION.fullmatch(batch["revision"]) is not None)
            and type(batch["complete"]) is bool and integer(total, MAX_ROWS) and integer(start, MAX_ROWS)
            and start < total and start % BATCH == 0 and isinstance(rows, list)
            and len(rows) == min(BATCH, total - start) and all(valid_row(rid, r) for r in rows)
            and len({(r["ordinal"], r["evaluation"]) for r in rows}) == len(rows))


def receipt(batch):
    return hashlib.sha256(json.dumps(batch, sort_keys=True, allow_nan=False).encode()).hexdigest()


def receive(conn, owner, batch):
    if not valid(batch):
        return None
    key = (owner, batch["run"])
    if not conn.execute("SELECT 1 FROM lab_runs WHERE user_id=? AND id=? AND recipe=? AND version=? "
                        "AND state IN ('completed','failed','stopped')", (*key, batch["recipe"], batch["version"])).fetchone():
        return None
    meta = (batch["revision"], batch["total"], batch["complete"])
    conn.execute("INSERT OR IGNORE INTO lab_trial_sets(user_id,run,revision,expected,complete) VALUES(?,?,?,?,?)",
                 (*key, *meta))
    stored = conn.execute("SELECT revision,expected,complete FROM lab_trial_sets WHERE user_id=? AND run=?", key).fetchone()
    incoming = []
    conflict = tuple(stored) != meta
    for pos, row in enumerate(batch["rows"], batch["offset"]):
        values = (row["ordinal"], row["evaluation"], pos, json.dumps(row, sort_keys=True))
        old = conn.execute("SELECT ordinal,evaluation,position,data FROM lab_trials WHERE user_id=? AND run=? "
                           "AND ((ordinal=? AND evaluation=?) OR position=?)", (*key, *values[:3])).fetchone()
        if old and tuple(old) != values:
            conflict = True
        if not old:
            incoming.append((*key, *values))
    if conflict:
        conn.execute("UPDATE lab_trial_sets SET conflict=1 WHERE user_id=? AND run=?", key)
        return "conflict-" + receipt(batch)
    conn.executemany("INSERT INTO lab_trials VALUES(?,?,?,?,?,?)", incoming)
    return receipt(batch)


def for_run(conn, owner, run):
    key = (owner, run)
    meta = conn.execute("SELECT * FROM lab_trial_sets WHERE user_id=? AND run=?", key).fetchone()
    if not meta:
        return None
    rows = [json.loads(r[0]) for r in conn.execute(
        "SELECT data FROM lab_trials WHERE user_id=? AND run=? ORDER BY position", key)]
    status = "Complete" if meta["complete"] and len(rows) == meta["expected"] else "Partial"
    for row in rows:
        settings = row["settings"]
        for name, labels in (("arm", ARMS), ("backend", BACKENDS), ("method", METHODS), ("loss", LOSSES)):
            if name in settings:
                settings[name] = labels[settings[name]]
    return dict(rows=rows, count=len({r["ordinal"] for r in rows}), expected=meta["expected"],
                revision=meta["revision"], status="Conflict" if meta["conflict"] else status)

def valid_backup(data):
    return (isinstance(data, dict) and set(data) - {"clip"} == {"run", "version", "status", "shortfall"}
            and data.get("clip", True) is True
            and isinstance(data["run"], str) and re.fullmatch("[a-f0-9]{16}", data["run"])
            and isinstance(data["version"], str) and DIGEST.fullmatch(data["version"])
            and isinstance(data["status"], str) and data["status"] in BACKUP
            and integer(data["shortfall"], 2**62))


def backup_label(conn, owner, run):
    row = conn.execute("SELECT status,shortfall FROM lab_backup_status WHERE user_id=? AND run=?",
                       (owner, run)).fetchone()
    if not row:
        return "Unverified"
    return BACKUP[row[0]] + (f" · short by {row[1]:,} bytes" if row[1] else "")
