"""Studio #405 restricted lifecycle. No production entry points or process execution."""

import json
import re
import secrets
import sqlite3
from dataclasses import asdict, dataclass

STAGES = (("prepare", "cpu", "synthetic", "dataset"),
          ("train", "gpu", "dataset", "checkpoint"),
          ("evaluate", "cpu", "checkpoint", "metrics"))
FRESH_SECONDS = 15


def positive(value):
    return type(value) is int and value > 0


@dataclass(frozen=True)
class Directive:
    build: int
    project: int
    report: int
    worker: str
    revision: str
    # Measured peak requirements per stage, plus workstation headroom.
    ram: tuple
    cpu: tuple
    vram: int
    reserve_ram: int
    reserve_cpu: int
    reserve_vram: int

    def validate(self):
        if (not isinstance(self.worker, str) or not self.worker.strip()
                or not isinstance(self.revision, str) or not re.fullmatch("[0-9a-f]{40}", self.revision)
                or any(type(seq) is not tuple or len(seq) != len(STAGES) for seq in (self.cpu, self.ram))
                or not all(map(positive, (self.build, self.project, self.report, self.vram,
                                          self.reserve_ram, self.reserve_cpu, self.reserve_vram,
                                          *self.cpu, *self.ram)))):
            raise ValueError("Invalid synthetic directive")


@dataclass(frozen=True)
class Sample:
    measured: int
    free_cpu: int
    free_ram: int
    free_vram: int | None
    gpu_idle: bool | None

    def blocker(self, spec, stage, now):
        if not positive(self.measured) or not positive(now) or not 0 <= now - self.measured <= FRESH_SECONDS:
            return "stale measurement"
        if (not positive(self.free_cpu) or self.free_cpu < spec.cpu[stage] + spec.reserve_cpu
                or not positive(self.free_ram) or self.free_ram < spec.ram[stage] + spec.reserve_ram):
            return "CPU or RAM unavailable"
        if STAGES[stage][1] == "gpu":
            if self.gpu_idle is not True:
                return "GPU busy or unknown"
            if not positive(self.free_vram) or self.free_vram < spec.vram + spec.reserve_vram:
                return "VRAM unavailable"
        return ""


class Journal:
    """One private SQLite file shared by all local slots. Only takes a supplied Studio build."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level="IMMEDIATE")
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS research (
            build INTEGER PRIMARY KEY, approved TEXT NOT NULL, stage INTEGER DEFAULT 0,
            state TEXT DEFAULT 'queued', reason TEXT DEFAULT '', attempt TEXT DEFAULT '',
            process TEXT DEFAULT '', progress INTEGER DEFAULT 0, resume TEXT DEFAULT '')""")
        # Serialize experiments until simultaneous headroom can be established.
        self.db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_experiment ON research ((1))
            WHERE state IN ('starting','running','unknown')""")

    def register(self, spec, *, authorized):
        """Trusted fixture adapter supplies the exact approved value, never a client flag."""
        spec.validate()
        if spec != authorized:
            raise PermissionError("Missing scoped approval")
        value = json.dumps(asdict(spec), sort_keys=True)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO research(build,approved) VALUES (?,?)", (spec.build, value))
            if self._row(spec.build)["approved"] != value:
                raise PermissionError("Directive changed")

    def _row(self, build):
        return self.db.execute("SELECT * FROM research WHERE build=?", (build,)).fetchone()

    def claim(self, spec, worker, revision, sample, now):
        spec.validate()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._row(spec.build)
            if (not row or row["approved"] != json.dumps(asdict(spec), sort_keys=True)
                    or worker != spec.worker or revision != spec.revision
                    or row["state"] not in ("queued", "blocked", "checkpointed")):
                return None
            stage = row["stage"]
            reason = sample.blocker(spec, stage, now)
            if self.db.execute("SELECT 1 FROM research WHERE state IN ('starting','running','unknown')").fetchone():
                reason = "local experiment reserved"
            if reason:
                self.db.execute("UPDATE research SET state='blocked',reason=? WHERE build=?", (reason, spec.build))
                return None
            attempt = secrets.token_hex(24)
            self.db.execute("""UPDATE research SET state='starting',reason='',attempt=?,process='',progress=0
                               WHERE build=?""", (attempt, spec.build))
            return STAGES[stage], attempt, row["resume"]

    def observe(self, build, worker, attempt, process, state, progress=0, output=""):
        """Fixture process identity is a PID and birth tick. Terminal events require verified exit."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._row(build)
            if (not row or row["state"] not in ("starting", "running", "unknown")
                    or not attempt or row["attempt"] != attempt or json.loads(row["approved"])["worker"] != worker
                    or type(progress) is not int or not 0 <= progress <= 100):
                return False
            stage = row["stage"]
            identity = row["process"]
            resume = row["resume"]
            if state == "unknown":
                progress = row["progress"]
            elif not isinstance(process, str) or not re.fullmatch("[1-9][0-9]{0,19}:[1-9][0-9]{0,19}", process):
                return False
            elif identity and process != identity:
                return False
            elif state == "running":
                identity = process
                progress = max(progress, row["progress"])
            elif not identity:
                return False
            elif state == "completed":
                if output != STAGES[stage][3]:
                    return False
                if stage + 1 < len(STAGES):
                    stage += 1
                    state = "queued"
                progress = 100 if state == "completed" else 0
                resume = ""
            elif state == "checkpointed" and STAGES[stage][0] == "train" and output == "checkpoint":
                resume = attempt
            elif state not in ("failed", "cancelled"):
                return False
            self.db.execute("""UPDATE research SET state=?,stage=?,process=?,progress=?,resume=?
                               WHERE build=?""", (state, stage, identity, progress, resume, build))
            return True

    def summary(self, build):
        row = self._row(build)
        spec = json.loads(row["approved"])
        stage = row["stage"]
        return dict(build=build, project=spec["project"], report=spec["report"],
                    stage=STAGES[stage][0], resource=STAGES[stage][1], state=row["state"],
                    depends_on=STAGES[stage-1][0] if stage else None,
                    reason=row["reason"], progress=row["progress"],
                    artifact=STAGES[stage][3] if row["state"] == "completed" else None)
