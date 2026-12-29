"""Studio #421: requests to run an allowlisted recipe on Bertha, and the numeric scorecards that come back.

Only a signed-in admin's POST creates a row (request_run). Bertha's companion collects it on its existing check-in.
Nothing is started by a merge or deploy. A scorecard is a flat dict of recipe-section -> metric -> number: anything
else (text, paths, nested data) is dropped before it is stored.
"""

import json
import math
import re
import secrets
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from .lab_recipes import FAMILIES, RECIPES, recipe, recipe_version

ACTIVE = ("queued", "running")
STATES = ("queued", "running", "completed", "stopped", "failed")
STALE_QUEUE_SECONDS = 6 * 3600
KEY = re.compile(r"[A-Za-z0-9_.\-/ ]{1,40}")
SCHEMA = """CREATE TABLE IF NOT EXISTS lab_runs (
    id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, recipe TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued',
    stage TEXT DEFAULT '', progress INTEGER DEFAULT 0, stop_requested INTEGER DEFAULT 0, note TEXT DEFAULT '',
    scorecard TEXT DEFAULT '', created_at REAL, started_at REAL, finished_at REAL,
    version TEXT NOT NULL DEFAULT '')"""


def _when(timestamp):
    if timestamp is None:
        return ""
    local = datetime.fromtimestamp(timestamp, timezone(timedelta(hours=-7)))
    return local.strftime("%b %d, %Y · %I:%M %p AZ")


class Refused(Exception):
    """A run that can't be requested; the message says why."""


def clean_scorecard(card):
    """Keep only {section: {metric: finite number}} with plain short names. Everything else is dropped."""
    out = {}
    if not isinstance(card, dict):
        return out
    for section, metrics in list(card.items())[:12]:
        if not isinstance(section, str) or not KEY.fullmatch(section) or not isinstance(metrics, dict):
            continue
        row = {}
        for name, value in list(metrics.items())[:16]:
            if (isinstance(name, str) and KEY.fullmatch(name) and type(value) in (int, float)
                    and math.isfinite(value)):
                row[name] = round(float(value), 6)
        if row:
            out[section] = row
    return out


class LabStore:
    def __init__(self, db, clock=time.time):
        self.db = db
        self.clock = clock
        self._ready = False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.execute(SCHEMA)
            if "version" not in {r[1] for r in conn.execute("PRAGMA table_info(lab_runs)")}:
                conn.execute("ALTER TABLE lab_runs ADD COLUMN version TEXT NOT NULL DEFAULT ''")
            self.db._commit()
            self._ready = True
        return conn

    def _rows(self, sql, args=()):
        conn = self._conn()
        return [dict(row) for row in conn.execute(sql, args).fetchall()]

    def _public(self, row):
        card = {}
        if row["scorecard"]:
            try:
                card = json.loads(row["scorecard"])
            except ValueError:
                card = {}
        spec = recipe(row["recipe"]) or {}
        return {**row, "label": spec.get("label", row["recipe"]), "family": spec.get("family", ""),
                "when": _when(row["finished_at"] or row["started_at"] or row["created_at"]),
                "scorecard": card, "stop_requested": bool(row["stop_requested"])}

    def request_run(self, user_id, recipe_id):
        spec = recipe(recipe_id)
        if not spec:
            raise Refused("That isn't one of the runs Deeter Lab allows.")
        self.expire_stale()
        if self._rows("SELECT id FROM lab_runs WHERE user_id=? AND state IN ('queued','running')", (user_id,)):
            raise Refused("A run is already queued or running. Wait for it, or stop it first.")
        run_id = secrets.token_hex(8)
        conn = self._conn()
        conn.execute("INSERT INTO lab_runs(id,user_id,recipe,created_at) VALUES (?,?,?,?)",
                     (run_id, user_id, recipe_id, self.clock()))
        self.db._commit()
        return run_id

    def request_stop(self, user_id, run_id):
        rows = self._rows("SELECT * FROM lab_runs WHERE id=? AND user_id=?", (run_id, user_id))
        if not rows or rows[0]["state"] not in ACTIVE:
            raise Refused("That run isn't active.")
        conn = self._conn()
        if rows[0]["state"] == "queued":
            conn.execute("UPDATE lab_runs SET state='stopped',note='Stopped before it started.',finished_at=? "
                         "WHERE id=?", (self.clock(), run_id))
        else:
            conn.execute("UPDATE lab_runs SET stop_requested=1 WHERE id=?", (run_id,))
        self.db._commit()

    def expire_stale(self):
        conn = self._conn()
        conn.execute("UPDATE lab_runs SET state='stopped',note='Bertha never picked it up.',finished_at=? "
                     "WHERE state='queued' AND created_at<?", (self.clock(), self.clock() - STALE_QUEUE_SECONDS))

    def directive(self, user_id):
        """What Bertha's check-in is told: the recipe to start (id only) and any run to stop. Idempotent."""
        self.expire_stale()
        out = {}
        queued = self._rows("SELECT id,recipe FROM lab_runs WHERE user_id=? AND state='queued' "
                            "ORDER BY created_at LIMIT 1", (user_id,))
        if queued:
            out["start"] = {"run": queued[0]["id"], "recipe": queued[0]["recipe"]}
        stops = self._rows("SELECT id FROM lab_runs WHERE user_id=? AND state='running' AND stop_requested=1",
                           (user_id,))
        if stops:
            out["stop"] = [r["id"] for r in stops]
        return out

    def report(self, user_id, event):
        """One event from Bertha: {run, state, stage?, progress?, note?, scorecard?}. Returns True if applied."""
        if not isinstance(event, dict):
            return False
        rows = self._rows("SELECT * FROM lab_runs WHERE id=? AND user_id=?", (str(event.get("run") or ""), user_id))
        state = event.get("state")
        if not rows or rows[0]["state"] not in ACTIVE or state not in ("running", "completed", "stopped", "failed"):
            return False
        stage = str(event.get("stage") or "")[:40] if re.fullmatch(r"[A-Za-z0-9 _.\-/]{0,40}",
                                                                   str(event.get("stage") or "")) else ""
        progress = event.get("progress")
        progress = progress if type(progress) is int and 0 <= progress <= 100 else rows[0]["progress"]
        # Notes are fixed phrases chosen by the companion, never output text.
        note = {"blocked": "Waiting: Bertha's GPU wasn't free.", "missing": "Bertha isn't set up for this run.",
                "timeout": "Stopped at its time limit.", "crashed": "The run ended with an error."}.get(
                    event.get("note"), "")
        card = clean_scorecard(event.get("scorecard")) if state == "completed" else {}
        now = self.clock()
        conn = self._conn()
        if event.get("note") == "blocked":
            # GPU admission has not succeeded. Keep offering the queued job on subsequent check-ins.
            conn.execute("UPDATE lab_runs SET note=? WHERE id=? AND state='queued'", (note, rows[0]["id"]))
        elif state == "running":
            conn.execute("UPDATE lab_runs SET state='running',stage=?,progress=?,note='',started_at=COALESCE(started_at,?) "
                         "WHERE id=?", (stage, progress, now, rows[0]["id"]))
        else:
            version = event.get("version")
            if not isinstance(version, str) or not re.fullmatch("[a-f0-9]{64}", version):
                version = ""
            if state == "stopped" and not note:
                note = "Stopped by request."
            conn.execute("UPDATE lab_runs SET state=?,stage=?,progress=?,note=?,scorecard=?,finished_at=?,version=? WHERE id=?",
                         (state, stage, 100 if state == "completed" else progress, note,
                          json.dumps(card) if card else "", now, version, rows[0]["id"]))
        self.db._commit()
        return True

    def recent(self, user_id, limit=12):
        self.expire_stale()
        return [self._public(r) for r in self._rows(
            "SELECT * FROM lab_runs WHERE user_id=? ORDER BY created_at DESC LIMIT ?", (user_id, limit))]

    def model_status(self, user_id):
        """Use the latest attempt covering each card, even if it fell off the recent runs list."""
        self.expire_stale()
        rows = self._rows(
            "SELECT * FROM lab_runs WHERE rowid IN (SELECT MAX(rowid) FROM lab_runs WHERE user_id=? "
            "GROUP BY recipe) ORDER BY rowid DESC", (user_id,))
        latest = {r["recipe"]: self._public(r) for r in rows if recipe(r["recipe"])}
        versions = {rid: recipe_version(rid) for rid in latest}

        def status(rid, models):
            run = latest.get(rid, {})
            state = run.get("state", "needs")
            if state == "completed" and (not run["version"] or run["version"] != versions[rid]
                                         or not all(run["scorecard"].get(m) for m in models)):
                state = "needs"
            return {**run, "state": state}

        cards = {}
        for family in FAMILIES:
            for _, _, models in family["choices"]:
                rid = next((key for key in latest if RECIPES[key]["family"] == family["id"]
                            and models[0] in RECIPES[key]["models"]), None)
                cards[models[0]] = status(rid, models)
        counts = Counter(card["state"] for card in cards.values())
        labels = {"needs": "needs run" if counts["needs"] == 1 else "need run", "completed": "trained",
                  "queued": "queued", "running": "running", "failed": "failed", "stopped": "stopped"}
        return {"models": cards, "summary": " · ".join(f"{counts[k]} {v}" for k, v in labels.items() if counts[k]),
                "busy": bool(counts["queued"] or counts["running"]),
                "recipes": {rid: status(rid, spec["models"])["state"] for rid, spec in RECIPES.items()}}

    def latest_cards(self, user_id):
        """{family id: the newest completed scorecard with its recipe label and time}."""
        out = {}
        for row in self._rows("SELECT * FROM lab_runs WHERE user_id=? AND state='completed' AND scorecard!='' "
                              "ORDER BY finished_at DESC", (user_id,)):
            run = self._public(row)
            out.setdefault(run["family"], run)
        return out
