"""Studio #405 restricted lifecycle. No production entry points or process execution."""

import hashlib
import json
import re
import secrets
import sqlite3
import time
from dataclasses import asdict, dataclass

from .research_files import LockedOutput

STAGES = (("prepare", "cpu", "synthetic", "dataset"),
          ("train", "gpu", "dataset", "checkpoint"),
          ("evaluate", "cpu", "checkpoint", "metrics"))
FRESH_SECONDS = 15
MAX_FIXTURE_BYTES = 1024 * 1024
LAUNCHED = ("starting", "running", "unknown")
OUTCOMES = ("completed", "failed", "cancelled", "checkpointed")


def reservation_ref(token):
    if token == "":
        return ""
    if type(token) is not str or not re.fullmatch("[0-9a-f]{48}", token):
        raise ValueError("Invalid local reservation")
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _digest(content):
    if type(content) is bytes and 0 < len(content) <= MAX_FIXTURE_BYTES:
        return hashlib.sha256(content).hexdigest()
    raise ValueError("Invalid fixture content")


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
    recipe_digests: tuple
    source_digest: str

    def validate(self):
        if (not positive(self.owner) or not isinstance(self.device, str) or not self.device.strip()
                or not isinstance(self.worker, str) or not self.worker.strip()
                or not isinstance(self.revision, str) or not re.fullmatch("[0-9a-f]{40}", self.revision)
                or any(type(seq) is not tuple or len(seq) != len(STAGES)
                       for seq in (self.cpu, self.ram, self.recipe_digests))
                or any(type(d) is not str or not re.fullmatch("[0-9a-f]{64}", d)
                       for d in (*self.recipe_digests, self.source_digest))
                or not all(map(positive, (self.build, self.project, self.report, self.vram,
                                          self.reserve_ram, self.reserve_cpu, self.reserve_vram,
                                          *self.cpu, *self.ram)))):
            raise ValueError("Invalid synthetic directive")


@dataclass(frozen=True, repr=False)
class Clearance:
    """Trusted local snapshot. Only a claim uses an empty reservation."""
    directive: Directive
    stage: str
    reservation: str
    issued: float
    expires: float

    def valid(self, spec, stage, reservation, now):
        if (type(self.directive) is not Directive or type(self.stage) is not str
                or type(self.reservation) is not str or type(self.issued) not in (int, float)
                or type(self.expires) not in (int, float)):
            return False
        self.directive.validate()
        return (self.directive == spec and self.stage == stage and self.reservation == reservation
                and self.issued <= now < self.expires <= self.issued + FRESH_SECONDS)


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
        if (not positive(self.free_cpu) or self.free_cpu > 100
                or self.free_cpu < spec.cpu[stage] + spec.reserve_cpu
                or not positive(self.free_ram) or self.free_ram < spec.ram[stage] + spec.reserve_ram):
            return "CPU or RAM unavailable"
        if STAGES[stage][1] == "gpu":
            if (type(self.gpu) is LocalGPU and self.gpu.challenge == challenge
                    and self.gpu.imaging_active is True):
                return "imaging process detected"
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


@dataclass(frozen=True, repr=False)
class Checkout:
    """Local snapshot of the fixed entry point and preparation input."""
    revision: str
    clean: bool
    stage: str
    recipe: bytes
    source: bytes | None = None


@dataclass(frozen=True)
class Artifact:
    """Independent local output lookup. No paths or content from process events."""
    build: int
    attempt: str
    process: str
    kind: str
    outcome: str
    content: bytes | LockedOutput


@dataclass(frozen=True, repr=False)
class LaunchInputs:
    """Local references captured by admission. Never include these in Studio events."""
    stage: str
    recipe: bytes
    source: bytes | LockedOutput
    resume: bytes | LockedOutput | None = None


@dataclass(frozen=True, repr=False)
class Launch:
    attempt: str
    inputs: LaunchInputs


class Journal:
    """One private SQLite file shared by all local slots. Only takes a supplied Studio build."""

    def __init__(self, path, *, binding, clearance, measure, inspect_process,
                 inspect_checkout, inspect_artifact, clock=time.monotonic):
        # Trusted fixture adapters only. binding reads the currently authenticated
        # owner, device and unique pin independently of the measurement.
        self.binding = binding
        # Local trusted view only. Never refresh timestamps on lookup.
        # Return None on revocation, unmet dependencies or uncertainty.
        self.clearance = clearance
        self.measure = measure
        # A bounded fixture lookup, never a network call or a process command.
        self.inspect_process = inspect_process
        self.inspect_checkout = inspect_checkout
        self.inspect_artifact = inspect_artifact
        self.clock = clock
        self.db = sqlite3.connect(path, isolation_level="IMMEDIATE")
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS research (
            build INTEGER PRIMARY KEY, approved TEXT NOT NULL, stage INTEGER DEFAULT 0,
            state TEXT DEFAULT 'queued', reason TEXT DEFAULT '', attempt TEXT DEFAULT '',
            process TEXT DEFAULT '', progress INTEGER DEFAULT 0, resume TEXT DEFAULT '')""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS research_outputs (
            build INTEGER NOT NULL, stage INTEGER NOT NULL, attempt TEXT NOT NULL,
            process TEXT NOT NULL, outcome TEXT NOT NULL, digest TEXT NOT NULL,
            PRIMARY KEY(build, stage))""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS research_cancellations (
            build INTEGER NOT NULL, attempt TEXT NOT NULL, PRIMARY KEY(build, attempt))""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS research_receipts (
            id INTEGER PRIMARY KEY,
            build INTEGER NOT NULL, stage INTEGER NOT NULL, attempt TEXT NOT NULL,
            reference TEXT NOT NULL, outcome TEXT NOT NULL DEFAULT '',
            UNIQUE(build, attempt), UNIQUE(build, reference))""")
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
        return self.db.execute("""SELECT r.*, EXISTS (
            SELECT 1 FROM research_cancellations c WHERE c.build=r.build AND c.attempt=r.attempt
        ) AS stop_requested FROM research r WHERE r.build=?""", (build,)).fetchone()

    def _bound(self, owner, device):
        identity = self.binding()
        return (type(identity) is tuple and len(identity) == 3 and positive(identity[0])
                and identity == (owner, device, device))

    def _verified_output(self, build, stage, attempt, process, outcome):
        kind = STAGES[stage][3]
        artifact = self.inspect_artifact(build, attempt, kind)
        if (type(artifact) is not Artifact or not positive(artifact.build)
                or artifact.build != build or artifact.attempt != attempt
                or artifact.process != process or artifact.kind != kind or artifact.outcome != outcome):
            raise ValueError("Unverified fixture output")
        if type(artifact.content) is LockedOutput:
            # The companion must finish streaming before entering the transaction.
            digest = artifact.content.digest_for(build, attempt, kind)
        else:
            digest = _digest(artifact.content)
        return digest, artifact.content

    def _saved_input(self, build, stage, resume=""):
        saved = self.db.execute("SELECT * FROM research_outputs WHERE build=? AND stage=?",
                                (build, stage)).fetchone()
        outcome = "checkpointed" if resume else "completed"
        if not saved or saved["outcome"] != outcome or (resume and saved["attempt"] != resume):
            return None
        digest, content = self._verified_output(
            build, stage, saved["attempt"], saved["process"], outcome)
        return content if digest == saved["digest"] else None

    def _inputs(self, spec, row):
        stage = row["stage"]
        name = STAGES[stage][0]
        checkout = self.inspect_checkout(spec.build, name)
        if (type(checkout) is not Checkout or checkout.clean is not True
                or checkout.revision != spec.revision or checkout.stage != name
                or _digest(checkout.recipe) != spec.recipe_digests[stage]):
            return None
        resume = None
        if stage == 0:
            if _digest(checkout.source) != spec.source_digest:
                return None
            source = checkout.source
        else:
            source = self._saved_input(spec.build, stage - 1)
            if source is None:
                return None
        if row["resume"]:
            if name != "train":
                return None
            resume = self._saved_input(spec.build, stage, row["resume"])
            if resume is None:
                return None
        return LaunchInputs(name, checkout.recipe, source, resume)

    def _admission(self, spec, row, reservation=""):
        stage = row["stage"]
        name = STAGES[stage][0]
        challenge = secrets.token_hex(24)
        started = self.clock()
        try:
            if not self._bound(spec.owner, spec.device):
                return "device unavailable", None
            grant = self.clearance(spec.build, name, reservation)
            if type(grant) is not Clearance or not grant.valid(spec, name, reservation, started):
                return "approval or dependency unavailable", None
            sample = self.measure(challenge, STAGES[stage][1])
            inputs = self._inputs(spec, row)
            if inputs is None:
                return "recipe or input unavailable", None
            current = self.clearance(spec.build, name, reservation)
            if not self._bound(spec.owner, spec.device):
                return "device unavailable", None
            for item in (inputs.source, inputs.resume):
                if type(item) is LockedOutput:
                    item.check_open()
            now = self.clock()
            if (type(current) is not Clearance or not current.valid(spec, name, reservation, now)
                    or current != grant):
                return "approval or dependency unavailable", None
        except (OSError, ValueError):
            return "admission check unavailable", None
        if (type(sample) is not Sample or type(sample.measured) not in (float, int)
                or not started <= sample.measured <= now or not 0 <= now - started < FRESH_SECONDS):
            return "measurement unavailable", None
        reason = sample.blocker(spec, stage, challenge)
        return reason, None if reason else inputs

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
                reason, _ = self._admission(spec, row)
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
        """Commit a single simulated launch intent before returning its token and exact inputs."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            pending = self._reserved(spec, worker, revision)
            if not pending or pending["attempt"] != reservation:
                return None
            reason, inputs = self._admission(spec, pending, pending["attempt"])
            if reason:
                self.db.execute("""UPDATE research SET state='blocked',reason=?,attempt=''
                                   WHERE build=?""", (reason, spec.build))
                return None
            attempt = secrets.token_hex(24)
            self.db.execute("""INSERT INTO research_receipts(build,stage,attempt,reference)
                               VALUES (?,?,?,?)""",
                            (spec.build, pending["stage"], attempt, reservation_ref(reservation)))
            self.db.execute("UPDATE research SET state='starting',attempt=? WHERE build=?",
                            (attempt, spec.build))
            return Launch(attempt, inputs)

    def cancel_reservation(self, spec, worker, revision, reservation):
        """Only a pre-launch reservation can be released without a verified exit."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            pending = self._reserved(spec, worker, revision)
            if not pending or pending["attempt"] != reservation or not self._bound(spec.owner, spec.device):
                return False
            self.db.execute("UPDATE research SET state='cancelled',attempt='' WHERE build=?", (spec.build,))
            return True

    def request_cancel(self, spec, worker, revision, attempt):
        """Remember a trusted local stop request, even before the first process update."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._matching(spec, worker, revision)
            if (not row or row["state"] not in LAUNCHED or type(attempt) is not str
                    or not attempt or row["attempt"] != attempt or not self._bound(spec.owner, spec.device)):
                return False
            self.db.execute("INSERT OR IGNORE INTO research_cancellations(build,attempt) VALUES (?,?)",
                            (spec.build, attempt))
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
        return self._reconcile(spec, worker, revision, cancelling=False)

    def cancellation_target(self, spec, worker, revision):
        """Simulated target only. Process evidence is never a handle for signalling a PID."""
        return self._reconcile(spec, worker, revision, cancelling=True)

    def _reconcile(self, spec, worker, revision, *, cancelling):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._matching(spec, worker, revision)
            if not row or row["state"] not in LAUNCHED or (cancelling and not row["stop_requested"]):
                return None
            evidence = self._verified_process(row, spec.owner, spec.device)
            # Even a proven exit needs a separate, verified outcome before release.
            running = evidence is not None and not evidence.exited
            self.db.execute("UPDATE research SET state=?,process=? WHERE build=?",
                            ("running" if running else "unknown",
                             evidence.identity if evidence else row["process"], spec.build))
            return evidence if running or not cancelling else None

    def observe(self, build, worker, attempt, process, state, progress=0, output=""):
        """Fixture process identity is a PID and birth tick. Terminal events require verified exit."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._row(build)
            if (not row or row["state"] not in LAUNCHED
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
            outcome = state
            identity = row["process"]
            resume = row["resume"]
            if state == "running":
                if evidence.exited:
                    return False
                identity = process
                progress = max(progress, row["progress"])
            elif not identity or not evidence.exited:
                return False
            elif state in ("completed", "checkpointed"):
                if output != STAGES[stage][3] or (state == "checkpointed" and STAGES[stage][0] != "train"):
                    return False
                try:
                    digest, _ = self._verified_output(build, stage, attempt, identity, state)
                    if not self._bound(approved["owner"], approved["device"]):
                        return False
                except (OSError, ValueError):
                    return False
                # Persist the receipt and transition atomically. A new checkpoint
                # supersedes the previous one only after verified exit and output.
                self.db.execute("""INSERT OR REPLACE INTO research_outputs
                    (build,stage,attempt,process,outcome,digest) VALUES (?,?,?,?,?,?)""",
                                (build, stage, attempt, identity, state, digest))
                # A stop that won the lock fences continuation, even when the
                # process produced a valid output before noticing the request.
                if row["stop_requested"]:
                    state = outcome = "cancelled"
                    resume = ""
                elif state == "checkpointed":
                    resume = attempt
                else:
                    if stage + 1 < len(STAGES):
                        stage += 1
                        state = "queued"
                    progress = 100 if state == "completed" else 0
                    resume = ""
            elif state not in ("failed", "cancelled"):
                return False
            if outcome in OUTCOMES:
                # Record the verified exit alongside the transition, even when
                # the local row now points at the next stage. Never infer an
                # outcome for an older launch that lacks a reservation binding.
                self.db.execute("""UPDATE research_receipts SET outcome=?
                                   WHERE build=? AND stage=? AND attempt=? AND outcome=''""",
                                (outcome, build, row["stage"], attempt))
            self.db.execute("""UPDATE research SET state=?,stage=?,process=?,progress=?,resume=?
                               WHERE build=?""", (state, stage, identity, progress, resume, build))
            return True

    def receipt(self, spec, stage):
        """Only the paired journal can report its last verified exit for this stage."""
        if not self._matching(spec, spec.worker, spec.revision) or not self._bound(spec.owner, spec.device):
            return None
        index = next((i for i, item in enumerate(STAGES) if item[0] == stage), None)
        row = self.db.execute("""SELECT reference, outcome FROM research_receipts
                                 WHERE build=? AND stage=? ORDER BY id DESC LIMIT 1""",
                              (spec.build, index)).fetchone()
        if row and row["outcome"] in OUTCOMES and self._bound(spec.owner, spec.device):
            return row["reference"], row["outcome"]

    def summary(self, build):
        row = self._row(build)
        spec = json.loads(row["approved"])
        stage = row["stage"]
        stopping = row["state"] in LAUNCHED and row["stop_requested"]
        return dict(build=build, project=spec["project"], report=spec["report"],
                    stage=STAGES[stage][0], resource=STAGES[stage][1], state=row["state"],
                    depends_on=STAGES[stage-1][0] if stage else None,
                    reason="cancellation requested" if stopping else row["reason"], progress=row["progress"],
                    artifact=STAGES[stage][3] if row["state"] == "completed" else None)
