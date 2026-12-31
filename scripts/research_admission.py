"""Local measurements for Studio's restricted journal. No dispatch or GPU clearance."""

import os
from pathlib import Path
import re
import subprocess
import time

from apps.issues.research_jobs import LocalGPU, Sample
from scripts.research_probe import _nvidia, cpu_ram


# Match the known #403 module invocation. Inspect arguments inside the local
# query only. Do not return command lines, paths, identities or even a PID.
_IMAGING_QUERY = r"""
$ErrorActionPreference = 'Stop'
$processes = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%.exe'" -Property CommandLine
foreach ($process in $processes) {
    if ($process.CommandLine -match '^\s*(?:"[^"]+"|\S+)\s+-m\s+model1\.train(?:\s|$)') {
        'detected'
        break
    }
}
"""


def imaging_activity():
    """Positive evidence only. A missing match cannot exclude another invocation."""
    try:
        exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.check_output(
            [str(exe), "-NoProfile", "-NonInteractive", "-Command", _IMAGING_QUERY],
            timeout=3, stderr=subprocess.DEVNULL, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.strip() == "detected":
            return True
    except (AttributeError, KeyError, OSError, subprocess.SubprocessError, UnicodeError):
        pass
    return None


def _gpu_usage():
    """Single adapter only. An empty compute list says nothing about graphics."""
    try:
        free = _nvidia("gpu=memory.free")
        if re.fullmatch("[0-9]+", free):
            pids = _nvidia("compute-apps=pid").splitlines()
            if len(set(pids)) == len(pids) and all(re.fullmatch("[1-9][0-9]*", p) for p in pids):
                return int(free), len(pids)
    except (AttributeError, KeyError, OSError, subprocess.SubprocessError, ValueError):
        pass
    return None, None


def measure(challenge, resource):
    """Use as Journal(measure=measure). Never accept the Now display event here."""
    if resource not in ("cpu", "gpu"):
        return None
    started = time.monotonic()
    free_vram = gpu = None
    if resource == "gpu":
        imaging = imaging_activity()
        free_vram, count = _gpu_usage()
        # Counter coverage has not been established on the paired desktop.
        gpu = LocalGPU(challenge, count, graphics_processes=None, active_engines=None,
                       imaging_active=imaging)
    available = cpu_ram()
    if available is None:
        return None
    return Sample(started, *available, free_vram, gpu)
