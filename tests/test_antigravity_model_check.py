"""Exercise the real hook command with synthetic CLI events. No sign-in or network."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from scripts import antigravity_build_worker as worker
from scripts import antigravity_model_check as check


class ModelCheckTests(unittest.TestCase):
    def test_no_implicit_turn_or_worker_start(self):
        result = subprocess.run([sys.executable, check.__file__], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"--one-turn", result.stderr)

    def test_blocked_preflight_never_starts_a_turn(self):
        for reason in ("sign-in-required", "quota-low", "usage-unavailable", "model-unavailable"):
            with mock.patch.object(worker, "preflight", return_value=(None, reason)):
                runner = mock.Mock()
                ok, message = check.check_model(worker, runner)
                self.assertFalse(ok)
                self.assertIn(reason, message)
                runner.assert_not_called()

    def test_real_hook_captures_only_model_and_id_and_rejects_tools(self):
        with tempfile.TemporaryDirectory(prefix="check with spaces ") as tmp:
            workspace = Path(tmp) / "scratch"
            workspace.mkdir()
            path = Path(tmp) / "invocations"
            check.install_scratch_hook(workspace, path)
            folder = workspace / ".agents"
            hooks = json.loads((folder / "hooks.json").read_text())["model-check"]

            def invoke(name, number=0, raw=None):
                event = {"hookEventName": name, "conversationId": "test-1", "modelName": "gemini-test",
                         "invocationNum": number, "lastUserInput": "private", "transcriptPath": "private"}
                handler = hooks[name][0]
                if name == "PreToolUse":
                    handler = handler["hooks"][0]
                out = subprocess.run(handler["command"], shell=True, cwd=folder, capture_output=True,
                                     input=raw or json.dumps(event).encode(), timeout=10, check=True)
                self.assertNotIn(b"private", out.stdout + out.stderr)
                return json.loads(out.stdout)

            self.assertEqual(invoke("PreToolUse", raw=b"bad input")["decision"], "deny")
            self.assertFalse(path.exists())
            for name in ("PreInvocation", "PostInvocation"):
                self.assertEqual(invoke(name), {})
            self.assertEqual([json.loads(line) for line in path.read_text().splitlines()],
                             [[name, "test-1", "gemini-test"] for name in ("PreInvocation", "PostInvocation")])
            self.assertEqual(invoke("PreInvocation")["terminationBehavior"], "terminate")
            self.assertEqual(path.read_text().splitlines()[-1], "null")
            self.assertEqual(invoke("PostInvocation", 1)["terminationBehavior"], "terminate")
            self.assertEqual(invoke("PreInvocation", raw=b"{")["terminationBehavior"], "terminate")

    def test_invalid_initial_call_cannot_start_the_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invocations"
            def event(number):
                return json.dumps({"hookEventName": "PreInvocation", "invocationNum": number,
                                   "conversationId": "test-1", "modelName": "gemini-test"})

            invalid = [event(number) for number in (1, -1, False, None, "0")]
            for field in ('"invocationNum":1', '"modelName":"claude-test"', '"conversationId":"other"'):
                invalid.append('{' + field + ',' + event(0)[1:])
            for raw in invalid:
                path.unlink(missing_ok=True)
                out = subprocess.run([sys.executable, "-I", check.__file__, "--record", str(path),
                                      "--event", "PreInvocation"], capture_output=True,
                                     input=raw.encode(), timeout=10, check=True)
                self.assertEqual(json.loads(out.stdout)["terminationBehavior"], "terminate")
                self.assertIsNone(json.loads(path.read_text()))

    def run_check(self, records, *, requested="gemini-test", code=0, **metadata):
        def simulate(cmd, cwd, env, **kwargs):
            self.assertEqual(list(cwd.iterdir()), [cwd / ".agents"])
            self.assertIn("--sandbox", cmd)
            self.assertIn("--disable-slash-commands", cmd)
            self.assertEqual(cmd[cmd.index("--model") + 1], requested)
            self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
            settings = json.loads(cmd[cmd.index("--settings") + 1])
            self.assertIs(settings["useG1Credits"], False)
            self.assertEqual(settings["toolPermission"], "strict")
            self.assertFalse({"DIETER_BUILD_TOKEN", "GEMINI_API_KEY", "GH_TOKEN"} & env.keys())
            if records:
                (cwd.parent / "invocations").write_text("\n".join(map(json.dumps, records)))
            result = {"conversation_id": "test-1", "status": "SUCCESS", "response": "private", **metadata}
            return subprocess.CompletedProcess(cmd, code, json.dumps(result), "private")

        runner = mock.Mock(side_effect=simulate)
        with mock.patch.object(worker, "preflight", return_value=(requested, "pool")), \
                mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "test", "GEMINI_API_KEY": "test",
                                             "GH_TOKEN": "test"}):
            ok, message = check.check_model(worker, runner)
        runner.assert_called_once()
        self.assertFalse(runner.call_args.args[1].exists())
        self.assertNotIn("private", message)
        return ok, message

    def test_verified_primary_and_fallback(self):
        for requested in ("gemini-test", "claude-test"):
            pair = [[kind, "test-1", requested] for kind in ("PreInvocation", "PostInvocation")]
            ok, message = self.run_check(pair, requested=requested)
            self.assertTrue(ok)
            self.assertIn(f"Observed {requested}", message)

    def test_one_pair_cannot_override_a_conflicting_cli_turn_count(self):
        pair = [[kind, "test-1", "gemini-test"] for kind in ("PreInvocation", "PostInvocation")]
        self.assertTrue(self.run_check(pair, num_turns=1)[0])
        for count in (0, 2, True, "1", None):
            self.assertFalse(self.run_check(pair, num_turns=count)[0])

    def test_unknown_mixed_failed_or_unrelated_evidence_blocks_verification(self):
        before = ["PreInvocation", "test-1", "gemini-test"]
        after = ["PostInvocation", "test-1", "gemini-test"]
        other = ["PostInvocation", "test-1", "claude-test"]
        for records in ([], [None], [before, None], [before, other], [before], [after], [after, after],
                        [after, before], [before, after, after], [before, after, None],
                        [before, ["PostInvocation", "other", "gemini-test"]],
                        [before, ["PostInvocation", "test-1", "private"]], [["PreInvocation", *other[1:]], other]):
            self.assertFalse(self.run_check(records)[0])
        for override in ({"model_id": "claude-test"}, {"code": 1}, {"status": "ERROR"}, {"error": "private"}):
            self.assertFalse(self.run_check([before, after], **override)[0])
        self.assertFalse(self.run_check([], model="gemini-test", response='{"model":"gemini-test"}')[0])
