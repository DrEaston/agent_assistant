"""One-time, signed-in Kiwi setup for the Windows Lab companion. Never starts a run."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile

from scripts.ask_deeter_bakeoff import cases
from scripts.research_artifacts import outside_git

ROOT = Path(__file__).resolve().parents[1]
RELEASE = "https://github.com/ggml-org/llama.cpp/releases/download/b13759/"
CPU_SHA = "d19bc55b02fa0d1ed29f3b7b5330b3b710a50a1c8bc63321d8b9d47fa9530027"
PACKAGES = (
    ("cudart-llama-bin-win-cuda-12.4-x64.zip",
     "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6",
     ("cublas64_12.dll", "cublasLt64_12.dll", "cudart64_12.dll")),
    ("llama-b13759-bin-win-cuda-12.4-x64.zip",
     "d6f69089d0e50ac900353c24c66777c274445cf5846e007a1b9b5821a2772d40",
     ("ggml-cuda.dll",)),
)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stage_cuda(folder):
    for name, expected, members in PACKAGES:
        archive = folder / name
        with urllib.request.urlopen(RELEASE + name, timeout=120) as src, archive.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        if digest(archive) != expected:
            raise ValueError("Unexpected CUDA package checksum")
        with zipfile.ZipFile(archive) as package:
            for member in members:
                with package.open(member) as src, (folder / member).open("xb") as dst:
                    shutil.copyfileobj(src, dst)


def has_cuda(server):
    result = subprocess.run([server, "--list-devices"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            timeout=30, check=True)
    return bool(re.search(rb"(?m)^\s*CUDA\d+:", result.stdout))


def require_idle():
    journal = Path(os.environ["LOCALAPPDATA"]) / "Dieter/lab-state/current.json"
    if json.loads(journal.read_text(encoding="utf-8-sig")) != {}:
        raise RuntimeError("Lab has unfinished work. Retry after it clears.")
    powershell(r"""
$task = Get-ScheduledTask -TaskName 'Deeter Ask - Bertha P24'
if ($task.State -ne 'Running') { throw 'The paired companion must be running.' }
$jobs = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%.exe'" |
    Where-Object { $_.CommandLine -match 'lab_runner\.py"?\s+--supervise\b|(?:ask_deeter|calcium)_bakeoff[.\\/]' }
if ($jobs -or (Get-Process -Name llama-server -ErrorAction SilentlyContinue)) { throw 'Lab or server busy.' }
""")


def powershell(command, **settings):
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'\n" + command], check=True,
                   env=dict(os.environ, **settings), cwd=ROOT)


def ensure_cuda(kiwi):
    runtime = kiwi / "runtime"
    server = runtime / "llama-server.exe"
    if has_cuda(server):
        return
    # These plugins match only the original Windows x64 CPU distribution.
    archive = kiwi / "runtime.zip"
    if digest(archive) != CPU_SHA:
        raise ValueError("Expected the original llama.cpp b13759 CPU package")
    with zipfile.ZipFile(archive) as package:
        for name in ("llama-server.exe", "llama-server-impl.dll", "ggml.dll", "ggml-base.dll", "llama.dll"):
            if digest(runtime / name) != hashlib.sha256(package.read(name)).hexdigest():
                raise ValueError("Installed llama.cpp differs from its original package")
    with tempfile.TemporaryDirectory(dir=kiwi) as tmp:
        stage = Path(tmp)
        stage_cuda(stage)
        files = [name for _, _, members in PACKAGES for name in members]
        for name in files:
            if (runtime / name).exists() and digest(runtime / name) != digest(stage / name):
                raise ValueError("Refusing to replace an existing CUDA library")
        require_idle()
        added = []
        try:
            for name in files:  # Install the backend last. Never replace existing files.
                target = runtime / name
                if not target.exists():
                    os.link(stage / name, target)
                    added.append(target)
            if not has_cuda(server):
                raise RuntimeError("The server still cannot see CUDA")
        except Exception:
            for target in reversed(added):
                if target.samefile(stage / target.name):
                    target.unlink()
            raise


def frozen_training(folder):
    # Older pinned runners require a file before build_argv can omit --cases.
    # Only materialize TRAIN. frozen_splits itself adds the permission pairs.
    splits = cases.frozen_splits()
    cases.assert_disjoint_splits(*splits.values(), cases.load())
    data = "".join(json.dumps(row, sort_keys=True) + "\n" for row in cases.load(training=True)).encode()
    path = outside_git(folder) / "kiwi-train-v1.jsonl"
    if not path.exists():
        with path.open("xb") as stream:
            stream.write(data)
    if path.read_bytes() != data or cases.frozen_splits(path) != splits:
        raise ValueError("Local training file differs from the frozen splits")
    return path


def install():
    require_idle()
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    if (git("branch", "--show-current") != "main" or git("status", "--porcelain")
            or git("rev-parse", "HEAD") != git("rev-parse", "origin/main")):
        raise RuntimeError("Use a clean, updated checkout of main")
    home = Path.home() / "Deeter"
    lab = home / "companion/lab-v2"
    research = home / "research"
    kiwi = research / "kiwi8"
    runner = (lab / "scripts/lab_runner.py").read_text(encoding="utf8")
    legacy = any(line.strip() == 'data["ask"] = identity(self.cases)' for line in runner.splitlines())
    override = os.getenv("DIETER_KIWI_CASES", "")
    configure = legacy and not override
    if configure:
        override = str(frozen_training(kiwi))
    python = research / ".venv/Scripts/python.exe"
    env = dict(os.environ, DIETER_LAB_PYTHON=str(python), DIETER_KIWI_CASES=override,
               DIETER_KIWI_BASE=str(research / "models/Qwen3-8B"),
               DIETER_KIWI_GGUF=str(kiwi / "Qwen3-8B-Q4_K_M.gguf"),
               DIETER_KIWI_LLAMA_SERVER=str(kiwi / "runtime/llama-server.exe"),
               PYTHONPATH=str(home / "imaging/packages"), PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    subprocess.run([python, "-m", "scripts.ask_deeter_bakeoff.preflight"], env=env, cwd=ROOT, check=True)
    ensure_cuda(kiwi)
    require_idle()
    if configure:
        powershell("""
$key = 'DIETER_KIWI_CASES'
$saved = [Environment]::GetEnvironmentVariable($key, 'User')
if ($saved -and $saved -ne $env:KIWI_TRAIN) { throw 'Existing user setting differs. Left it unchanged.' }
if (!$saved) { [Environment]::SetEnvironmentVariable($key, $env:KIWI_TRAIN, 'User') }
""", KIWI_TRAIN=override)
    subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                    str(ROOT / "scripts/sync_bertha_lab.ps1"), "-NoPull"], cwd=ROOT, check=True)
    print("Kiwi setup complete. No campaign queued.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true", required=True,
                        help="Add missing CUDA libraries, configure legacy cases and sync the idle companion")
    parser.parse_args()
    install()
