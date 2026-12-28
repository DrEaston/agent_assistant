"""Read-only Windows measurements for Studio Now. Keep process information here."""

import ctypes
import os
import subprocess
import time


def _nvidia(query):
    # Use the system driver utility, never an executable from the working directory.
    exe = os.path.join(os.environ["SystemRoot"], "System32", "nvidia-smi.exe")
    return subprocess.check_output(
        [exe, "--query-" + query, "--format=csv,noheader,nounits"],
        timeout=2, stderr=subprocess.DEVNULL, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
    ).strip()


def gpu_sample(query=_nvidia):
    free = query("gpu=memory.free")
    rows = query("compute-apps=pid,used_gpu_memory")
    if not free.isdecimal():
        return {"gpu": "unknown"}
    for row in rows.splitlines():
        fields = row.split(",")
        if len(fields) != 2 or not all(value.strip().isdecimal() for value in fields):
            return {"gpu": "unknown"}
    return {"gpu": "busy" if rows else "clear", "vram": int(free)}


def _times(kernel):
    ticks = (ctypes.c_ulonglong * 3)()
    if not kernel.GetSystemTimes(*(ctypes.byref(ticks, i * 8) for i in range(3))):
        raise OSError
    return ticks[0], ticks[1] + ticks[2]


def sample(lease):
    result = {"lease": lease}
    try:
        kernel = ctypes.windll.kernel32
        idle, total = _times(kernel)
        time.sleep(0.1)
        idle2, total2 = _times(kernel)
        # MEMORYSTATUSEX begins with two DWORDs and seven unsigned 64-bit values.
        memory = (ctypes.c_ulonglong * 8)(64)
        if kernel.GlobalMemoryStatusEx(memory) and total2 > total:
            result.update(cpu=100 * (idle2 - idle) // (total2 - total), ram=memory[2] >> 20)
    except (AttributeError, OSError):
        pass
    try:
        result.update(gpu_sample())
    except (AttributeError, KeyError, OSError, subprocess.SubprocessError, ValueError):
        result["gpu"] = "unknown"
    return result
