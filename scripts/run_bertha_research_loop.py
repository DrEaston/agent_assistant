"""Run bounded, resumable local experiments. See docs/research_sweeps_plan.md."""
import argparse
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from scripts.research_artifacts import clean_card, fingerprint, outside_git, write_json

KIWI = ("hybrid", "qlora")
CALCIUM = ("calibrate", "context_sweep", "loss_sweep")
DEFAULTS = {"kiwi": KIWI, "calcium": CALCIUM, "both": KIWI + CALCIUM}
COUNTS = {"qlora": 12, "context_sweep": 4, "loss_sweep": 4}
LOCAL = Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local" / "state") / "DeeterLab"
SECTIONS = re.compile(r"config|dev|blind|unseen|(?:k(?:2|4|8|16)-(?:default|mse|l1|jump_l1|anscombe_l1)-)?"
                      r"(?:SUPPORT|ConvAttn|DenoiseUNet|Mean4|Median4|Raw)")
METRICS = frozenset("""
rank clarify_weight paired iteration first args clarify_precision clarify_recall unwanted_write_rate unwanted_read_rate escalation_rate
invalid cases server_calls pair_accuracy p50_ms p95_ms server_p50_ms server_p95_ms mse psnr dff_snr_gain
amplitude_ratio abs_peak_shift trace_correlation spike_correlation false_activity_rate radius threshold
active_cells cells silent_regions active_rate shifted_rate
""".split())


def summary(card):
    # Never pass through arbitrary keys, even those satisfying the Lab key grammar.
    return clean_card({k: {m: v for m, v in row.items() if m in METRICS}
                       for k, row in card.items() if SECTIONS.fullmatch(k) and isinstance(row, dict)})


def upload(recipe, card, token, timeout):
    if recipe not in DEFAULTS["both"]:
        raise ValueError("Unknown project recipe")
    args = dict(project_id=29 if recipe in KIWI else 18,
                note=recipe + " " + json.dumps(summary(card), separators=(",", ":")))
    body = dict(jsonrpc="2.0", id=1, method="tools/call",
                params=dict(name="assistant_add_project_note", arguments=args))
    conn = http.client.HTTPSConnection("askdieter.ai", timeout=timeout)
    try:
        conn.request("POST", "/mcp", json.dumps(body),
                     {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Project note HTTP {response.status}")
        result = json.loads(response.read()).get("result")
        if not result or result.get("isError"):
            raise RuntimeError("Project note refused")
    finally:
        conn.close()


def smi(query):
    return subprocess.check_output(["nvidia-smi", "--query-" + query, "--format=csv,noheader,nounits"],
                                   text=True, timeout=5, stderr=subprocess.DEVNULL).strip()


def temperature():
    temp = int(smi("gpu=temperature.gpu"))
    if not 0 <= temp <= 82:
        raise RuntimeError("GPU temperature outside allowed range")
    return temp


def gpu_ready():
    try:
        temperature()
        return int(smi("gpu=memory.free")) >= 20 * 1024 and not smi("compute-apps=pid")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return False


@contextmanager
def exclusive(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def manifest(options):
    data = json.loads(options.manifest.read_text(encoding="utf-8-sig")) if options.manifest else {}
    if not isinstance(data, dict) or data.keys() - {"waves", "cycles", "timeout", "cooldown", "budget"}:
        raise ValueError("Unknown manifest fields")
    waves = data.get("waves", list(DEFAULTS[options.campaign]))
    if (not isinstance(waves, list) or not 1 <= len(waves) <= 32
            or any(w not in DEFAULTS["both"] for w in waves)):
        raise ValueError("Expected an ordered list of known recipes")
    data["waves"] = waves
    for name, default, maximum in (("cycles", 1, 100), ("timeout", 14400, 86400),
                                   ("cooldown", 60, 3600), ("budget", 86400, 604800)):
        value = getattr(options, name) if getattr(options, name) is not None else data.get(name, default)
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError("Invalid " + name)
        data[name] = value
    return data


def steps(data):
    for wave, recipe in enumerate(data["waves"] * data["cycles"]):
        for iteration in range(1, COUNTS.get(recipe, 1) + 1):
            yield f"{wave:04d}-{recipe}-{iteration}", recipe, iteration


def command(recipe, iteration, out, env):
    cmd = [sys.executable, "-m", "scripts."]
    if recipe in KIWI:
        cmd[-1] += "ask_deeter_bakeoff."
        if recipe == "hybrid":
            cmd[-1] += "sweep_hybrid"
            for key, flag in [("URL", "--a-url"), ("MODEL", "--a-model"), ("EMBEDDING", "--embedding")]:
                if env.get("DIETER_KIWI_" + key):
                    cmd += [flag, env["DIETER_KIWI_" + key]]
        else:
            if not all(env.get(key) for key in ("DIETER_KIWI_BASE", "DIETER_KIWI_TRAIN")):
                raise ValueError("Set DIETER_KIWI_BASE and DIETER_KIWI_TRAIN before the QLoRA wave")
            cmd[-1] += "train_qlora_router"
            cmd += ["--sweep", "--through", str(iteration), "--base", env["DIETER_KIWI_BASE"],
                    "--cases", env["DIETER_KIWI_TRAIN"]]
    elif recipe == "calibrate":
        cmd[-1] += "calcium_bakeoff.calibrate_eval"
    else:
        cmd[-1] += "calcium_bakeoff.run_bakeoff"
        cmd += ["--device", "cuda", "--preset", recipe, "--iteration", str(iteration),
                "--max-vram-gb", "20", "--resume"]
    return cmd + ["--out", str(out)]


def execute(cmd, gpu, deadline):
    env = {k: v for k, v in os.environ.items() if k not in ("DIETER_DEVICE_TOKEN", "DIETER_BUILD_TOKEN")}
    # The child retains its own lock if the orchestrator is interrupted.
    # Only the fixed module names from command() can reach this wrapper.
    wrapped = [sys.executable, "-m", "scripts.run_bertha_research_loop", "--worker", *cmd[2:]]
    with subprocess.Popen(wrapped, cwd=ROOT, env=env) as child:
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Iteration budget exhausted")
                try:
                    if child.wait(timeout=min(10, remaining)):
                        raise RuntimeError("Experiment failed")
                    break
                except subprocess.TimeoutExpired:
                    if gpu:
                        temperature()
        except BaseException:
            child.kill()
            raise


def run(data, folder, token):
    path = folder / "state.json"
    settings = {k: v for k, v in os.environ.items() if k.startswith(("DIETER_KIWI_", "DIETER_CALCIUM_"))}
    stamps = []
    for name in ("DIETER_KIWI_TRAIN", "DIETER_KIWI_BASE", "DIETER_CALCIUM_P4_MOVIE",
                 "DIETER_CALCIUM_MOVIES_DIR", "DIETER_KIWI_EMBEDDING"):
        if settings.get(name):
            source = Path(settings[name]).resolve()
            files = sorted(source.iterdir()) if source.is_dir() else [source]
            for item in files:
                if item.is_file():
                    stat = item.stat()
                    stamps.append((item, stat.st_size, stat.st_mtime_ns))
    identity = fingerprint([data["waves"], data["cycles"], settings, stamps])
    state = (json.loads(path.read_text()) if path.exists() else
             dict(identity=identity, completed=[], pending=[], cool_until=0))
    if state["identity"] != identity:
        raise ValueError("Campaign changed. Use another state directory.")
    deadline = time.monotonic() + data["budget"]

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("Campaign budget exhausted")
        return seconds

    def publish():
        if token:
            for key in state["pending"][:]:
                record = json.loads((folder / (key + ".json")).read_text())
                upload(record["recipe"], record["card"], token, min(20, remaining()))
                state["pending"].remove(key)
                write_json(path, state)

    publish()
    for key, recipe, iteration in steps(data):
        if key in state["completed"]:
            continue
        marker = folder / (key + ".json")
        out = folder / (key.rsplit("-", 1)[0] if recipe == "qlora" else key)
        if not marker.exists():
            cmd = command(recipe, iteration, out, settings)
            gpu = recipe != "calibrate" and (recipe != "hybrid" or bool(settings.get("DIETER_KIWI_URL")))
            if gpu:
                while time.time() < state["cool_until"] or not gpu_ready():
                    time.sleep(min(remaining(), data["cooldown"]))
            limit = time.monotonic() + min(data["timeout"], remaining())
            write_json(path, state)
            try:
                execute(cmd, gpu, limit)
            finally:
                if gpu:
                    state["cool_until"] = time.time() + data["cooldown"]
                    write_json(path, state)
            score = out / "scorecard.json"
            if recipe == "qlora":
                record = json.loads((out / f"adapter-{iteration-1:02d}" / "result.json").read_text())
                cfg = record["config"]
                card = dict(record["scores"], config=dict(iteration=iteration, rank=cfg["rank"],
                            clarify_weight=cfg["clarify_weight"], paired=int(cfg["arm"] == "paired")))
            else:
                card = json.loads(score.read_text())
            write_json(marker, dict(recipe=recipe, card=summary(card)))
        state["completed"].append(key)
        if token:
            state["pending"].append(key)
        write_json(path, state)
        publish()
    return state


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", choices=DEFAULTS, default="both")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--state-dir", type=Path)
    for name in ("timeout", "cooldown", "budget", "cycles"):
        parser.add_argument("--" + name, type=int)
    parser.add_argument("--no-upload", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    opts = parser.parse_args(argv)
    data = manifest(opts)
    if opts.dry_run:
        print(json.dumps([key for key, _, _ in steps(data)]))
        return
    folder = outside_git(opts.state_dir or LOCAL / opts.campaign)
    with exclusive(LOCAL / "research.lock"):
        run(data, folder, None if opts.no_upload else os.getenv("DIETER_DEVICE_TOKEN"))


def worker():
    import importlib
    modules = ("scripts.ask_deeter_bakeoff.sweep_hybrid", "scripts.ask_deeter_bakeoff.train_qlora_router",
               "scripts.calcium_bakeoff.calibrate_eval", "scripts.calcium_bakeoff.run_bakeoff")
    if sys.argv[2] not in modules:
        raise ValueError("Unexpected recipe")
    with exclusive(LOCAL / "iteration.lock"):
        importlib.import_module(sys.argv[2]).main(sys.argv[3:])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        worker()
    else:
        main()
