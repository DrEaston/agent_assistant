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
                return {"cpu": "Unknown", "gpu": "GPU reading expired. Waiting for a fresh sample."}
        return {"cpu": "Unknown", "gpu": "Waiting for a GPU reading."}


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
    compute = reading("compute_clients", 1000)
    desktop = reading("desktop_clients", 1000)
    gpu = event.get("gpu")
    reason = event.get("reason")

    metrics = []
    if gpu_util is not None:
        metrics.append(f"{gpu_util}% GPU load")
    if reason == "activity" and memory_util is not None:
        metrics.append(f"{memory_util}% memory load")
    if vram:
        metrics.append(f"{vram} MiB VRAM free")
    if temp_c:
        metrics.append(f"{temp_c} °C")
    details = ", ".join(metrics)

    # This is one advisory sample. The local launch check has its own
    # sampling window and reservations, and older probes send no reason.
    if gpu == "clear" and vram:
        lead = "GPU check clear"
        if desktop and competing == 0:
            lead = "Desktop graphics present. No competing workload detected"
    elif gpu == "busy":
        if reason == "hot":
            lead = "Blocked: GPU temperature above 82 °C"
        elif reason == "memory":
            lead = "Blocked: low free VRAM"
        elif reason == "clients":
            if competing and compute and compute <= competing:
                noun = "process" if compute == 1 else "processes"
                lead = f"Blocked: {compute} GPU compute {noun} detected"
            elif competing and compute == 0:
                lead = "Blocked: a graphics app has a large GPU memory allocation"
            else:
                lead = "Blocked: possible competing GPU workload"
        elif reason == "activity":
            lead = "Blocked: GPU or memory load exceeded 25% in this sample"
            if competing == 0:
                lead += ". No competing workload detected"
        else:
            lead = "GPU check blocked. This reading can't distinguish graphics from compute"
    else:
        lead = "GPU check incomplete"
    return {
        "cpu": f"{cpu}% free, {ram} MiB RAM available" if None not in (cpu, ram) else "Unknown",
        "gpu": f"{lead} ({details})" if details else lead,
    }


monitor = ResearchMonitor()
