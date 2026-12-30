"""Offline server lifecycle shared by local routing experiments."""
from contextlib import contextmanager, suppress
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time

from scripts.lab_runner import kill_tree
from .models import Local


def inventory(server):
    # Local normalizes localhost to a numeric loopback and rejects cloud models.
    # HTTPConnection ignores proxy settings and never follows redirects.
    conn = HTTPConnection(server.host, server.port, timeout=2)
    try:
        conn.request("GET", "/v1/models")
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError("Local model inventory unavailable")
        return {row["id"] for row in json.loads(response.read())["data"]}
    except (KeyError, TypeError, ValueError, HTTPException) as exc:
        raise RuntimeError("Invalid local model inventory") from exc
    finally:
        conn.close()


def start_ollama():
    exe = shutil.which("ollama")
    if not exe:
        root = os.getenv("LOCALAPPDATA")
        path = Path(root or "") / "Programs/Ollama/ollama.exe"
        if not root or not path.is_file():
            raise RuntimeError("Ollama is not installed locally")
        exe = str(path)
    env = dict(os.environ, OLLAMA_HOST="127.0.0.1:11434", OLLAMA_KEEP_ALIVE="30s",
               OLLAMA_NO_CLOUD="1")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    return subprocess.Popen([exe, "serve"], env=env, creationflags=flags,
                            start_new_session=os.name != "nt", stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def llama_files():
    weights = Path(os.environ["DIETER_KIWI_GGUF"])
    exe = os.getenv("DIETER_KIWI_LLAMA_SERVER") or shutil.which("llama-server")
    for name, path in (("DIETER_KIWI_GGUF", weights), ("DIETER_KIWI_LLAMA_SERVER", exe)):
        if (not path or str(path).startswith(("//", "\\\\")) or not Path(path).is_absolute()
                or not Path(path).is_file()):
            raise ValueError(f"Check local file for {name}")
    if weights.suffix.lower() != ".gguf":
        raise ValueError("Expected GGUF weights")
    return str(exe), str(weights)


def reasoning_args(exe):
    """Older servers still get the per-request no-thinking settings."""
    try:
        help_text = subprocess.run(
            [exe, "--help"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return ["--reasoning-budget", "0"] if b"--reasoning-budget" in help_text.split() else []


def start_llama(opts):
    exe, weights = llama_files()
    budget = reasoning_args(exe)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    opts.a_url = f"http://127.0.0.1:{port}/v1"
    opts.a_model = "qwen3:8b"
    return subprocess.Popen(
        [exe, "-m", weights, "--host", "127.0.0.1", "--port", str(port),
         "--alias", opts.a_model, "-ngl", "99", "-c", "4096", "--parallel", "1", *budget],
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def unload(server):
    conn = HTTPConnection(server.host, server.port, timeout=3)
    try:
        conn.request("POST", "/api/generate", json.dumps(dict(model=server.model, keep_alive=0)),
                     {"Content-Type": "application/json"})
        conn.getresponse().read()
    finally:
        conn.close()


@contextmanager
def managed_servers(opts):
    """Prepare local endpoints, retaining the hybrid stage even without a specialist."""
    a = Local(opts.a_url, opts.a_model)
    b = Local(opts.b_url, opts.b_model) if "b" in opts.models else None
    proc = None
    used = []
    try:
        if os.getenv("DIETER_KIWI_GGUF"):
            proc = start_llama(opts)
            a = Local(opts.a_url, opts.a_model)
        else:
            try:
                available = inventory(a)
            except OSError:
                if (a.host, a.port) != ("127.0.0.1", 11434):
                    raise RuntimeError("Configured local model server is unavailable") from None
                proc = start_ollama()
        if proc is not None:
            deadline = time.monotonic() + 120
            while proc.poll() is None and time.monotonic() < deadline:
                time.sleep(.5)
                try:
                    available = inventory(a)
                    break
                except (OSError, RuntimeError):
                    continue
            else:
                raise RuntimeError("Local model server did not start")
        if a.model not in available:
            raise RuntimeError("Choice A model is missing locally")
        if "a" in opts.models:
            used.append(a)
        if b:
            try:
                inventory(b)
            except OSError:
                opts.b_url, opts.b_model = opts.a_url, opts.a_model
                b = a
            if b not in used:
                used.append(b)
        yield
    finally:
        for server in used:
            if server.port == 11434:
                with suppress(OSError, HTTPException):
                    unload(server)
        if proc is not None and proc.poll() is None:
            if os.getenv("DIETER_KIWI_GGUF"):
                proc.terminate()
            else:
                kill_tree(proc)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
