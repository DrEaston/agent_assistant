"""Bounded, local-only Codex app-server transport for read-only conversations.

This is deliberately separate from the build worker. It has no Dieter token, repository,
workspace, shell, MCP, or API-key access. Real use is an explicit one-turn verification;
production remains unavailable until host eligibility and no-incremental-cost evidence exist.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass

MAX_INPUT_CHARS = 12_000
MAX_OUTPUT_CHARS = 12_000
DEFAULT_TIMEOUT = 60
class TransportError(RuntimeError):
    """A safe reason the local provider must remain unavailable."""


@dataclass(frozen=True)
class TurnResult:
    model: str
    text: str
    input_units: int | None
    output_units: int | None
    latency_ms: int
    allowance: dict | None = None
    first_delta_ms: int | None = None
    stage_ms: dict | None = None


def clean_environment(source=None):
    """Keep the official client's sign-in, but never permit metered API-key fallback."""
    env = dict(source or os.environ)
    for name in tuple(env):
        upper = name.upper()
        if upper.endswith("_API_KEY") or upper in {"DIETER_BUILD_TOKEN", "DIETER_DEVICE_TOKEN"}:
            env.pop(name, None)
    env["CODEX_SANDBOX"] = "read-only"
    return env


class JsonLinesProcess:
    def __init__(self, command, *, timeout=DEFAULT_TIMEOUT, popen=subprocess.Popen):
        self.timeout = timeout
        self._next_id = 0
        self._events = queue.Queue()
        self._responses = {}
        self._folder = tempfile.TemporaryDirectory(prefix="dieter-readonly-")
        try:
            self.process = popen(
                command, cwd=self._folder.name, env=clean_environment(), text=True, encoding="utf-8",
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                bufsize=1, creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
        except Exception:
            self._folder.cleanup()
            raise
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        try:
            for line in self.process.stdout:
                try:
                    value = json.loads(line)
                except (TypeError, ValueError):
                    self._events.put(TransportError("Codex returned malformed app-server output."))
                    continue
                if "id" in value and ("result" in value or "error" in value):
                    self._responses[value["id"]] = value
                else:
                    self._events.put(value)
        finally:
            self._events.put(TransportError("Codex app-server stopped before completing the turn."))

    def send(self, method, params):
        self._next_id += 1
        request_id = self._next_id
        self.process.stdin.write(json.dumps({"id": request_id, "method": method, "params": params}) + "\n")
        self.process.stdin.flush()
        return request_id

    def response(self, request_id, deadline):
        while time.monotonic() < deadline:
            if request_id in self._responses:
                value = self._responses.pop(request_id)
                if value.get("error"):
                    raise TransportError("Codex rejected the read-only request.")
                return value.get("result") or {}
            time.sleep(0.01)
        raise TransportError("Codex did not answer before the local timeout.")

    def event(self, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TransportError("Codex did not finish before the local timeout.")
        try:
            value = self._events.get(timeout=remaining)
        except queue.Empty as exc:
            raise TransportError("Codex did not finish before the local timeout.") from exc
        if isinstance(value, Exception):
            raise value
        return value

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        # On Windows an open pipe can keep the app-server's temporary cwd locked
        # even after the process has exited. Close both ends and let the reader
        # release stdout before removing the isolated workspace.
        for stream in (self.process.stdin, self.process.stdout):
            if stream:
                stream.close()
        self._reader.join(timeout=3)
        self._folder.cleanup()


def _model(value):
    if not isinstance(value, dict):
        return ""
    for holder in (value, value.get("thread"), value.get("turn")):
        if isinstance(holder, dict) and isinstance(holder.get("model"), str):
            return holder["model"].strip()
    return ""


class WarmCodex:
    """Reuse one signed-in transport while giving each turn its own ephemeral thread."""

    def __init__(self):
        self.client = None
        self.last_used = 0

    def expire(self):
        if self.client and time.monotonic() - self.last_used > 300:
            self.close()

    def close(self):
        if self.client:
            client, self.client = self.client, None
            client.close()


def discover_codex_executable():
    """Find the official Codex CLI on PATH or inside the current Windows Codex desktop package."""
    found = shutil.which("codex")
    if found:
        return found
    if sys.platform == "win32":
        try:
            folder = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-AppxPackage OpenAI.Codex | Sort-Object Version -Descending | Select-Object -First 1).InstallLocation"],
                capture_output=True, text=True, timeout=30,
            ).stdout.strip()
            exe = os.path.join(folder, "app", "resources", "codex.exe") if folder else ""
            if exe and os.path.exists(exe):
                return exe
        except Exception:
            pass
    return ""


def _resolve_command(command):
    """Use an explicit command when present, falling back to live discovery if an old WindowsApps path vanished."""
    if command:
        head = str(command[0] or "")
        if "windowsapps" in head.lower() and not os.path.exists(head):
            live = discover_codex_executable()
            if live:
                return [live, *command[1:]]
        return list(command)
    executable = discover_codex_executable()
    return [executable, "app-server"] if executable else None


def run_turn(messages, *, expected_model="", timeout=DEFAULT_TIMEOUT, command=None, client_factory=JsonLinesProcess,
             warm=None, on_delta=None):
    """Run one bounded turn with explicit history, no continuation id and no tools."""
    if not messages or sum(len(str(m.get("text", ""))) for m in messages) > MAX_INPUT_CHARS:
        raise TransportError("The bounded conversation input is invalid or too large.")
    command = _resolve_command(command)
    if not command:
        raise TransportError("The official Codex client is not installed on this PC.")
    started = time.monotonic()
    mark = started
    stage_ms = {}

    def stage(name):
        nonlocal mark
        now = time.monotonic()
        stage_ms[name] = round((now - mark) * 1000)
        mark = now
    deadline = started + timeout
    if warm:
        warm.expire()
    existing = warm.client if warm else None
    client = existing or client_factory(command, timeout=timeout)
    if warm:
        warm.client = client
    try:
        if not existing:
            init_id = client.send("initialize", {"clientInfo": {"name": "dieter-readonly", "version": "1"}})
            client.response(init_id, deadline)
            stage("process_init")
        else:
            stage("process_reuse")
        if warm:
            account = client.response(client.send("account/read", {"refreshToken": False}), deadline).get("account")
            if not account or account.get("type") != "chatgpt":
                raise TransportError("Codex is not signed in using a ChatGPT subscription.")
            stage("account_verify")
        thread_id = client.send("thread/start", {
            "cwd": client._folder.name, "approvalPolicy": "never", "sandbox": "read-only",
            "tools": [], "mcpServers": [], "store": False, "ephemeral": True,
            **({"model": expected_model, "modelProvider": "openai"} if warm else {}),
        })
        thread = client.response(thread_id, deadline)
        stage("thread_start")
        actual_model = _model(thread)
        identifier = (thread.get("thread") or {}).get("id") or thread.get("threadId")
        if not identifier:
            raise TransportError("Codex did not create an isolated local thread.")
        if warm and (not actual_model or actual_model != expected_model):
            raise TransportError("Codex did not verify the expected model for this turn.")
        prompt = "\n".join(f"{m.get('role', 'user')}: {m.get('text', '')}" for m in messages)
        turn_id = client.send("turn/start", {
            "threadId": identifier, "input": [{"type": "text", "text": prompt}],
            "tools": [], "store": False,
        })
        client.response(turn_id, deadline)
        stage("turn_start")
        text_parts, usage, allowance = [], {}, None
        streamed = 0
        first_delta_ms = None
        while True:
            event = client.event(deadline)
            method, params = event.get("method", ""), event.get("params") or {}
            if params.get("threadId") not in (None, identifier):
                continue
            actual_model = _model(params) or actual_model
            if on_delta and method == "item/agentMessage/delta" and actual_model == expected_model:
                delta = str(params.get("delta") or "")[:MAX_OUTPUT_CHARS - streamed]
                if delta:
                    if first_delta_ms is None:
                        first_delta_ms = round((time.monotonic() - started) * 1000)
                    on_delta(delta)
                    streamed += len(delta)
            if method in {"item/completed", "item/updated"}:
                item = params.get("item") or {}
                if item.get("type") in {"agentMessage", "message"}:
                    text = item.get("text") or item.get("content")
                    if isinstance(text, str) and (not text_parts or text_parts[-1] != text):
                        text_parts.append(text)
            if method in {"thread/tokenUsage/updated", "turn/usage"}:
                usage = params.get("tokenUsage") or params.get("usage") or params
                allowance = params.get("rateLimits") or params.get("allowance")
            if method == "turn/completed":
                turn = params.get("turn") or {}
                if turn.get("status") not in {None, "completed"}:
                    reason = str(turn.get("error") or turn.get("status") or "failed").lower()
                    if "limit" in reason or "quota" in reason:
                        raise TransportError("The ChatGPT plan allowance is unavailable or exhausted.")
                    raise TransportError("Codex did not complete the read-only turn.")
                break
        stage("model_completion")
        answer = "\n".join(text_parts).strip()
        if not answer or len(answer) > MAX_OUTPUT_CHARS:
            raise TransportError("Codex returned an empty or oversized response.")
        if not actual_model or (expected_model and actual_model != expected_model):
            raise TransportError("Codex did not verify the expected model for this turn.")
        result = TurnResult(actual_model, answer, usage.get("inputTokens"), usage.get("outputTokens"),
                            round((time.monotonic() - started) * 1000), allowance,
                            first_delta_ms, stage_ms)
        if warm:
            try:
                client.response(client.send("thread/unsubscribe", {"threadId": identifier}), deadline)
                warm.last_used = time.monotonic()
            except (TransportError, OSError):
                warm.close()
        return result
    except Exception:
        if warm:
            warm.close()
        raise
    finally:
        if not warm:
            client.close()


def verify(args):
    if not args.eligible_local_host:
        raise TransportError("Local-host eligibility has not been confirmed; no provider request was made.")
    if not args.billing_evidence:
        raise TransportError("No no-incremental-billing evidence was supplied; no provider request was made.")
    result = run_turn(
        [{"role": "user", "text": "Reply with exactly: read-only verification complete"}],
        expected_model=args.model, timeout=args.timeout,
        command=[args.codex_path, "app-server"] if args.codex_path else None,
    )
    if result.text.strip().lower() != "read-only verification complete":
        raise TransportError("The bounded verification response did not match the synthetic request.")
    # No prompt, credential, account detail, or billing-evidence text is printed.
    print(json.dumps({"status": "verified", "model": result.model, "latency_ms": result.latency_ms,
                      "input_units": result.input_units, "output_units": result.output_units,
                      "allowance_reported": result.allowance is not None}, sort_keys=True))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify one bounded local ChatGPT-plan conversation turn.")
    parser.add_argument("--verify", action="store_true", required=True)
    parser.add_argument("--eligible-local-host", action="store_true")
    parser.add_argument("--billing-evidence", default="")
    parser.add_argument("--model", default="", help="Expected model; omit to detect the signed-in client's model.")
    parser.add_argument("--codex-path", default="", help="Path to the official Codex executable.")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    args = parser.parse_args(argv)
    try:
        verify(args)
    except TransportError as exc:
        print(json.dumps({"status": "unavailable", "reason": str(exc)}, sort_keys=True))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
