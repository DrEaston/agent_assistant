"""Read-only workstation check. Optionally probe 127.0.0.1 with --port PORT."""

import argparse
from http.client import HTTPException
import json
from pathlib import Path
import platform
import subprocess
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.security.monitor import RuleBaselineMonitor, local_request
from scripts.eval_trusted_monitor import SMOKE, evaluate


def hardware():
    info = {"python": platform.python_version(), "pytorch": None, "cuda_available": None,
            "cuda_build": None, "gpus": []}
    try:
        import torch
        info.update(pytorch=torch.__version__, cuda_build=torch.version.cuda,
                    cuda_available=torch.cuda.is_available())
        if info["cuda_available"]:
            for i in range(torch.cuda.device_count()):
                gpu = torch.cuda.get_device_properties(i)
                info["gpus"].append({"name": gpu.name, "vram_mib": gpu.total_memory // 2**20})
    except (ImportError, OSError, RuntimeError, AssertionError) as exc:
        info["torch_error"] = type(exc).__name__
    if not info["gpus"]:
        try:
            output = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                text=True, timeout=5, stderr=subprocess.DEVNULL)
            for line in output.splitlines():
                name, memory = line.rsplit(",", 1)
                info["gpus"].append({"name": name, "vram_mib": int(memory)})
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return info


def check(port=None):
    report = hardware()
    report["server_reachable"] = None
    if port is not None:
        try:
            response = local_request(port, "/v1/models")
            report["server_reachable"] = isinstance(response, dict) and isinstance(response.get("data"), list)
        except (HTTPException, OSError, ValueError):
            report["server_reachable"] = False
    report["baseline_scenarios"] = len(SMOKE)
    report["baseline_latency_ms"] = evaluate(RuleBaselineMonitor(), SMOKE)["latency_ms"]
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int)
    print(json.dumps(check(parser.parse_args().port), indent=2))
