"""One read-only Windows coverage check for Studio research. Never grants clearance."""

import ctypes
import json
import os
from pathlib import Path
import re
import subprocess
import time

if __package__:
    from .research_probe import _nvidia
else:
    from research_probe import _nvidia


def _adapter(bus):
    # Resolve the PCI address to Windows' locally unique identifier without
    # creating a CUDA context. Support only a single, unlinked physical GPU.
    driver = ctypes.WinDLL(str(Path(os.environ["SystemRoot"]) / "System32" / "nvcuda.dll"))
    device, mask = ctypes.c_int(), ctypes.c_uint()
    parts = (ctypes.c_uint32 * 2)()
    if (driver.cuInit(0)
            or driver.cuDeviceGetByPCIBusId(ctypes.byref(device), bus.encode("ascii"))
            or driver.cuDeviceGetLuid(parts, ctypes.byref(mask), device)
            or mask.value != 1 or not any(parts)):
        raise ValueError
    return f"luid_0x{parts[1]:08x}_0x{parts[0]:08x}_phys_0"


def _snapshot():
    row = _nvidia("gpu=pci.bus_id,memory.used")
    match = re.fullmatch(r"0000([0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]), *([0-9]+)", row)
    if not match:
        raise ValueError
    bus, used = match.groups()
    pids = set()
    for line in _nvidia("compute-apps=gpu_bus_id,pid").splitlines():
        address, pid = line.split(", ")
        if address != "0000" + bus or not re.fullmatch("[1-9][0-9]*", pid) or pid in pids:
            raise ValueError
        pids.add(pid)
    return bus, int(used), pids


def _counters():
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = r"""
    $ErrorActionPreference = 'Stop'
    $paths = '\GPU Process Memory(*)\Dedicated Usage','\GPU Process Memory(*)\Shared Usage',
             '\GPU Engine(*)\Running Time','\GPU Adapter Memory(*)\Dedicated Usage'
    foreach ($set in (Get-Counter -Counter $paths -MaxSamples 2 -SampleInterval 1)) {
        foreach ($s in $set.CounterSamples) {
            '{0},{1},{2},{3},{4}' -f $s.Timestamp.ToFileTimeUtc(),$s.InstanceName,
                $s.Path.Split('\')[-1],$s.RawValue,$s.Status
        }
    }
    """
    return subprocess.check_output(
        [str(exe), "-NoProfile", "-NonInteractive", "-Command", command],
        timeout=7, stderr=subprocess.DEVNULL, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
    )


def _windows(rows, adapter, start, end):
    """Keep the two memory snapshots and cumulative engine times on one adapter."""
    samples = {}
    for row in rows.splitlines():
        ticks, instance, counter, raw, status = row.split(",")
        measured = int(ticks) / 10_000_000 - 11644473600
        if status != "0" or not raw.isdecimal() or not start <= measured <= end:
            raise ValueError
        match = re.fullmatch(
            r"(?:pid_([1-9][0-9]*)_)?(luid_0x[0-9a-f]{8}_0x[0-9a-f]{8}_phys_[0-9]+)"
            r"(?:_eng_([0-9]+)_engtype_([a-z0-9_]+))?", instance)
        if not match:
            raise ValueError
        pid, target, engine, kind = match.groups()
        if target != adapter:
            if target.split("_phys_")[0] == adapter.split("_phys_")[0]:
                raise ValueError
            continue
        memory, engines = samples.setdefault(measured, ({"dedicated usage": {}, "shared usage": {}}, {}))
        if engine is not None:
            key = pid, int(engine), kind
            if not pid or counter != "running time" or key in engines:
                raise ValueError
            engines[key] = int(raw)
        else:
            if counter not in memory or pid in memory[counter] or (not pid and counter != "dedicated usage"):
                raise ValueError
            memory[counter][pid] = int(raw)

    first, last = samples
    if last <= first:
        raise ValueError
    (before, old), (after, new) = samples.values()
    if not old or old.keys() != new.keys() or any(new[k] < old[k] for k in old):
        raise ValueError
    engine_ids = {(engine, kind) for _, engine, kind in old}
    processes = {pid for pid, _, _ in old}
    if (len(old) != len(engine_ids) * len(processes)
            or {i for i, _ in engine_ids} != set(range(len(engine_ids)))):
        raise ValueError
    allocated = set()
    for memory in (before, after):
        dedicated = memory["dedicated usage"]
        if dedicated.keys() != processes | {None} or memory["shared usage"].keys() != processes:
            raise ValueError
        allocated.update(pid for pid in processes if dedicated[pid] or memory["shared usage"][pid])
    # Retain activity independently of allocations. A process can use an
    # engine even when both memory snapshots show zero for that process.
    active = {(pid, engine) for (pid, engine, kind), value in new.items()
              if value > old[pid, engine, kind]}
    return allocated, len(engine_ids), active, after["dedicated usage"][None] >> 20


def check():
    unknown = {"gpu": "unknown"}
    try:
        start = time.time()
        bus, _, pids = _snapshot()
        rows = _counters()
        current, used, latest = _snapshot()
        # Loading CUDA can register this process as a memory user. Resolve
        # the adapter only after both samples, then exit this one-shot tool.
        adapter = _adapter(bus)
        end = time.time()
        if bus != current or pids != latest or not 0 < end - start < 15:
            return unknown
        allocated, engines, active, dedicated = _windows(rows, adapter, start, end)
    except (AttributeError, KeyError, OSError, subprocess.SubprocessError, ValueError):
        return unknown
    # Counts are observations, never proof of complete graphics or imaging coverage.
    active_users = {pid for pid, _ in active}
    return {
        "gpu": "busy" if pids or allocated or active else "unknown",
        "nvidia_processes": len(pids), "windows_memory_users": len(allocated),
        "windows_only": len(allocated - pids), "nvidia_only": len(pids - allocated),
        "engines_observed": engines, "engines_active": len({engine for _, engine in active}),
        "active_users": len(active_users), "active_outside_nvidia": len(active_users - pids),
        "nvidia_used_mib": used, "windows_dedicated_mib": dedicated,
    }


if __name__ == "__main__":
    print(json.dumps(check()))
