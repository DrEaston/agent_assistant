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
class ProcessEvidence:
    """From a trusted local lookup, independent of the event being reported."""
    attempt: str
    identity: str  # PID and creation tick
    exited: bool


class Journal:
    """One private SQLite file shared by all local slots. Only takes a supplied Studio build."""

    def __init__(self, path, *, binding, clearance, measure, inspect_process, clock=time.monotonic):
        # Trusted fixture adapters only. binding reads the currently authenticated
        # owner, device and unique pin independently of the measurement.
        self.binding = binding
        # Local trusted view only. Return the current approved directive for
        # this stage, or None on revocation, unmet dependencies or uncertainty.
        self.clearance = clearance
        self.measure = measure
        # A bounded fixture lookup, never a network call or a process command.
        self.inspect_process = inspect_process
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

    def _bound(self, owner, device):
        identity = self.binding()
        return (type(identity) is tuple and len(identity) == 3 and positive(identity[0])
                and identity == (owner, device, device))

    def _permission(self, spec, stage):
        if not self._bound(spec.owner, spec.device):
            return "device unavailable"
        approved = self.clearance(spec.build, STAGES[stage][0])
        if type(approved) is not Directive:
            return "approval or dependency unavailable"
        approved.validate()
        return "" if approved == spec else "approval or dependency unavailable"

    def _admission(self, spec, stage):
        challenge = secrets.token_hex(24)
        started = self.clock()
        try:
            reason = self._permission(spec, stage)
            if reason:
                return reason
            sample = self.measure(challenge)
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
                reason = self._admission(spec, stage)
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
        if row and self._bound(spec.owner, spec.device):
            return STAGES[row["stage"]], row["attempt"], row["resume"]

    def begin_launch(self, spec, worker, revision, reservation):
        """Commit a single simulated launch intent before returning its new attempt token."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            pending = self._reserved(spec, worker, revision)
            if not pending or pending["attempt"] != reservation:
                return None
            reason = self._admission(spec, pending["stage"])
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
            if not pending or pending["attempt"] != reservation or not self._bound(spec.owner, spec.device):
                return False
            self.db.execute("UPDATE research SET state='cancelled',attempt='' WHERE build=?", (spec.build,))
            return True

    def _verified_process(self, row, owner, device):
        try:
            if not self._bound(owner, device):
                return None
            evidence = self.inspect_process(row["attempt"])
            if not self._bound(owner, device):
                return None
        except (OSError, ValueError):
            return None
        if (type(evidence) is ProcessEvidence and type(evidence.exited) is bool
                and type(evidence.attempt) is str and evidence.attempt == row["attempt"]
                and type(evidence.identity) is str
                and re.fullmatch("[1-9][0-9]{0,19}:[1-9][0-9]{0,19}", evidence.identity)
                and (not row["process"] or row["process"] == evidence.identity)):
            return evidence

    def reconcile(self, spec, worker, revision):
        """Recover the existing attempt locally. Absence never proves a process exited."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._matching(spec, worker, revision)
            if not row or row["state"] not in ("starting", "running", "unknown"):
                return None
            evidence = self._verified_process(row, spec.owner, spec.device)
            # Even a proven exit needs a separate, verified outcome before release.
            self.db.execute("UPDATE research SET state=?,process=? WHERE build=?",
                            ("running" if evidence and not evidence.exited else "unknown",
                             evidence.identity if evidence else row["process"], spec.build))
            return evidence

    def observe(self, build, worker, attempt, process, state, progress=0, output=""):
        """Fixture process identity is a PID and birth tick. Terminal events require verified exit."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._row(build)
            if (not row or row["state"] not in ("starting", "running", "unknown")
                    or type(attempt) is not str or not attempt or row["attempt"] != attempt
                    or type(progress) is not int or not 0 <= progress <= 100):
                return False
            approved = json.loads(row["approved"])
            if approved["worker"] != worker:
                return False
            if state == "unknown":
                if not self._bound(approved["owner"], approved["device"]):
                    return False
                self.db.execute("UPDATE research SET state='unknown' WHERE build=?", (build,))
                return True
            evidence = self._verified_process(row, approved["owner"], approved["device"])
            if not evidence or type(process) is not str or evidence.identity != process:
                return False
            stage = row["stage"]
            identity = row["process"]
            resume = row["resume"]
            if state == "running":
                if evidence.exited:
                    return False
                identity = process
                progress = max(progress, row["progress"])
            elif not identity or not evidence.exited:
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
