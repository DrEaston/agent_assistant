"""Read-only Windows measurements for Studio Now. Keep process information here."""

import ctypes
import os
import re
import subprocess
import time


def _nvidia(query):
    # Use the system driver utility, never an executable from the working directory.
    exe = os.path.join(os.environ["SystemRoot"], "System32", "nvidia-smi.exe")
    return subprocess.check_output(
        [exe, "--query-" + query, "--format=csv,noheader,nounits"],
        timeout=2, stderr=subprocess.DEVNULL, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
    ).strip()


def _windows_usage():
    # Fixed command only. No driver output is interpolated into PowerShell.
    exe = os.path.join(os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    command = r"""
    $ErrorActionPreference = 'Stop'
    $samples = (Get-Counter '\GPU Process Memory(*)\Dedicated Usage').CounterSamples
    foreach ($item in $samples) {
        '{0},{1},{2},{3}' -f $item.InstanceName,$item.RawValue,$item.Status,$item.Timestamp.ToFileTimeUtc()
    }
    """
    return subprocess.check_output(
        [exe, "-NoProfile", "-NonInteractive", "-Command", command],
        timeout=3, stderr=subprocess.DEVNULL, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
    )


def _confirmed_activity(pids, counters, started):
    """Corroborate activity only. Windows may also list unrelated graphics processes."""
    now = time.time()
    if not 0 <= now - started <= 5:
        return False
    seen = set()
    adapters = {}
    for line in counters.splitlines():
        match = re.fullmatch(
            r"pid_([0-9]+)_(luid_0x[0-9a-f]+_0x[0-9a-f]+_phys_[0-9]+),([0-9]+),0,([0-9]+)", line
        )
        if not match:
            return False
        pid, adapter, usage, ticks = match.groups()
        measured = int(ticks) / 10_000_000 - 11644473600
        if not started <= measured <= now:
            return False
        if (pid, adapter) in seen:
            return False
        seen.add((pid, adapter))
        # A second adapter can have an empty allocation for the same process.
        if pid in pids and int(usage):
            if pid in adapters:
                return False
            adapters[pid] = adapter
    return adapters.keys() == pids and len(set(adapters.values())) == 1


def gpu_sample(query=_nvidia, usage=_windows_usage):
    started = time.time()
    free = query("gpu=memory.free")
    rows = query("compute-apps=pid,used_gpu_memory")
    unknown = {"gpu": "unknown"}
    if not free.isdecimal() or not int(free) or not isinstance(rows, str):
        return unknown
    # An empty compute list cannot exclude graphics workloads.
    if rows == "":
        return {"gpu": "unknown", "vram": int(free)}
    pids = set()
    fallback = False
    for row in rows.splitlines():
        match = re.fullmatch(r"([1-9][0-9]*),\s*([0-9]+|\[N/A\]|N/A)", row)
        if not match or match[1] in pids:
            return unknown
        pids.add(match[1])
        if match[2].isdecimal():
            if not int(match[2]):
                return unknown
        else:
            fallback = True
    if fallback:
        try:
            if not _confirmed_activity(pids, usage(), started):
                return unknown
        except (AttributeError, KeyError, OSError, subprocess.SubprocessError, ValueError):
            return unknown
    return {"gpu": "busy", "vram": int(free)}


def _times(kernel):
    ticks = (ctypes.c_ulonglong * 3)()
    if not kernel.GetSystemTimes(*(ctypes.byref(ticks, i * 8) for i in range(3))):
        raise OSError
    return ticks[0], ticks[1] + ticks[2]


def cpu_ram():
    """Measure available CPU percent and physical MiB locally, without a GPU query."""
    try:
        kernel = ctypes.windll.kernel32
        idle, total = _times(kernel)
        time.sleep(0.1)
        idle2, total2 = _times(kernel)
        # MEMORYSTATUSEX begins with two DWORDs and seven unsigned 64-bit values.
        memory = (ctypes.c_ulonglong * 8)(64)
        if (kernel.GlobalMemoryStatusEx(memory) and 0 <= memory[2] <= memory[1]
                and total2 > total and 0 <= idle2 - idle <= total2 - total):
            return 100 * (idle2 - idle) // (total2 - total), memory[2] >> 20
    except (AttributeError, OSError):
        pass
    return None


def sample(lease):
    result = {"lease": lease}
    available = cpu_ram()
    if available is not None:
        result.update(cpu=available[0], ram=available[1])
    try:
        result.update(gpu_sample())
    except (AttributeError, KeyError, OSError, subprocess.SubprocessError, ValueError):
        result["gpu"] = "unknown"
    return result
