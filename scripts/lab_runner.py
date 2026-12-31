"""Bertha's side of Deeter Lab (Studio #421). Runs only allowlisted recipes in a killable tree.

The website sends a recipe id. Everything else (python, output folder, the P4 recording path) comes from this
computer. Only numeric scorecards, fixed progress and filtered crash summaries leave it.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # The companion is launched as a script from scripts/.
    sys.path.insert(0, str(ROOT))

from core.chat.lab_recipes import build_argv, recipe, recipe_version
from core.chat.lab_scoring import BASELINES, CALIBRATION, CALIBRATION_FIELDS, RADII, clean_scorecard
from scripts.research_artifacts import fingerprint, outside_git, write_json

FLAGS = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0


def kill_tree(proc):
    """End the process and everything it started."""
    try:
        if os.name == "nt":
            subprocess.run([os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe"),
                            "/PID", str(proc.pid), "/T", "/F"], timeout=15, capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        proc.kill()


def parse_table(text):
    """The Ask Deeter bake-off prints a table of numbers; read it as {model: {metric: number}}."""
    lines = [line.split() for line in text.splitlines() if line.strip()]
    for at, head in enumerate(lines):
        if head and head[0] == "model":
            card = {}
            for row in lines[at + 1:]:
                nums = []
                for cell in row[1:]:
                    try:
                        nums.append(float(cell))
                    except ValueError:
                        nums.append(None)
                if len(nums) == len(head) - 1 and re.fullmatch("[a-z]+", row[0]):
                    card[row[0]] = {k: v for k, v in zip(head[1:], nums) if v is not None}
            return card
    return {}


def _read_card(out, text):
    path = Path(out) / "scorecard.json"
    if path.exists():
        try:
            return clean_scorecard(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return {}
    return clean_scorecard(parse_table(text))


def read_scorecard(out, text, rid=None):
    if rid != CALIBRATION:
        return _read_card(out, text)
    # The top-level card is the selected radius for other research jobs.
    # Only Lab's calibration recipe needs every baseline from every radius.
    card = {}
    for radius in RADII:
        rows = _read_card(Path(out) / f"radius-{radius}", "")
        for name in BASELINES:
            row = rows.get(name, {})
            if row.get("radius") != radius or not CALIBRATION_FIELDS <= row.keys():
                return {}
            card[f"r{radius}-{name}"] = row
    return card


def local_gpu_sample():
    """Free VRAM (MiB) and the number of compute processes, from the system's own nvidia-smi. {} if unknown."""
    if os.name == "nt" and not os.getenv("SystemRoot"):
        return {}
    exe = (os.path.join(os.environ["SystemRoot"], "System32", "nvidia-smi.exe") if os.name == "nt"
           else shutil.which("nvidia-smi"))
    if not exe:
        return {}
    try:
        def query(what):
            return subprocess.check_output([exe, "--query-" + what, "--format=csv,noheader,nounits"], timeout=5,
                                           stderr=subprocess.DEVNULL, text=True).strip()
        free = query("gpu=memory.free")
        apps = query("compute-apps=pid")
        temp = query("gpu=temperature.gpu")
    except (KeyError, OSError, subprocess.SubprocessError):
        return {}
    if not free.isdecimal() or not temp.isdecimal():
        return {}
    return {"vram": int(free), "temp_c": int(temp), "apps": len([line for line in apps.splitlines() if line.strip()])}


def gpu_free(sample, vram_needed_mib=20 * 1024):
    """Admission: enough free VRAM and no other compute process on the GPU. Unknown means no."""
    temp = sample.get("temp_c")
    return (type(sample.get("vram")) is int and sample["vram"] >= vram_needed_mib
            and type(sample.get("apps")) is int and sample["apps"] == 0
            and (temp is None or type(temp) is int and 0 <= temp <= 82))


def _gpu_wait_reason(sample):
    """Only send a fixed code for a denied sample, never local diagnostics."""
    temp = sample.get("temp_c")
    if type(temp) is int and temp > 82:
        return "hot"
    reason = sample.get("reason")
    if reason is not None:
        if type(reason) is str and reason in ("memory", "hot", "clients", "activity", "reserved", "sampling"):
            return reason
        return "blocked"
    if type(sample.get("vram")) is int and 0 <= sample["vram"] < 20 * 1024:
        return "memory"
    if type(sample.get("apps")) is int and sample["apps"] > 0:
        return "clients"
    return "blocked"


def _lock(stream):
    """An interrupted companion can observe the supervisor without trusting recycled PIDs."""
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _alive(root):
    with (root / "lock").open("a+b") as stream:
        try:
            _lock(stream)
        except OSError:
            return True
    return False


def _supervise(root, deadline, argv):
    # Local child only. The watchdog enforces the original deadline even if
    # a network outage or a long chat turn prevents companion check-ins.
    with (root / "lock").open("a+b") as stream:
        _lock(stream)
        if (root / "exit.json").exists() or (root / "cancel").exists():
            return
        code = -1
        try:
            if time.time() < deadline:
                env = os.environ.copy()
                # The Lab preset evaluates exactly one local recording.
                env.pop("DIETER_CALCIUM_MOVIES_DIR", None)
                proc = subprocess.Popen(argv, creationflags=FLAGS, start_new_session=(os.name != "nt"), env=env)
                while proc.poll() is None:
                    if time.time() >= deadline or (root / "cancel").exists():
                        kill_tree(proc)
                        break
                    time.sleep(.5)
                code = proc.wait()
        finally:
            write_json(root / "exit.json", code)


class LabRunner:
    """One run at a time. step() is called on every check-in; it never blocks longer than a poll."""

    def __init__(self, *, probe=local_gpu_sample, python=None, p4_movie=None,
                 popen=subprocess.Popen, clock=time.time, state_dir=None):
        self.probe = probe
        self.python = python if python is not None else (os.getenv("DIETER_LAB_PYTHON") or sys.executable)
        self.p4_movie = os.environ.get("DIETER_CALCIUM_P4_MOVIE", "") if p4_movie is None else p4_movie
        self.cases = os.getenv("DIETER_KIWI_CASES", "")
        self.base = os.getenv("DIETER_KIWI_BASE", "")
        self.popen = popen
        self.clock = clock
        self.run = None
        self.events = []
        self.journal = outside_git(state_dir) / "current.json" if state_dir else None
        self.saved = {}
        if self.journal and self.journal.exists():
            self.saved = json.loads(self.journal.read_text(encoding="utf8"))

    def _save(self, data):
        from scripts import lab_evidence
        lab_evidence.save(self, data)
        if self.journal:
            write_json(self.journal, data)
        self.saved = data

    def take(self):
        if self.saved.get("event"):
            return [self.saved["event"]]
        from scripts import lab_evidence
        return self.events[:] or lab_evidence.outgoing(self)

    def _terminal(self, run_id, state, note="", scorecard=None, version=""):
        event = dict(run=run_id, state=state, note=note, scorecard=scorecard or {}, version=version,
                     progress=100 if state == "completed" else 0)
        if note == "crashed" and self.run:
            from core.chat.lab_crash import read_crash
            event["crash"] = read_crash(self.run["log"], self.run.get("exit_code"))
        self._save({"event": event})
        self.run = None

    def _finish(self, state, note="", scorecard=None):
        run = self.run
        self._terminal(run["id"], state, note, scorecard, run["version"])
        if not self.journal:
            shutil.rmtree(run["log"].parent, ignore_errors=True)

    def _settings(self, rid, job):
        # This identity stays local. A changed training set, recording or base
        # cannot silently inherit an earlier checkpoint or comparison.
        def identity(value, directory=False):
            path = Path(value)
            if not value or not (path.is_dir() if directory else path.is_file()):
                raise ValueError("missing setting")
            return str(path.resolve()), path.stat().st_size, path.stat().st_mtime_ns

        argv = recipe(rid)["argv"]
        if (str(self.python).startswith(("//", "\\\\")) or not Path(self.python).is_file()
                or not os.access(self.python, os.X_OK)):
            raise ValueError("missing interpreter")
        data = {}
        if "{CASES}" in argv:
            data["ask"] = identity(self.cases) if self.cases else "builtin"
        if "{P4_MOVIE}" in argv:
            data["calcium"] = identity(self.p4_movie)
        if self.journal and job.get("campaign") and data:
            family = recipe(rid)["family"]
            key = fingerprint([job["campaign"], family])
            marker = self.journal.parent / (key + ".json")
            # The recipes differ within a ladder, but use the same source.
            sources = ROOT / "scripts" / ("ask_deeter_bakeoff" if family == "ask" else "calcium_bakeoff")
            source = fingerprint([data, [p.read_text(encoding="utf8") for p in sorted(sources.glob("*.py"))]])
            if marker.exists() and json.loads(marker.read_text()) != source:
                raise RuntimeError("changed source")
            if not marker.exists():
                write_json(marker, source)
        if "{BASE}" in argv:
            data["base"] = identity(self.base, True)
        return fingerprint(data)

    def _attach(self, saved, root, proc):
        self.run = dict(id=saved["id"], recipe=saved["recipe"], proc=proc, out=root / "out", log=root / "epochs.log",
                        version=saved["version"], stage="", deadline=saved["deadline"])
        self.events.append({"run": saved["id"], "state": "running", "stage": "bake-off", "progress": 5})

    def _start(self, job, previous=None):
        run_id, rid = job["run"], job["recipe"]
        spec = recipe(rid)
        if not spec:
            return
        version = recipe_version(rid)
        now = self.clock()
        if previous:
            if previous["recipe"] != rid or previous["version"] != version or not version:
                return self._terminal(run_id, "failed", "mismatch")
            if now >= previous["deadline"]:
                return self._terminal(run_id, "failed", "timeout")
        if spec["gpu"]:
            sample = self.probe()
            if not gpu_free(sample):
                self.events.append({"run": run_id, "state": "running", "note": _gpu_wait_reason(sample)})
                return
        try:
            settings = self._settings(rid, job)
        except (ValueError, OSError):
            return self._terminal(run_id, "failed", "missing")
        except RuntimeError:
            return self._terminal(run_id, "failed", "mismatch")
        if previous and settings != previous["settings"]:
            return self._terminal(run_id, "failed", "mismatch")
        resume = previous and (rid == "ask_qlora_sweep" or spec["family"] == "calcium" and spec["gpu"])
        if resume:
            root = self.journal.parent / previous["checkpoint"]
        else:
            root = Path(tempfile.mkdtemp(prefix="dieter-lab-", dir=self.journal.parent if self.journal else None))
        argv = build_argv(rid, python=self.python, out=str(root / "out"), p4_movie=self.p4_movie,
                          cases=self.cases, base=self.base)
        if resume and spec["family"] == "calcium":
            argv.append("--resume")
        deadline = previous["deadline"] if previous else now + spec["timeout"]
        saved = dict(id=run_id, recipe=rid, version=version, deadline=deadline,
                     checkpoint=root.name, settings=settings)
        self._save(saved)
        if self.journal:
            argv = [sys.executable, str(Path(__file__).resolve()), "--supervise", str(root), str(deadline), *argv]
        try:
            with (root / "epochs.log").open("wb") as output:
                proc = self.popen(argv, cwd=str(ROOT), stdout=output, stderr=subprocess.STDOUT,
                                  text=True, creationflags=FLAGS, start_new_session=(os.name != "nt"))
        except OSError:
            return self._terminal(run_id, "failed", "crashed")
        self._attach(saved, root, proc)

    def _report_epoch(self, run):
        try:
            with run["log"].open("rb") as stream:
                stream.seek(max(0, stream.seek(0, os.SEEK_END) - 4096))
                tail = stream.read(4096).decode("utf-8", errors="replace")
        except OSError:
            return
        # Never forward raw lines, paths or loss output.
        epochs = re.findall(r"^(SUPPORT|ConvAttn) epoch ([0-9]{1,4})/([0-9]{1,4}) loss ", tail, re.M)
        if epochs:
            model, epoch, total = epochs[-1]
            stage = f"{model} epoch {epoch}/{total}"
            if stage != run["stage"] and 0 < int(epoch) <= int(total):
                run["stage"] = stage
                progress = 5 + (45 if model == "ConvAttn" else 0) + 45 * int(epoch) // int(total)
                self.events.append({"run": run["id"], "state": "running", "stage": stage, "progress": progress})

    def _poll(self, stop):
        run = self.run
        root = run["log"].parent
        proc = run["proc"]
        expired = self.clock() >= run["deadline"]
        if self.journal:
            if stop or expired:
                (root / "cancel").touch()
            if (proc and proc.poll() is None) or _alive(root):
                self._report_epoch(run)
                return
            marker = root / "exit.json"
            code = json.loads(marker.read_text()) if marker.exists() else -1
        else:
            if stop or expired:
                kill_tree(proc)
                proc.communicate()
            code = proc.poll()
        if stop:
            return self._finish("stopped")
        if expired:
            return self._finish("failed", "timeout")
        if code is None:
            return self._report_epoch(run)
        if code == 0:
            text = run["log"].read_text(encoding="utf8", errors="replace")
            card = clean_scorecard(read_scorecard(run["out"], text, run["recipe"]), run["recipe"])
            if card:
                return self._finish("completed", scorecard=card)
        run["exit_code"] = code
        self._finish("failed", "crashed")

    def step(self, directive):
        """Called only after a successful exchange. Reconcile before restarting."""
        directive = directive or {}
        from scripts import lab_evidence
        lab_evidence.acknowledge(self, directive)
        self.events = []
        if self.saved.get("event"):
            if self.journal and directive.get("ack") != self.saved["event"]["run"]:
                return
            self._save({})
        stops = directive.get("stop") or ()
        job = directive.get("start") or directive.get("recover") or {}
        if self.run:
            return self._poll(self.run["id"] in stops or
                              (self.journal and self.run["id"] != job.get("run")))
        if self.saved:
            saved = self.saved
            if directive.get("hold") == saved["id"]:
                return
            root = self.journal.parent / saved["checkpoint"]
            if root.parent != self.journal.parent or not root.name.startswith("dieter-lab-") or not root.is_dir():
                return self._terminal(saved["id"], "failed", "mismatch")
            stop = saved["id"] in stops or job.get("run") != saved["id"]
            if stop or _alive(root) or (root / "exit.json").exists():
                self._attach(saved, root, None)
                return self._poll(stop)
            return self._start(job, saved)
        if stops:
            return self._terminal(stops[0], "stopped")
        if isinstance(job, dict) and isinstance(job.get("run"), str) and isinstance(job.get("recipe"), str):
            if "recover" in directive:
                return self._terminal(job["run"], "failed", "mismatch")
            self._start(job)


if __name__ == "__main__" and sys.argv[1:2] == ["--supervise"]:
    _supervise(Path(sys.argv[2]), float(sys.argv[3]), sys.argv[4:])
