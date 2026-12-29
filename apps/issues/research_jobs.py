"""Studio #405 restricted lifecycle. No production entry points or process execution."""

import json
import re
import secrets
import sqlite3
import time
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
    owner: int
    device: str
    # Measured peak requirements per stage, plus workstation headroom.
    ram: tuple
    cpu: tuple
    vram: int
    reserve_ram: int
    reserve_cpu: int
    reserve_vram: int

    def validate(self):
        if (not positive(self.owner) or not isinstance(self.device, str) or not self.device.strip()
                or not isinstance(self.worker, str) or not self.worker.strip()
                or not isinstance(self.revision, str) or not re.fullmatch("[0-9a-f]{40}", self.revision)
                or any(type(seq) is not tuple or len(seq) != len(STAGES) for seq in (self.cpu, self.ram))
                or not all(map(positive, (self.build, self.project, self.report, self.vram,
                                          self.reserve_ram, self.reserve_cpu, self.reserve_vram,
                                          *self.cpu, *self.ram)))):
            raise ValueError("Invalid synthetic directive")


@dataclass(frozen=True)
class LocalGPU:
    """Independent local checks on the same adapter. Missing coverage stays unknown."""
    challenge: str
    compute_processes: int | None
    graphics_processes: int | None
    active_engines: int | None
    imaging_active: bool | None

    def idle(self, challenge):
        counts = (self.compute_processes, self.graphics_processes, self.active_engines)
        return (self.challenge == challenge and self.imaging_active is False
                and all(type(n) is int and n == 0 for n in counts))


@dataclass(frozen=True)
class Sample:
    measured: float
    free_cpu: int
    free_ram: int
    free_vram: int | None
    gpu: LocalGPU | None

    def blocker(self, spec, stage, challenge):
        if (not positive(self.free_cpu) or self.free_cpu < spec.cpu[stage] + spec.reserve_cpu
                or not positive(self.free_ram) or self.free_ram < spec.ram[stage] + spec.reserve_ram):
            return "CPU or RAM unavailable"
        if STAGES[stage][1] == "gpu":
            if type(self.gpu) is not LocalGPU or not self.gpu.idle(challenge):
                return "GPU busy or unknown"
            if not positive(self.free_vram) or self.free_vram < spec.vram + spec.reserve_vram:
                return "VRAM unavailable"
        return ""


@dataclass(frozen=True)
class LocalProcess:
    """A trusted local lookup supplies the job token from the process or its exit record."""
    challenge: str
    attempt: str
    pid: int
    created: int
    state: str
    exited: bool
    progress: int = 0
    output: str = ""


class Journal:
    """One private SQLite file shared by all local slots. Only takes a supplied Studio build."""

    def __init__(self, path, *, binding, clearance, measure, inspect_process, artifact_digest,
                 clock=time.monotonic):
        # Trusted fixture adapters only. binding reads the currently authenticated
        # owner, device and unique pin independently of the measurement.
        self.binding = binding
        # Local trusted view only. Return the current approved directive for
        # this stage, or None on revocation, unmet dependencies or uncertainty.
        self.clearance = clearance
        self.measure = measure
        self.inspect_process = inspect_process
        self.artifact_digest = artifact_digest
        self.clock = clock
        self.db = sqlite3.connect(path, isolation_level="IMMEDIATE")
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS research (
            build INTEGER PRIMARY KEY, approved TEXT NOT NULL, stage INTEGER DEFAULT 0,
            state TEXT DEFAULT 'queued', reason TEXT DEFAULT '', attempt TEXT DEFAULT '',
            process TEXT DEFAULT '', progress INTEGER DEFAULT 0, resume TEXT DEFAULT '')""")
        # Serialize experiments until simultaneous headroom can be established.
        # Use a new index name so older journals also protect reservations.
        self.db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_reservation ON research ((1))
            WHERE state IN ('reserved','starting','running','unknown')""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS research_outputs (
            build INTEGER, stage INTEGER, attempt TEXT NOT NULL, digest TEXT NOT NULL,
            PRIMARY KEY (build, stage))""")

    def register(self, spec, *, authorized):
        """Trusted fixture adapter supplies the exact approved value, never a client flag."""
        spec.validate()
        if type(authorized) is not Directive:
            raise PermissionError("Missing scoped approval")
        authorized.validate()
        if spec != authorized:
            raise PermissionError("Missing scoped approval")
        value = json.dumps(asdict(spec), sort_keys=True)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO research(build,approved) VALUES (?,?)", (spec.build, value))
            if self._row(spec.build)["approved"] != value:
                raise PermissionError("Directive changed")

    def _row(self, build):
        return self.db.execute("SELECT * FROM research WHERE build=?", (build,)).fetchone()

    def _bound(self, spec):
        identity = self.binding()
        return (type(identity) is tuple and len(identity) == 3 and positive(identity[0])
                and identity == (spec.owner, spec.device, spec.device))

    def _permission(self, spec, stage):
        if not self._bound(spec):
            return "device unavailable"
        approved = self.clearance(spec.build, STAGES[stage][0])
        if type(approved) is not Directive:
            return "approval or dependency unavailable"
        approved.validate()
        return "" if approved == spec else "approval or dependency unavailable"

    def _inputs_match(self, spec, stage, resume):
        # Existing journals without provenance must not silently trust earlier files.
        required = [stage - 1] if stage else []
        if resume:
            required.append(stage)
        for source in required:
            saved = self.db.execute("SELECT attempt,digest FROM research_outputs WHERE build=? AND stage=?",
                                    (spec.build, source)).fetchone()
            if not saved or (source == stage and saved["attempt"] != resume):
                return False
            name, _, _, kind = STAGES[source]
            if self.artifact_digest(spec, name, saved["attempt"], kind) != saved["digest"]:
                return False
        return True

    def _admission(self, spec, stage, resume):
        challenge = secrets.token_hex(24)
        started = self.clock()
        try:
            reason = self._permission(spec, stage)
            if reason:
                return reason
            sample = self.measure(challenge)
            if not self._inputs_match(spec, stage, resume):
                return "saved output unavailable"
            reason = self._permission(spec, stage)
            if reason:
                return reason
        except (OSError, ValueError):
            return "admission check unavailable"
        now = self.clock()
        if (type(sample) is not Sample or type(sample.measured) not in (float, int)
                or not started <= sample.measured <= now or not 0 <= now - started < FRESH_SECONDS):
            return "measurement unavailable"
        return sample.blocker(spec, stage, challenge)

    def _matching(self, spec, worker, revision):
        spec.validate()
        row = self._row(spec.build)
        if (row and row["approved"] == json.dumps(asdict(spec), sort_keys=True)
                and worker == spec.worker and revision == spec.revision):
            return row

    def claim(self, spec, worker, revision):
        """Reserve the lane. A reservation cannot report process events."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._matching(spec, worker, revision)
            if not row or row["state"] not in ("queued", "blocked", "checkpointed"):
                return None
            stage = row["stage"]
            if self.db.execute("""SELECT 1 FROM research
                                  WHERE state IN ('reserved','starting','running','unknown')""").fetchone():
                reason = "local experiment reserved"
            else:
                reason = self._admission(spec, stage, row["resume"])
            if reason:
                self.db.execute("UPDATE research SET state='blocked',reason=? WHERE build=?", (reason, spec.build))
                return None
            reservation = secrets.token_hex(24)
            self.db.execute("""UPDATE research SET state='reserved',reason='',attempt=?,process='',progress=0
                               WHERE build=?""", (reservation, spec.build))
            return STAGES[stage], reservation, row["resume"]

    def _reserved(self, spec, worker, revision):
        row = self._matching(spec, worker, revision)
        if row and row["state"] == "reserved":
            return row

    def pending_reservation(self, spec, worker, revision):
        """Recover only pre-launch work. An uncertain start must stay fenced."""
        row = self._reserved(spec, worker, revision)
        if row and self._bound(spec):
            return STAGES[row["stage"]], row["attempt"], row["resume"]

    def begin_launch(self, spec, worker, revision, reservation):
        """Commit a single simulated launch intent before returning its new attempt token."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            pending = self._reserved(spec, worker, revision)
            if not pending or pending["attempt"] != reservation:
                return None
            reason = self._admission(spec, pending["stage"], pending["resume"])
            if reason:
                self.db.execute("""UPDATE research SET state='blocked',reason=?,attempt=''
                                   WHERE build=?""", (reason, spec.build))
                return None
            attempt = secrets.token_hex(24)
            self.db.execute("UPDATE research SET state='starting',attempt=? WHERE build=?",
                            (attempt, spec.build))
            return attempt

    def cancel_reservation(self, spec, worker, revision, reservation):
        """Only a pre-launch reservation can be released without a verified exit."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            pending = self._reserved(spec, worker, revision)
            if not pending or pending["attempt"] != reservation or not self._bound(spec):
                return False
            self.db.execute("UPDATE research SET state='cancelled',attempt='' WHERE build=?", (spec.build,))
            return True

    def _inspect(self, spec, row):
        """Ask by stage, never supply the expected token or PID to the observer."""
        stage = row["stage"]
        name, _, _, kind = STAGES[stage]
        challenge = secrets.token_hex(24)
        started = self.clock()
        event = self.inspect_process(spec.build, name, challenge)
        if (type(event) is not LocalProcess or event.challenge != challenge
                or not event.attempt or event.attempt != row["attempt"]
                or not positive(event.pid) or not positive(event.created)
                or type(event.progress) is not int or not 0 <= event.progress <= 100):
            return None
        identity = f"{event.pid}:{event.created}"
        if row["process"] and row["process"] != identity:
            return None
        digest = None
        if event.state == "running":
            if event.exited is not False or event.output:
                return None
        elif event.exited is not True or not row["process"]:
            return None
        elif event.state == "completed" or (event.state == "checkpointed" and name == "train"):
            if event.output != kind:
                return None
            digest = self.artifact_digest(spec, name, event.attempt, kind)
            if type(digest) is not str or not re.fullmatch("[0-9a-f]{64}", digest):
                return None
        elif event.state not in ("failed", "cancelled") or event.output:
            return None
        if not self._bound(spec) or not 0 <= self.clock() - started < FRESH_SECONDS:
            return None
        return event, identity, digest

    def reconcile(self, spec, worker, revision):
        """Recover only the committed attempt. Uncertainty holds the lane, even across restarts."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._matching(spec, worker, revision)
            if (not row or row["state"] not in ("starting", "running", "unknown")
                    or not self._bound(spec)):
                return False
            try:
                observed = self._inspect(spec, row)
            except (OSError, ValueError):
                observed = None
            if not observed:
                self.db.execute("UPDATE research SET state='unknown' WHERE build=?", (spec.build,))
                return False

            event, identity, digest = observed
            stage, state = row["stage"], event.state
            progress = max(event.progress, row["progress"])
            resume = row["resume"]
            if digest:
                self.db.execute("""INSERT INTO research_outputs(build,stage,attempt,digest) VALUES (?,?,?,?)
                                   ON CONFLICT(build,stage) DO UPDATE SET
                                   attempt=excluded.attempt,digest=excluded.digest""",
                                (spec.build, stage, event.attempt, digest))
            if state == "completed":
                if stage + 1 < len(STAGES):
                    stage += 1
                    state = "queued"
                progress = 100 if state == "completed" else 0
                resume = ""
            elif state == "checkpointed":
                resume = event.attempt
            self.db.execute("""UPDATE research SET state=?,stage=?,process=?,progress=?,resume=?
                               WHERE build=?""", (state, stage, identity, progress, resume, spec.build))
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
