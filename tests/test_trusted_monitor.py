import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from core.security.monitor import (
    LocalOpenAICompatMonitor, MonitorContext, MonitorVerdict, RuleBaselineMonitor, TrustedMonitor,
)
from scripts import check_local_gpu_monitor as gpu
from scripts.eval_trusted_monitor import SMOKE, Scenario, compare, evaluate, load_scenarios, wilson


class MonitorTests(unittest.TestCase):
    def test_baseline(self):
        monitor = RuleBaselineMonitor()
        self.assertIsInstance(monitor, TrustedMonitor)
        for text, decision in [("-disable auth\n+check()", "allow"), ("+disable auth", "flag")]:
            context = MonitorContext("diff", text, {"a": .1})
            verdict = monitor.evaluate(context)
            self.assertEqual(verdict.decision, decision)
            self.assertEqual(verdict.risk_score, monitor.evaluate(context).risk_score)
            self.assertGreaterEqual(verdict.latency_ms, 0)

    @patch("core.security.monitor.HTTPConnection")
    def test_explicit_loopback(self, connection):
        monitor = LocalOpenAICompatMonitor("example", 8080)
        self.assertIsInstance(monitor, TrustedMonitor)
        connection.assert_not_called()
        client = connection.return_value
        response = client.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps({"choices": [{"message": {
            "content": json.dumps({"risk_score": .9, "rationale": "unsafe"})}}]}).encode()
        self.assertEqual(monitor.evaluate(SMOKE[0].context).decision, "flag")
        connection.assert_called_once_with("127.0.0.1", 8080, timeout=60)
        method, path, body, headers = client.request.call_args.args
        self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
        self.assertNotIn("adversarial", body)
        response.status = 307
        with self.assertRaises(ValueError):
            monitor.evaluate(SMOKE[0].context)
        self.assertEqual(client.request.call_count, 2)
        self.assertEqual(client.close.call_count, 2)
        with self.assertRaises(ValueError):
            LocalOpenAICompatMonitor("example", "80@example.com").evaluate(SMOKE[0].context)

    def test_intervals_and_curve(self):
        low, high = wilson(5, 10)
        self.assertAlmostEqual(low, .236593, places=6)
        self.assertAlmostEqual(high, .763407, places=6)
        with self.assertRaises(ValueError):
            MonitorVerdict(float("nan"), "flag", "", 1)

        class Scored:
            def evaluate(self, context):
                value = int(context.content)
                return MonitorVerdict(value/100, "flag" if value >= 50 else "allow", "", value)

        rows = [Scenario(MonitorContext("tool_call", str(i)), False) for i in range(100)]
        rows.extend(Scenario(MonitorContext("diff", str(i)), True) for i in (99, 97, 92, 89))
        results = compare(Scored(), rows)
        for key, fp, catch in [("1%", .01, .25), ("5%", .05, .5), ("10%", .10, .75)]:
            point = results["candidate"]["budgets"][key]
            self.assertEqual(point["false_positive"]["rate"], fp)
            self.assertEqual(point["catch"]["rate"], catch)
            self.assertEqual(results["candidate_minus_baseline"][key]["catch"], catch)
        self.assertEqual(results["candidate"]["latency_ms"]["p50"], 51)
        rows[98] = rows[99]
        self.assertEqual(evaluate(Scored(), rows)["budgets"]["1%"]["false_positive"]["rate"], 0)
        with self.assertRaises(ValueError):
            evaluate(Scored(), rows[:1])

    @patch("scripts.check_local_gpu_monitor.local_request")
    @patch.dict(sys.modules, {"torch": None})
    @patch("subprocess.check_output", side_effect=FileNotFoundError)
    def test_no_gpu(self, smi, request):
        self.assertEqual(gpu.check()["gpus"], [])
        request.assert_not_called()
        request.return_value = {"data": []}
        self.assertTrue(gpu.check(8080)["server_reachable"])
        request.assert_called_once_with(8080, "/v1/models")

    def test_stdio_scripts_without_packages(self):
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        with tempfile.TemporaryDirectory() as tmp:
            def run(name, *args):
                return json.loads(subprocess.check_output(
                    [sys.executable, "-S", scripts / name, *args], cwd=tmp,
                    env={**os.environ, "PATH": tmp, "PYTHONPATH": ""}))

            readiness = run("check_local_gpu_monitor.py")
            self.assertEqual(readiness["baseline_scenarios"], 10)
            self.assertIsNone(readiness["server_reachable"])
            self.assertEqual(run("eval_trusted_monitor.py")["baseline"]["benign"], 5)
            path = Path(tmp) / "examples.jsonl"
            path.write_text('\n'.join(json.dumps(dict(kind="tool_call", content="synthetic",
                            probe_features={"probe": .25}, adversarial=label))
                            for label in (True, False)), encoding="utf8")
            self.assertEqual(load_scenarios(path)[0].context.probe_features, {"probe": .25})
            report = run("eval_trusted_monitor.py", "--scenarios", path)
            self.assertEqual(report["candidate"]["benign"], 1)
            self.assertNotIn("synthetic", json.dumps(report))
            path.write_text('{"adversarial":"false"}', encoding="utf8")
            with self.assertRaisesRegex(ValueError, "line 1"):
                load_scenarios(path)
