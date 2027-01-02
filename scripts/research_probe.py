"""Read-only Windows measurements for Studio Now. Keep process information here."""

import ctypes
import os
import re
import shutil
import subprocess
import time
from xml.etree import ElementTree as ET

MAX_TEMP_C = 82
MIN_FREE_VRAM_MIB = 20 * 1024
MAX_UTIL_PERCENT = 25
DESKTOP_MAX_MIB = 1536
OS_UNMATCHED_MAX_MIB = 64
_MIB = 1024 * 1024


def _nvidia_exe():
    if os.name == "nt":
        return os.path.join(os.environ["SystemRoot"], "System32", "nvidia-smi.exe")
    return shutil.which("nvidia-smi")


def _nvidia(query):
    # Use the system driver utility, never an executable from the working directory.
    exe = os.path.join(os.environ["SystemRoot"], "System32", "nvidia-smi.exe")
    return subprocess.check_output(
        [exe, "--query-" + query, "--format=csv,noheader,nounits"],
        timeout=2, stderr=subprocess.DEVNULL, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
    ).strip()


def _nvidia_xml():
    exe = _nvidia_exe()
    if not exe:
        raise FileNotFoundError("nvidia-smi not found")
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    return subprocess.check_output(
        [exe, "-q", "-x"],
        timeout=4, stderr=subprocess.DEVNULL, text=True, **kwargs,
    )


def _adapter_for_pci(pci_device_id):
    """Resolve the single DirectX adapter LUID string matching nvidia-smi's pci_device_id."""
    if os.name != "nt" or not re.fullmatch(r"[0-9A-Fa-f]{8}", pci_device_id or ""):
        return None
    device_id = int(pci_device_id[:4], 16)
    vendor_id = int(pci_device_id[4:], 16)
    try:
        import winreg

        matches = []
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\DirectX") as key:
            for i in range(winreg.QueryInfoKey(key)[0]):
                try:
                    with winreg.OpenKey(key, winreg.EnumKey(key, i)) as entry:
                        if (winreg.QueryValueEx(entry, "VendorId")[0] == vendor_id and
                                winreg.QueryValueEx(entry, "DeviceId")[0] == device_id):
                            matches.append(winreg.QueryValueEx(entry, "AdapterLuid")[0])
                except OSError:
                    continue
        if len(matches) == 1:
            luid = matches[0]
            return f"luid_0x{luid >> 32:08x}_0x{luid & 0xffffffff:08x}_phys_0"
    except OSError:
        pass
    return None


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
        timeout=5, stderr=subprocess.DEVNULL, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
    )


def _metric(gpu, field, unit):
    matched = re.fullmatch(r"(\d+)\s+" + re.escape(unit), (gpu.findtext(field) or "").strip())
    if not matched:
        raise ValueError(f"Missing GPU measurement: {field}")
    return int(matched[1])


def _used_memory_bytes(text):
    value = (text or "").strip()
    if value in ("", "N/A", "[N/A]"):
        return None
    matched = re.fullmatch(r"(\d+)\s+MiB", value)
    if not matched:
        raise ValueError("Invalid GPU process memory")
    return int(matched[1]) * _MIB


def _parse_windows_usage(counters, started, clients, target_adapter=None):
    """Parse Windows GPU dedicated memory counters for the single target adapter."""
    now = time.time()
    if not isinstance(counters, str) or not 0 <= now - started <= 10:
        return None
    by_adapter = {}
    for line in counters.splitlines():
        if not line:
            continue
        match = re.fullmatch(
            r"pid_([0-9]+)_(luid_0x[0-9a-f]+_0x[0-9a-f]+_phys_[0-9]+),([0-9]+),0,([0-9]+)", line
        )
        if not match:
            return None
        pid_text, adapter, usage, ticks = match.groups()
        measured = int(ticks) / 10_000_000 - 11644473600
        if not started - 1.0 <= measured <= now + 1.0:
            return None
        pid = int(pid_text)
        table = by_adapter.setdefault(adapter, {})
        if pid in table:
            return None
        table[pid] = int(usage)
    if not by_adapter:
        return None
    if target_adapter is not None:
        if target_adapter not in by_adapter:
            return None
        selected = by_adapter[target_adapter]
    else:
        active = {
            adapter for adapter, table in by_adapter.items()
            if any(table.get(pid, 0) > 0 for pid in clients)
        }
        if len(active) > 1:
            return None
        if len(active) == 1:
            selected = by_adapter[next(iter(active))]
        elif len(by_adapter) == 1:
            selected = next(iter(by_adapter.values()))
        else:
            selected = {}
            for table in by_adapter.values():
                for pid, used in table.items():
                    if used > selected.get(pid, 0):
                        selected[pid] = used
    # Reject unaccounted allocations above the small OS headroom on this adapter.
    for pid, used in selected.items():
        if pid not in clients and used > OS_UNMATCHED_MAX_MIB * _MIB:
            return None
    return selected


def gpu_sample(xml_query=_nvidia_xml, usage=_windows_usage, adapter_lookup=_adapter_for_pci):
    """Measure GPU headroom and classify desktop vs competing workloads locally (Bertha live rule)."""
    started = time.time()
    unknown = {"gpu": "unknown", "reason": "unknown"}
    try:
        xml = xml_query()
        if not isinstance(xml, str) or not xml.strip():
            return unknown
        gpus = ET.fromstring(xml).findall("gpu")
        if len(gpus) != 1:
            return unknown
        gpu = gpus[0]
        vram = _metric(gpu, "fb_memory_usage/free", "MiB")
        total = _metric(gpu, "fb_memory_usage/total", "MiB")
        temp_c = _metric(gpu, "temperature/gpu_temp", "C")
        gpu_util = _metric(gpu, "utilization/gpu_util", "%")
        memory_util = _metric(gpu, "utilization/memory_util", "%")
        if not (0 < vram <= total and 0 < temp_c <= 130
                and 0 <= gpu_util <= 100 and 0 <= memory_util <= 100):
            return unknown
        rows = gpu.find("processes")
        if rows is None or (rows.text or "").strip():
            return unknown
        clients = {}
        for row in rows:
            if row.tag != "process_info":
                return unknown
            pid_text = (row.findtext("pid") or "").strip()
            if not re.fullmatch(r"[1-9][0-9]*", pid_text):
                return unknown
            pid = int(pid_text)
            role = (row.findtext("type") or "").strip()
            if pid in clients or role not in ("C", "C+G", "G"):
                return unknown
            clients[pid] = (role, _used_memory_bytes(row.findtext("used_memory")))
    except (AttributeError, ET.ParseError, KeyError, OSError, subprocess.SubprocessError, ValueError):
        return unknown

    base = {
        "vram": vram,
        "vram_total": total,
        "gpu_util": gpu_util,
        "memory_util": memory_util,
        "temp_c": temp_c,
    }
    driver_model = (gpu.findtext("driver_model/current_dm") or "").strip()
    pci_device_id = (gpu.findtext("pci/pci_device_id") or "").strip()
    needs_counters = driver_model == "WDDM" or any(mem is None for _, mem in clients.values())
    memory = None
    if needs_counters:
        try:
            target = adapter_lookup(pci_device_id)
            memory = _parse_windows_usage(usage(), started, clients, target_adapter=target)
        except (AttributeError, KeyError, OSError, subprocess.SubprocessError, ValueError):
            memory = None

    pure_compute = sum(1 for role, _ in clients.values() if role == "C")
    if needs_counters and memory is None:
        # Preserve hard safety blocks already verified from nvidia-smi; otherwise fail closed.
        if temp_c > MAX_TEMP_C:
            return {**base, "gpu": "busy", "reason": "hot"}
        if vram < MIN_FREE_VRAM_MIB:
            return {**base, "gpu": "busy", "reason": "memory"}
        if pure_compute > 0:
            return {**base, "gpu": "busy", "reason": "clients", "competing": pure_compute,
                    "compute_clients": pure_compute}
        return {**base, "gpu": "unknown", "reason": "unknown"}

    desktop = 0
    competing = 0
    for pid, (role, xml_bytes) in clients.items():
        used_bytes = xml_bytes if xml_bytes is not None else memory.get(pid, 0)
        if role in ("C+G", "G") and used_bytes <= DESKTOP_MAX_MIB * _MIB:
            desktop += 1
        else:
            competing += 1

    base["desktop_clients"] = desktop
    base["competing"] = competing
    if temp_c > MAX_TEMP_C:
        return {**base, "gpu": "busy", "reason": "hot"}
    if vram < MIN_FREE_VRAM_MIB:
        return {**base, "gpu": "busy", "reason": "memory"}
    if competing > 0:
        # A large graphics allocation also blocks this check. Only a C client
        # is positive evidence of a compute process. Send aggregate counts only.
        return {**base, "gpu": "busy", "reason": "clients", "compute_clients": pure_compute}
    if max(gpu_util, memory_util) > MAX_UTIL_PERCENT:
        return {**base, "gpu": "busy", "reason": "activity"}
    return {**base, "gpu": "clear", "reason": "ready"}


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
