"""Offline server lifecycle shared by local routing experiments."""
from contextlib import contextmanager, suppress
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import shutil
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
        try:
            available = inventory(a)
        except OSError:
            if (a.host, a.port) != ("127.0.0.1", 11434):
                raise RuntimeError("Configured local model server is unavailable") from None
            proc = start_ollama()
            deadline = time.monotonic() + 30
            while proc.poll() is None and time.monotonic() < deadline:
                time.sleep(.5)
                try:
                    available = inventory(a)
                    break
                except OSError:
                    continue
            else:
                raise RuntimeError("Local Ollama did not start")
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
            kill_tree(proc)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
