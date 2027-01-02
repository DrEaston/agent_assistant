"""Studio #421: requests to run an allowlisted recipe on Bertha, and the numeric scorecards that come back.

A signed-in admin can queue one run or a finite campaign. Bertha's companion collects it on its existing check-in.
Nothing is started by a merge or deploy. A scorecard is a flat dict of recipe-section -> metric -> number: anything
else (text, paths, nested data) is dropped before it is stored.
"""

import json
import re
import secrets
import threading
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from .lab_crash import describe_crash
from .lab_recipes import CAMPAIGNS, FAMILIES, RECIPES, RULES, recipe, recipe_version
from .lab_scoring import CALIBRATION, champion, clean_scorecard, summary, with_calibration_counts

GPU_WAIT_NOTES = {
    "blocked": "Waiting: Lab couldn't verify GPU readiness.",
    "hot": "Cooling down: GPU above 82 C",
    "memory": "Waiting: under 20 GiB VRAM free.",
    "clients": "Waiting: Lab found a possible competing GPU workload.",
    "activity": "Waiting: GPU or memory load was high in the last Lab sample.",
    "reserved": "Waiting: Bertha's GPU is reserved.",
    "sampling": "Waiting: confirming the GPU is quiet.",
}

ACTIVE = ("queued", "running")
STATES = ("queued", "running", "completed", "stopped", "failed")
STALE_QUEUE_SECONDS = 6 * 3600
LOCK = threading.RLock()
STAGE = re.compile(r"bake-off|train|(?:SUPPORT|ConvAttn) epoch [0-9]{1,4}/[0-9]{1,4}")
CAMPAIGN_SCHEMA = """CREATE TABLE IF NOT EXISTS lab_campaigns (
    id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, campaign_key TEXT NOT NULL, family TEXT, title TEXT,
    state TEXT NOT NULL, steps_json TEXT NOT NULL, current_index INTEGER DEFAULT 0, active_run_id TEXT,
    champion_run_id TEXT, champion_score REAL, champions TEXT DEFAULT '{}', cooldown_seconds INTEGER,
    next_eligible_at REAL, created_at REAL, updated_at REAL, note TEXT DEFAULT '')"""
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


class LabStore:
    def __init__(self, db, clock=time.time, note_callback=None, cooldown_seconds=45, notebook_callback=None,
                 fixes=None):
        self.db = db
        self.clock = clock
        self.note_callback = note_callback
        self.notebook_callback = notebook_callback
        self.fixes = fixes
        self.cooldown = max(0, int(cooldown_seconds))
        self.lock = getattr(db, "_write_lock", LOCK)
        self._ready = False

    def _conn(self):
        with self.lock:
            conn = self.db.connect()
            if not self._ready:
                from . import lab_trials
                conn.execute(SCHEMA)
                for statement in lab_trials.SCHEMA:
                    conn.execute(statement)
                columns = {r[1] for r in conn.execute("PRAGMA table_info(lab_runs)")}
                for name, kind in (("version", "TEXT NOT NULL DEFAULT ''"), ("campaign_id", "TEXT"),
                                   ("retry_at", "REAL DEFAULT 0"), ("pending_note", "TEXT"),
                                   ("step_number", "INTEGER"), ("retry_of", "TEXT"),
                                   ("failure_reason", "TEXT"), ("fix_report_id", "INTEGER"),
                                   ("fix_live_sha", "TEXT"), ("pending_crash", "TEXT"),
                                   ("has_clip", "INTEGER NOT NULL DEFAULT 0")):
                    if name not in columns:
                        conn.execute(f"ALTER TABLE lab_runs ADD COLUMN {name} {kind}")
                conn.execute(CAMPAIGN_SCHEMA)
                columns = {r[1] for r in conn.execute("PRAGMA table_info(lab_campaigns)")}
                for name in ("requested_by", "reason"):
                    if name not in columns:
                        conn.execute(f"ALTER TABLE lab_campaigns ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
                if "pending_notebook" not in columns:
                    conn.execute("ALTER TABLE lab_campaigns ADD COLUMN pending_notebook INTEGER NOT NULL DEFAULT 0")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS lab_one_campaign ON lab_campaigns(user_id) "
                             "WHERE state IN ('running','paused')")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS lab_one_step ON lab_runs(campaign_id) "
                             "WHERE state IN ('queued','running')")
                self.db._commit()
                self._ready = True
            return conn

    @contextmanager
    def _write(self):
        with self.lock:
            conn = self._conn()
            own = not conn.in_transaction
            if own:
                conn.execute("BEGIN IMMEDIATE")
            before = conn.total_changes
            try:
                yield conn
            except Exception:
                if own:
                    conn.rollback()
                raise
            if conn.total_changes != before:
                self.db._commit()
            elif own:
                conn.rollback()

    def _rows(self, sql, args=()):
        with self.lock:
            return [dict(row) for row in self._conn().execute(sql, args).fetchall()]

    def _public(self, row):
        card = {}
        if row["scorecard"]:
            try:
                card = clean_scorecard(json.loads(row["scorecard"]), row["recipe"])
                if row["recipe"] == CALIBRATION:
                    card = with_calibration_counts(card)
            except ValueError:
                card = {}
        row.pop("pending_note", None)
        row.pop("pending_crash", None)
        row.pop("fix_live_sha", None)
        if not STAGE.fullmatch(row["stage"] or ""):
            row["stage"] = ""
        spec = recipe(row["recipe"]) or {}
        return {**row, "label": spec.get("label", row["recipe"]), "family": spec.get("family", ""),
                "when": _when(row["finished_at"] or row["started_at"] or row["created_at"]),
                "scorecard": card, "stop_requested": bool(row["stop_requested"])}

    def _active(self, owner):
        return self._rows("SELECT * FROM lab_campaigns WHERE user_id=? AND state IN ('running','paused')", (owner,))

    def _available(self, owner):
        self._expire_stale(owner)
        if self._active(owner) or self._rows(
                "SELECT id FROM lab_runs WHERE user_id=? AND state IN ('queued','running')", (owner,)):
            raise Refused("A run or campaign is already active. Wait for it, or stop it first.")

    def _queue(self, conn, owner, rid, campaign=None, step=None, retry_of=None):
        if not recipe(rid):
            raise Refused("That isn't one of the runs Deeter Lab allows.")
        run = secrets.token_hex(8)
        conn.execute("INSERT INTO lab_runs(id,user_id,recipe,created_at,campaign_id,step_number,retry_of) "
                     "VALUES (?,?,?,?,?,?,?)", (run, owner, rid, self.clock(), campaign, step, retry_of))
        return run

    def request_run(self, user_id, recipe_id):
        with self._write() as conn:
            self._available(user_id)
            return self._queue(conn, user_id, recipe_id)

    def start_campaign(self, user_id, campaign_key, cooldown_seconds=None, *, requested_by="", reason=""):
        spec = CAMPAIGNS.get(campaign_key) if isinstance(campaign_key, str) else None
        if not spec:
            raise Refused("Unknown Lab campaign.")
        cooldown = self.cooldown if cooldown_seconds is None else max(0, int(cooldown_seconds))
        with self._write() as conn:
            active = self._active(user_id)
            if not active:
                self._available(user_id)
            queued = self._rows("SELECT * FROM lab_campaigns WHERE user_id=? AND state='queued' "
                                "ORDER BY created_at,rowid", (user_id,))
            for row in active + queued:
                remaining = json.loads(row["steps_json"])[row["current_index"]:]
                if row["campaign_key"] == campaign_key or not (Counter(spec["steps"]) - Counter(remaining)):
                    return {"campaign_id": row["id"], "state": row["state"], "already_covered": True,
                            "already_covered_by": row["id"]}
            if len(queued) >= 6:
                raise Refused("Six campaigns are already queued. Wait for a slot or remove a queued campaign.")
            state = "queued" if active else "running"
            cid, now = secrets.token_hex(8), self.clock()
            conn.execute("INSERT INTO lab_campaigns(id,user_id,campaign_key,family,title,state,steps_json,"
                         "cooldown_seconds,next_eligible_at,created_at,updated_at,requested_by,reason) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (cid, user_id, campaign_key, spec["family"], spec["title"], state, json.dumps(spec["steps"]),
                          cooldown, now, now, now, requested_by.strip()[:80], reason.strip()[:500]))
            return {"campaign_id": cid, "state": state}

    def _promote_next(self, conn, owner, now):
        conn.execute("UPDATE lab_campaigns SET state='running',updated_at=?,next_eligible_at=?+cooldown_seconds "
                     "WHERE id=(SELECT id FROM lab_campaigns WHERE user_id=? AND state='queued' "
                     "ORDER BY created_at,rowid LIMIT 1)", (now, now, owner))

    def _change(self, owner, cid, state, *, queued_only=False):
        with self._write() as conn:
            now = self.clock()
            if state == "stopped" and conn.execute(
                    "UPDATE lab_campaigns SET state='stopped',updated_at=? WHERE user_id=? AND id=? AND state='queued'",
                    (now, owner, cid)).rowcount:
                return
            current = self._active(owner)
            if queued_only or not current or current[0]["id"] != cid or current[0]["state"] == state:
                raise Refused("That campaign isn't available for this action.")
            conn.execute("UPDATE lab_campaigns SET state=?,updated_at=? WHERE user_id=? AND id=?",
                         (state, now, owner, cid))
            if state == "stopped":
                self._stop(conn, owner, current[0]["active_run_id"])
                self._promote_next(conn, owner, now)

    def cancel_queued(self, user_id, campaign_id):
        self._change(user_id, campaign_id, "stopped", queued_only=True)

    def pause_campaign(self, user_id, campaign_id):
        self._change(user_id, campaign_id, "paused")

    def resume_campaign(self, user_id, campaign_id):
        self._change(user_id, campaign_id, "running")

    def stop_campaign(self, user_id, campaign_id):
        self._change(user_id, campaign_id, "stopped")

    def _stop(self, conn, owner, run):
        conn.execute("UPDATE lab_runs SET state='stopped',note='Stopped before it started.',finished_at=? "
                     "WHERE user_id=? AND id=? AND state='queued'", (self.clock(), owner, run))
        conn.execute("UPDATE lab_runs SET stop_requested=1 WHERE user_id=? AND id=? AND state='running'", (owner, run))

    def request_stop(self, user_id, run_id):
        with self._write() as conn:
            rows = self._rows("SELECT * FROM lab_runs WHERE id=? AND user_id=?", (run_id, user_id))
            if not rows or rows[0]["state"] not in ACTIVE or rows[0]["campaign_id"]:
                raise Refused("Stop an active individual run here, or use Stop on its campaign.")
            self._stop(conn, user_id, run_id)

    def _expire_stale(self, owner):
        # Paused and thermally blocked campaign steps stay reserved until resumed or explicitly stopped.
        cutoff = self.clock() - STALE_QUEUE_SECONDS
        if self._rows("SELECT id FROM lab_runs WHERE user_id=? AND campaign_id IS NULL "
                      "AND state='queued' AND created_at<?", (owner, cutoff)):
            self._conn().execute("UPDATE lab_runs SET state='stopped',note='Bertha never picked it up.',finished_at=? "
                                 "WHERE user_id=? AND campaign_id IS NULL AND state='queued' AND created_at<?",
                                 (self.clock(), owner, cutoff))

    def _deliver(self, owner):
        if self.fixes:
            # File outside the terminal-event transaction. A failed delivery survives a restart.
            for run in self._rows("SELECT * FROM lab_runs WHERE user_id=? AND failure_reason IS NOT NULL "
                                  "AND fix_report_id IS NULL ORDER BY rowid LIMIT 8", (owner,)):
                try:
                    report = self.fixes.record(run)
                except Exception:
                    continue
                if report:
                    with self._write() as conn:
                        conn.execute("UPDATE lab_runs SET fix_report_id=?,pending_crash=NULL WHERE user_id=? AND id=?",
                                     (report, owner, run["id"]))
        if self.note_callback:
            for run in self._rows("SELECT * FROM lab_runs WHERE user_id=? AND pending_note IS NOT NULL LIMIT 8", (owner,)):
                try:
                    project = RULES[RECIPES[run["recipe"]]["family"]]["project_id"]
                    self.note_callback(owner, project, run["id"], run["pending_note"])
                except Exception:
                    continue  # The outbox survives a failed project write.
                with self._write() as conn:
                    conn.execute("UPDATE lab_runs SET pending_note=NULL WHERE user_id=? AND id=?", (owner, run["id"]))
        if self.notebook_callback:
            for camp in self._rows(
                "SELECT id FROM lab_campaigns WHERE user_id=? AND pending_notebook=1 LIMIT 4", (owner,)
            ):
                try:
                    self.notebook_callback(owner, camp["id"])
                except Exception:
                    continue  # The outbox survives a transient notebook write error.
                with self._write() as conn:
                    conn.execute(
                        "UPDATE lab_campaigns SET pending_notebook=0 WHERE user_id=? AND id=?",
                        (owner, camp["id"]),
                    )

    def directive(self, user_id, *, capable=True):
        """Only the paired check-in schedules steps. Old companions cannot launch campaigns."""
        with self.lock:
            self._deliver(user_id)
        with self._write() as conn:
            self._expire_stale(user_id)
            # A promoted campaign must wait for the old step to acknowledge its stop.
            stopping = self._rows("SELECT id FROM lab_runs WHERE user_id=? AND state='running' AND stop_requested=1",
                                  (user_id,))
            if stopping:
                return {"stop": [row["id"] for row in stopping]}
            campaigns = self._active(user_id)
            c = campaigns[0] if campaigns else None
            now = self.clock()
            if c:
                if not capable:
                    return {}
                steps = json.loads(c["steps_json"])
                spec = CAMPAIGNS.get(c["campaign_key"])
                if (not spec or tuple(steps) != spec["steps"] or not 0 <= c["current_index"] < len(steps)
                        or not recipe(steps[c["current_index"]])):
                    self._stop(conn, user_id, c["active_run_id"])
                    conn.execute("UPDATE lab_campaigns SET state='stopped',note='Preset changed.' WHERE id=?", (c["id"],))
                    self._promote_next(conn, user_id, now)
                    return {}
                if c["state"] == "running" and now >= c["next_eligible_at"]:
                    previous = c["active_run_id"]
                    if not previous or (self.fixes and self.fixes.ready(user_id, previous)):
                        run = self._queue(conn, user_id, steps[c["current_index"]], c["id"],
                                          c["current_index"] + 1, previous)
                        conn.execute("UPDATE lab_campaigns SET active_run_id=?,updated_at=?,note='' WHERE id=?",
                                     (run, now, c["id"]))
            rows = self._rows("SELECT * FROM lab_runs WHERE user_id=? AND state IN ('queued','running')", (user_id,))
            if not rows:
                return {}
            row = rows[0]
            job = {"run": row["id"], "recipe": row["recipe"]}
            if row["stop_requested"]:
                return {"stop": [row["id"]]}
            if row["campaign_id"] and (not c or c["id"] != row["campaign_id"]
                                       or row["recipe"] != steps[c["current_index"]]):
                return {}
            if row["campaign_id"]:
                job["campaign"] = row["campaign_id"]
            if row["state"] == "running" and row["retry_at"] > now:
                return {"hold": row["id"]}
            if row["state"] == "running":
                return {"recover": job} if capable else {}
            if (c and c["state"] == "paused") or row["retry_at"] > now:
                return {}
            if row["retry_of"] and not (self.fixes and self.fixes.ready(user_id, row["retry_of"])):
                return {}
            if not capable and row["recipe"] != "ask_cpu_floor":
                return {}
            return {"start": job}

    next_directive = directive

    def _advance(self, conn, owner, c, run, state, card, now):
        winners = json.loads(c["champions"])
        rid = run["recipe"]
        family = RECIPES[rid]["family"]
        if state == "completed":
            best = champion(rid, run["id"], card, winners.get(family))
            if best:
                winners[family] = best
        best = winners.get(c["family"], {})
        total = len(json.loads(c["steps_json"]))
        index = c["current_index"] + 1
        status = "completed" if index == total else c["state"]
        note = summary(index - 1, total, rid, state, card)
        conn.execute("UPDATE lab_runs SET pending_note=? WHERE id=? AND user_id=?", (note, run["id"], owner))
        conn.execute("UPDATE lab_campaigns SET current_index=?,state=?,active_run_id=NULL,champion_run_id=?,"
                     "champion_score=?,champions=?,next_eligible_at=?,updated_at=?,note=?,pending_notebook=? "
                     "WHERE user_id=? AND id=?",
                     (index, status, best.get("run"), best.get("score"), json.dumps(winners),
                      now + c["cooldown_seconds"] if index < total else now, now, note,
                      1 if status == "completed" else 0, owner, c["id"]))
        if status == "completed":
            self._promote_next(conn, owner, now)
        return status == "completed"

    def receive_backup(self, owner, data):
        from .lab_trials import CLIP_RECIPES, receipt, valid_backup
        if not valid_backup(data):
            return None
        with self._write() as conn:
            run = conn.execute("SELECT recipe,state FROM lab_runs WHERE user_id=? AND id=? AND version=? "
                               "AND state IN ('completed','failed','stopped')",
                               (owner, data["run"], data["version"])).fetchone()
            if not run or data.get("clip") and (run[0] not in CLIP_RECIPES or run[1] != "completed"):
                return None
            conn.execute("UPDATE lab_runs SET has_clip=? WHERE user_id=? AND id=?",
                         (int(data.get("clip", False)), owner, data["run"]))
            conn.execute("INSERT INTO lab_backup_status VALUES(?,?,?,?) ON CONFLICT(user_id, run) DO UPDATE SET "
                         "status=excluded.status, shortfall=excluded.shortfall",
                         (owner, data["run"], data["status"], data["shortfall"]))
            return receipt(data)

    def receive_trials(self, user_id, batch):
        from .lab_trials import receive
        with self._write() as conn:
            return receive(conn, user_id, batch)

    def report(self, user_id, event):
        if not isinstance(event, dict):
            return False
        state = event.get("state")
        if state not in ("running", "completed", "stopped", "failed", "timeout"):
            return False
        deliver = False
        with self._write() as conn:
            rows = self._rows("SELECT * FROM lab_runs WHERE id=? AND user_id=?", (str(event.get("run")), user_id))
            if not rows or rows[0]["state"] not in ACTIVE:
                return False
            run = rows[0]
            c = None
            if run["campaign_id"] and not run["stop_requested"]:
                campaigns = self._active(user_id)
                if not campaigns or campaigns[0]["active_run_id"] != run["id"]:
                    return False
                c = campaigns[0]
            stage = str(event.get("stage") or "")
            if not STAGE.fullmatch(stage):
                stage = ""
            progress = event.get("progress")
            if type(progress) is not int or not 0 <= progress <= 100:
                progress = run["progress"]
            reason = str(event.get("note") or "")
            if state == "timeout":
                state, reason = "failed", "timeout"
            if run["stop_requested"] and state != "running":
                state, reason = "stopped", ""
            note = {"missing": "Bertha isn't set up for this run.", "timeout": "Stopped at its time limit.",
                    "crashed": "The run ended with an error.", "mismatch": "Checkpoint settings changed."}.get(reason, "")
            now = self.clock()
            if state == "running" and reason:
                note = GPU_WAIT_NOTES.get(reason, GPU_WAIT_NOTES["blocked"])
                delay = (c["cooldown_seconds"] if c else self.cooldown) if reason == "hot" else 0
                conn.execute("UPDATE lab_runs SET note=?,retry_at=? WHERE id=?", (note, now + delay, run["id"]))
            elif state == "running":
                conn.execute("UPDATE lab_runs SET state='running',stage=?,progress=?,note='',"
                             "started_at=COALESCE(started_at,?) WHERE id=?", (stage, progress, now, run["id"]))
            else:
                card = clean_scorecard(event.get("scorecard"), run["recipe"]) if state == "completed" else {}
                version = str(event.get("version") or "")
                if not re.fullmatch("[a-f0-9]{64}", version):
                    version = ""
                if state == "stopped":
                    note = "Stopped by request."
                conn.execute("UPDATE lab_runs SET state=?,stage=?,progress=?,note=?,scorecard=?,finished_at=?,"
                             "version=?,stop_requested=0 WHERE id=?", (state, stage, 100 if state == "completed"
                             else progress, note, json.dumps(card) if card else "", now, version, run["id"]))
                if c and self.fixes and state == "failed" and reason in ("missing", "crashed"):
                    # Keep the terminal run as the step's reservation until Studio confirms the fix.
                    repeated = bool(run["retry_of"])
                    message = ("Stopped after one retry." if repeated else "Waiting for a Studio fix.")
                    crash = describe_crash(event.get("crash")) if reason == "crashed" else None
                    conn.execute("UPDATE lab_runs SET failure_reason=?,pending_note=?,pending_crash=? WHERE id=?",
                                 (reason, f"{run['recipe']}. {note} {message}", crash, run["id"]))
                    conn.execute("UPDATE lab_campaigns SET state=?,note=?,updated_at=?,next_eligible_at=?,"
                                 "pending_notebook=1 WHERE id=? AND user_id=?",
                                 ("stopped" if repeated else c["state"], message, now, now + c["cooldown_seconds"],
                                  c["id"], user_id))
                    if repeated:
                        self._promote_next(conn, user_id, now)
                    deliver = True
                elif c:
                    deliver = self._advance(conn, user_id, c, run, state, card, now)
                elif run["recipe"] == CALIBRATION and card:
                    conn.execute("UPDATE lab_runs SET pending_note=? WHERE id=?",
                                 (summary(0, 1, CALIBRATION, state, card), run["id"]))
                    deliver = True
        if deliver and (self.note_callback or self.notebook_callback or self.fixes):
            with self.lock:
                self._deliver(user_id)
        return True

    def campaigns(self, user_id, active=False):
        rows = self._active(user_id) if active else self._rows(
            "SELECT * FROM lab_campaigns WHERE rowid IN (SELECT MAX(rowid) FROM lab_campaigns "
            "WHERE user_id=? GROUP BY campaign_key) ORDER BY rowid DESC", (user_id,))
        for row in rows:
            steps = json.loads(row.pop("steps_json"))
            row["champions"] = json.loads(row["champions"])
            index = min(row["current_index"], len(steps) - 1)
            row.update(total=len(steps), step=index + 1, recipe=steps[index],
                       label=(recipe(steps[index]) or {}).get("label", ""),
                       wait=max(0, int(row["next_eligible_at"] - self.clock())))
            runs = self._rows("SELECT id,state,note,step_number,fix_report_id,failure_reason FROM lab_runs "
                              "WHERE user_id=? AND campaign_id=? ORDER BY rowid",
                              (user_id, row["id"]))
            latest = {r["step_number"] or i: r for i, r in enumerate(runs, 1)}
            row["failed"] = [step for step, r in latest.items() if r["state"] == "failed"]
            current = next((r for r in runs if r["id"] == row["active_run_id"]), {})
            row["blocker"] = current.get("note", "")
            if current.get("failure_reason"):
                report = current["fix_report_id"]
                row["blocker"] = row["note"] + (f" Studio #{report}." if report else "")
        return rows

    def active_campaigns(self, user_id):
        return self.campaigns(user_id, active=True)

    def recent(self, user_id, limit=12):
        return [self._public(r) for r in self._rows(
            "SELECT * FROM lab_runs WHERE user_id=? ORDER BY created_at DESC,rowid DESC LIMIT ?", (user_id, limit))]

    def model_status(self, user_id):
        """Use the latest attempt covering each card, even if it fell off the recent runs list."""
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
                "busy": bool(self._active(user_id) or any(r["state"] in ACTIVE for r in latest.values())),
                "recipes": {rid: status(rid, spec["models"])["state"] for rid, spec in RECIPES.items()}}

    def latest_cards(self, user_id):
        """{family id: the newest completed scorecard with its recipe label and time}."""
        out = {}
        for row in self._rows("SELECT * FROM lab_runs WHERE user_id=? AND state='completed' AND scorecard!='' "
                              "ORDER BY finished_at DESC", (user_id,)):
            run = self._public(row)
            out.setdefault(run["family"], run)
        return out
