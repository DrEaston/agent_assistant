import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


PATH = Path(__file__).parents[1] / "scripts" / "local_conversation_worker.py"
SPEC = importlib.util.spec_from_file_location("local_conversation_worker", PATH)
worker = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = worker
SPEC.loader.exec_module(worker)


class FakeClient:
    transcript = []
    closed = False

    def __init__(self, command, timeout=60):
        self.command = command
        self._folder = type("Folder", (), {"name": "empty-workspace"})()
        self.sent = []
        self.events = iter(self.transcript)
        FakeClient.closed = False

    def send(self, method, params):
        self.sent.append((method, params))
        return len(self.sent)

    def response(self, request_id, deadline):
        method = self.sent[request_id - 1][0]
        if method == "thread/start":
            return {"thread": {"id": "isolated", "model": "gpt-test"}}
        return {}

    def event(self, deadline):
        value = next(self.events)
        if isinstance(value, Exception):
            raise value
        return value

    def close(self):
        FakeClient.closed = True


def success_events(model="gpt-test"):
    return [
        {"method": "item/completed", "params": {"item": {"type": "agentMessage", "text": "read-only verification complete"}}},
        {"method": "thread/tokenUsage/updated", "params": {"tokenUsage": {"inputTokens": 7, "outputTokens": 4}, "allowance": {"remaining": 1}}},
        {"method": "turn/completed", "params": {"turn": {"status": "completed", "model": model}}},
    ]


class LocalConversationWorkerTests(unittest.TestCase):
    def setUp(self):
        FakeClient.transcript = success_events()

    def run_turn(self, **changes):
        values = {"messages": [{"role": "user", "text": "synthetic"}], "expected_model": "gpt-test",
                  "command": ["codex", "app-server"], "client_factory": FakeClient}
        values.update(changes)
        return worker.run_turn(**values)

    def test_success_is_bounded_and_reports_model_usage_and_allowance(self):
        result = self.run_turn()
        self.assertEqual(("gpt-test", 7, 4), (result.model, result.input_units, result.output_units))
        self.assertIsNotNone(result.allowance)
        self.assertIn("model_completion", result.stage_ms)
        self.assertTrue(FakeClient.closed)

    def test_warm_client_reuses_process_and_streams_from_fresh_threads(self):
        clients = []

        class SubscribedClient(FakeClient):
            transcript = ([{"method": "item/agentMessage/delta", "params": {"delta": "read-only"}}]
                          + success_events()) * 2

            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                clients.append(self)

            def response(self, request_id, deadline):
                if self.sent[request_id - 1][0] == "account/read":
                    return {"account": {"type": "chatgpt"}}
                return super().response(request_id, deadline)

        warm, deltas = worker.WarmCodex(), []
        try:
            for page in ("Kitchen context", "Studio context"):
                result = self.run_turn(warm=warm, client_factory=SubscribedClient, on_delta=deltas.append,
                                       messages=[{"role": "system", "text": page},
                                                 {"role": "user", "text": "What about this?"}])
            self.assertEqual(len(clients), 1)
            methods = [method for method, _ in clients[0].sent]
            self.assertEqual(methods, ["initialize"] + ["account/read", "thread/start", "turn/start", "thread/unsubscribe"] * 2)
            self.assertEqual(deltas, ["read-only", "read-only"])
            self.assertIsNotNone(result.first_delta_ms)
            turns = [params for method, params in clients[0].sent if method == "turn/start"]
            self.assertTrue(all("effort" not in t for t in turns))
            self.assertFalse(FakeClient.closed)
        finally:
            warm.close()

    def test_warm_client_rejects_a_non_subscription_account_before_starting_a_turn(self):
        warm = worker.WarmCodex()
        with self.assertRaisesRegex(worker.TransportError, "ChatGPT subscription"):
            self.run_turn(warm=warm)
        self.assertIsNone(warm.client)

    def test_request_exposes_no_tools_workspace_or_continuation(self):
        clients = []
        class InspectClient(FakeClient):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                clients.append(self)
        self.run_turn(client_factory=InspectClient)
        sent = json.dumps(clients[0].sent)
        self.assertIn('"tools": []', sent)
        self.assertIn('"mcpServers": []', sent)
        self.assertIn('"store": false', sent)
        self.assertNotIn("continuation", sent.lower())
        self.assertNotIn(str(Path.cwd()), sent)

    def test_api_keys_and_dieter_credentials_are_removed(self):
        env = worker.clean_environment({"PATH": "ok", "OPENAI_API_KEY": "paid", "OTHER_API_KEY": "x",
                                        "DIETER_BUILD_TOKEN": "secret", "CODEX_HOME": "official-auth"})
        self.assertEqual("ok", env["PATH"])
        self.assertEqual("official-auth", env["CODEX_HOME"])
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("DIETER_BUILD_TOKEN", env)
        self.assertFalse(any(name.upper().endswith("_API_KEY") for name in env))

    def test_close_releases_windows_pipes_before_workspace_cleanup(self):
        calls = []
        class Stream:
            def close(self):
                calls.append("pipe")
        class Process:
            stdin = Stream()
            stdout = Stream()
            def poll(self):
                return 0
        class Reader:
            def join(self, timeout):
                calls.append("reader")
        class Folder:
            def cleanup(self):
                calls.append("folder")
        client = object.__new__(worker.JsonLinesProcess)
        client.process, client._reader, client._folder = Process(), Reader(), Folder()
        client.close()
        self.assertEqual(["pipe", "pipe", "reader", "folder"], calls)

    def test_timeout_malformed_interruption_quota_and_cleanup_fail_closed(self):
        cases = [
            worker.TransportError("timeout"),
            worker.TransportError("malformed"),
            worker.TransportError("interrupted"),
            {"method": "turn/completed", "params": {"turn": {"status": "failed", "error": "quota limit"}}},
        ]
        for event in cases:
            with self.subTest(event=event):
                FakeClient.transcript = [event]
                with self.assertRaises(worker.TransportError):
                    self.run_turn()
                self.assertTrue(FakeClient.closed)

    def test_model_mismatch_fails_closed(self):
        FakeClient.transcript = success_events("different-model")
        with self.assertRaisesRegex(worker.TransportError, "expected model"):
            self.run_turn()

    def test_oversized_input_never_starts_process(self):
        with self.assertRaisesRegex(worker.TransportError, "too large"):
            self.run_turn(messages=[{"role": "user", "text": "x" * 12001}])

    def test_verification_requires_eligibility_and_billing_evidence_before_invocation(self):
        with patch.object(worker, "run_turn") as run:
            code = worker.main(["--verify", "--model", "gpt-test"])
            self.assertEqual(2, code)
            run.assert_not_called()

    def test_verification_can_detect_model_and_use_explicit_codex_path(self):
        result = worker.TurnResult("gpt-detected", "read-only verification complete", 1, 1, 3, None)
        with patch.object(worker, "run_turn", return_value=result) as run, patch("builtins.print"):
            code = worker.main(["--verify", "--eligible-local-host", "--billing-evidence", "subscription",
                                "--codex-path", "C:/Codex/codex.exe"])
        self.assertEqual(0, code)
        self.assertEqual("", run.call_args.kwargs["expected_model"])
        self.assertEqual(["C:/Codex/codex.exe", "app-server"], run.call_args.kwargs["command"])

    def test_stale_windowsapps_codex_path_falls_back_to_live_discovery(self):
        stale = r"C:\Program Files\WindowsApps\OpenAI.Codex_old\app\resources\codex.exe"
        fresh = r"C:\Program Files\WindowsApps\OpenAI.Codex_new\app\resources\codex.exe"
        with patch.object(worker.os.path, "exists", return_value=False), \
                patch.object(worker, "discover_codex_executable", return_value=fresh):
            resolved = worker._resolve_command([stale, "app-server"])
        self.assertEqual([fresh, "app-server"], resolved)


if __name__ == "__main__":
    unittest.main()
