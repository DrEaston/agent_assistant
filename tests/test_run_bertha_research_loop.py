"""No model, GPU, device credentials or network required."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import run_bertha_research_loop as loop


class Campaign(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = self.root / "manifest.json"
        self.manifest.write_text(json.dumps(dict(waves=["hybrid", "calibrate"])))
        self.args = ["--state-dir", str(self.root), "--manifest", str(self.manifest)]
        self.enterContext(patch.object(loop, "LOCAL", self.root))
        self.enterContext(patch.dict(loop.os.environ, {"LOCALAPPDATA": tmp.name, "DIETER_DEVICE_TOKEN": ""}))
        for name in list(loop.os.environ):
            if name.startswith(("DIETER_KIWI_", "DIETER_CALCIUM_")):
                del loop.os.environ[name]

    def test_guards_fail_closed(self):
        for rows, ready in [(["82", "20480", ""], True), (["83"], False),
                            (["72", "20479"], False), (["45", "24000", "123"], False),
                            (["N/A"], False), (["63\n55"], False), ([OSError()], False)]:
            with patch.object(loop, "smi", side_effect=rows):
                self.assertEqual(loop.gpu_ready(), ready)

    def test_dry_run_validates_without_launching(self):
        with patch.object(loop, "execute") as execute, contextlib.redirect_stdout(io.StringIO()) as output:
            loop.main(["--dry-run"])
            self.assertEqual(len(json.loads(output.getvalue())), 22)
            self.assertFalse((self.root / "state.json").exists())
            self.manifest.write_text('{"waves":["arbitrary"]}')
            with self.assertRaises(ValueError):
                loop.main(self.args + ["--dry-run"])
            execute.assert_not_called()

    def test_real_offline_hybrid_and_restart(self):
        self.manifest.write_text('{"waves":["hybrid"]}')
        # Keep Python and the system library paths available on Windows.
        with patch.object(loop, "upload") as publish:
            loop.main(self.args + ["--no-upload"])
            with patch.object(loop, "execute") as execute:
                loop.main(self.args)
                execute.assert_not_called()
            publish.assert_not_called()
        state = json.loads((self.root / "state.json").read_text())
        self.assertEqual(state["completed"], ["0000-hybrid-1"])
        with self.assertRaises(ValueError):
            loop.main(self.args + ["--cycles", "2"])

    @staticmethod
    def finish(cmd, gpu, deadline):
        loop.write_json(Path(cmd[-1]) / "scorecard.json", {"blind": {"first": .5}})

    def test_interruption_then_resume_and_retry_note(self):
        with patch.object(loop, "execute", side_effect=self.finish) as execute, \
                patch.object(loop, "upload", side_effect=OSError):
            loop.os.environ["DIETER_DEVICE_TOKEN"] = "fixture"
            with self.assertRaises(OSError):
                loop.main(self.args)
            self.assertEqual(execute.call_count, 1)
        with patch.object(loop, "execute", side_effect=TimeoutError), patch.object(loop, "upload") as post:
            with self.assertRaises(TimeoutError):
                loop.main(self.args)
            self.assertEqual(post.call_args.args[0], "hybrid")
        with patch.object(loop, "execute", side_effect=self.finish) as execute, patch.object(loop, "upload"):
            loop.main(self.args)
            self.assertEqual(execute.call_count, 1)
            self.assertIn("scripts.calcium_bakeoff.calibrate_eval", execute.call_args.args[0])

    def test_busy_budget_and_cooldown(self):
        self.manifest.write_text('{"waves":["context_sweep"],"budget":1}')
        with patch.object(loop, "gpu_ready", return_value=False), patch.object(loop, "execute") as execute, \
                patch.object(loop.time, "monotonic", side_effect=[1, 2]):
            with self.assertRaises(TimeoutError):
                loop.main(self.args)
            execute.assert_not_called()
        with patch.object(loop, "gpu_ready", return_value=True), \
                patch.object(loop, "execute", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                loop.main(self.args)
        state = json.loads((self.root / "state.json").read_text())
        self.assertGreater(state["cool_until"], loop.time.time())
        self.assertEqual(state["completed"], [])

    def test_timeout_or_overheat_kills_only_child_and_strips_token(self):
        loop.os.environ["DIETER_DEVICE_TOKEN"] = "fixture"
        with patch.object(loop.subprocess, "Popen") as popen, patch.object(loop, "smi", return_value="86"):
            child = popen.return_value.__enter__.return_value
            child.wait.side_effect = subprocess.TimeoutExpired("fixture", 10)
            with self.assertRaises(RuntimeError):
                loop.execute(["fixture"], True, loop.time.monotonic() + 100)
            child.kill.assert_called_once()
            self.assertNotIn("DIETER_DEVICE_TOKEN", popen.call_args.kwargs["env"])

    def test_numeric_only_fixed_names_and_destination(self):
        card = {"secret": {"first": 123}, "blind": {"first": .9, "prompt": 1, "args": "private",
                                                    "p50_ms": float("inf"), "cases": True}}
        for recipe, project in [("qlora", 29), ("loss_sweep", 18)]:
            with patch.object(loop.http.client, "HTTPSConnection") as connection:
                client = connection.return_value
                client.getresponse.return_value.status = 200
                client.getresponse.return_value.read.return_value = '{"result":{"content":[]}}'
                loop.upload(recipe, card, "fixture", 10)
                body = json.loads(client.request.call_args.args[2])
                args = body["params"]["arguments"]
                self.assertEqual(args["project_id"], project)
                self.assertEqual(args["note"], recipe + ' {"blind":{"first":0.9}}')
