"""Bertha's side of Deeter Lab (Studio #421). Runs only allowlisted recipes in a killable tree.

The website sends a recipe id. Everything else (python, output folder, the P4 recording path) comes from this
computer. Only numeric scorecards leave it.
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
from core.chat.lab_store import clean_scorecard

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


def read_scorecard(out, text):
    path = Path(out) / "scorecard.json"
    if path.exists():
        try:
            return clean_scorecard(json.loads(path.read_text(encoding="utf-8")))
        except ValueError:
            return {}
    return clean_scorecard(parse_table(text))


def local_gpu_sample():
    """Free VRAM (MiB) and the number of compute processes, from the system's own nvidia-smi. {} if unknown."""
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
    except (KeyError, OSError, subprocess.SubprocessError):
        return {}
    if not free.isdecimal():
        return {}
    return {"vram": int(free), "apps": len([line for line in apps.splitlines() if line.strip()])}


def gpu_free(sample, vram_needed_mib=20 * 1024):
    """Admission: enough free VRAM and no other compute process on the GPU. Unknown means no."""
    return (isinstance(sample.get("vram"), int) and sample["vram"] >= vram_needed_mib
            and sample.get("apps") == 0)


class LabRunner:
    """One run at a time. step() is called on every check-in; it never blocks longer than a poll."""

    def __init__(self, *, probe=local_gpu_sample, python=sys.executable, p4_movie=None, popen=subprocess.Popen, clock=time.monotonic):
        self.probe = probe
        self.python = python
        self.p4_movie = os.environ.get("DIETER_CALCIUM_P4_MOVIE", "") if p4_movie is None else p4_movie
        self.popen = popen
        self.clock = clock
        self.run = None
        self.events = []

    def take(self):
        events, self.events = self.events, []
        return events

    def _finish(self, state, note="", scorecard=None):
        run = self.run
        self.events.append({"run": run["id"], "state": state, "note": note, "scorecard": scorecard or {},
                            "version": run["version"],
                            "progress": 100 if state == "completed" else 0})
        shutil.rmtree(run["out_root"], ignore_errors=True)
        self.run = None

    def _start(self, run_id, recipe_id):
        spec = recipe(recipe_id)
        if not spec:
            return
        if spec["gpu"]:
            sample = self.probe()
            if not gpu_free(sample):
                self.events.append({"run": run_id, "state": "running", "note": "blocked"})
                return
        root = tempfile.mkdtemp(prefix="dieter-lab-")
        out = os.path.join(root, "out")  # the bake-off creates it, outside the checkout
        try:
            argv = build_argv(recipe_id, python=self.python, out=out, p4_movie=self.p4_movie)
        except ValueError:
            shutil.rmtree(root, ignore_errors=True)
            self.events.append({"run": run_id, "state": "failed", "note": "missing"})
            return
        version = recipe_version(recipe_id)
        # Calcium flushes an epoch line as it trains. Read it locally without blocking a check-in on a pipe.
        log = Path(root) / "epochs.log" if spec["family"] == "calcium" else None
        output = log.open("wb") if log else subprocess.PIPE
        try:
            proc = self.popen(argv, cwd=str(ROOT), stdout=output, stderr=subprocess.STDOUT, text=True,
                              creationflags=FLAGS, start_new_session=(os.name != "nt"))
        finally:
            if log:
                output.close()
        self.run = {"id": run_id, "proc": proc, "out": out, "out_root": root, "spec": spec,
                    "version": version, "log": log, "stage": "",
                    "deadline": self.clock() + spec["timeout"]}
        self.events.append({"run": run_id, "state": "running", "stage": "bake-off", "progress": 5})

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

    def step(self, directive):
        directive = directive or {}
        if self.run:
            run = self.run
            if run["id"] in (directive.get("stop") or ()):
                kill_tree(run["proc"])
                run["proc"].communicate()
                return self._finish("stopped")
            if self.clock() > run["deadline"]:
                kill_tree(run["proc"])
                run["proc"].communicate()
                return self._finish("failed", "timeout")
            code = run["proc"].poll()
            if code is not None:
                text = run["proc"].communicate()[0] or ""
                card = read_scorecard(run["out"], text) if code == 0 else {}
                if code == 0 and card:
                    return self._finish("completed", scorecard=card)
                return self._finish("failed", "crashed")
            if run["log"]:
                self._report_epoch(run)
            return
        start = directive.get("start")
        if isinstance(start, dict) and isinstance(start.get("run"), str) and isinstance(start.get("recipe"), str):
            self._start(start["run"], start["recipe"])
