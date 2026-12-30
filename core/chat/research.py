"""Short-lived, display-only research measurements. Never a launch permit."""

import secrets
import threading
import time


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
                if now - issued < 15:
                    if not isinstance(event, dict) or event.get("lease") != token:
                        return {}
                    del self.pending[key]
                    self.latest[key] = issued, _summary(event)
                else:
                    del self.pending[key]
            last = self.latest.get(key)
            if last and now - last[0] < 8:
                return {}
            token = secrets.token_hex(16)
            self.pending[key] = now, token
            return {"research_probe": token}

    def view(self, owner, pinned):
        with self.lock:
            last = self.latest.get((owner, pinned))
            if last:
                age = self.clock() - last[0]
                if 0 <= age < 15:
                    return dict(last[1], sample_age=int(age))
        return _summary({})


def _summary(event):
    def reading(key, limit):
        value = event.get(key)
        return value if type(value) is int and 0 <= value <= limit else None

    cpu = reading("cpu", 100)
    ram = reading("ram", 2**30)
    vram = reading("vram", 2**30)
    gpu = event.get("gpu")
    return {
        "cpu": f"{cpu}% free, {ram} MiB RAM available" if None not in (cpu, ram) else "Unknown",
        "gpu": ("Blocked by GPU activity" if gpu == "busy" else
                f"No compute processes reported, {vram} MiB VRAM free" if gpu == "clear" and vram
                else "Blocked until GPU use can be verified"),
    }


monitor = ResearchMonitor()
