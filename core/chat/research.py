"""Short-lived, display-only research measurements. Never a launch permit."""

import secrets
import threading
import time


LEASE_TTL = 15
REFRESH_AFTER = 8
# A 5s idle poll plus a 2.5s probe can put the next result 20s after issue.
VIEW_TTL = 25


class ResearchMonitor:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.pending = {}
        self.latest = {}

    def exchange(self, owner, device, pinned, event):
        """Issue a one-use measurement request on the existing Ask wait response."""
        if not device or device != pinned or owner is None:
            return {}
        with self.lock:
            now = self.clock()
            key = (owner, device)
            previous = self.pending.get(key)
            if previous:
                issued, token = previous
                if now - issued < LEASE_TTL:
                    if not isinstance(event, dict) or event.get("lease") != token:
                        return {}
                    del self.pending[key]
                    self.latest[key] = issued, _summary(event)
                else:
                    del self.pending[key]
            last = self.latest.get(key)
            if last and now - last[0] < REFRESH_AFTER:
                return {}
            token = secrets.token_hex(16)
            self.pending[key] = now, token
            return {"research_probe": token}

    def view(self, owner, pinned):
        with self.lock:
            last = self.latest.get((owner, pinned))
            if last:
                age = self.clock() - last[0]
                if 0 <= age < VIEW_TTL:
                    return dict(last[1], sample_age=int(age))
        return _summary({})


def _summary(event):
    def reading(key, limit):
        value = event.get(key)
        return value if type(value) is int and 0 <= value <= limit else None

    cpu = reading("cpu", 100)
    ram = reading("ram", 2**30)
    vram = reading("vram", 2**30)
    gpu_util = reading("gpu_util", 100)
    memory_util = reading("memory_util", 100)
    temp_c = reading("temp_c", 130)
    competing = reading("competing", 1000)
    gpu = event.get("gpu")
    reason = event.get("reason")

    metrics = []
    if gpu_util is not None:
        metrics.append(f"{gpu_util}% GPU util")
    if reason == "activity" and memory_util is not None and memory_util > 25:
        metrics.append(f"{memory_util}% mem util")
    if vram:
        metrics.append(f"{vram} MiB VRAM free")
    if temp_c:
        metrics.append(f"{temp_c} °C")
    details = ", ".join(metrics)

    if gpu == "clear" and vram:
        gpu_status = f"Ready · {details}"
    elif gpu == "busy":
        if reason == "hot":
            lead = "Blocked: GPU temperature above 82 °C"
        elif reason == "memory":
            lead = "Blocked: low free VRAM"
        elif reason == "clients":
            if competing and competing > 0:
                noun = "workload" if competing == 1 else "workloads"
                lead = f"Blocked: {competing} competing GPU {noun}"
            else:
                lead = "Blocked: competing GPU workload"
        elif reason == "activity":
            lead = "Blocked: high GPU utilization"
        else:
            lead = "Blocked by GPU activity"
        gpu_status = f"{lead} ({details})" if details else lead
    else:
        lead = "Blocked until GPU use can be verified"
        gpu_status = f"{lead} ({details})" if details else lead
    return {
        "cpu": f"{cpu}% free, {ram} MiB RAM available" if None not in (cpu, ram) else "Unknown",
        "gpu": gpu_status,
    }


monitor = ResearchMonitor()
