"""Local-only Kiwi campaign integration checks."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from core.chat.lab_recipes import build_argv
from scripts import lab_runner
from scripts.ask_deeter_bakeoff import local_server, models, preflight, run_bakeoff, train_qlora_router


class KiwiLabTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "out"
        self.args = build_argv("ask_gpu_bakeoff", python=sys.executable, out=str(self.out))[3:]
        env = patch.dict(os.environ, {k: "" for k in os.environ if k.startswith("DIETER_")})
        env.start()
        self.addCleanup(env.stop)

    def test_gguf_lifecycle(self):
        weights = self.out.with_suffix(".gguf")
        weights.touch()
        os.environ.update(DIETER_KIWI_GGUF=str(weights), DIETER_KIWI_LLAMA_SERVER=sys.executable)
        with patch.object(subprocess, "run") as probe, patch.object(
                local_server, "inventory") as inventory, patch.object(
                subprocess, "Popen") as spawn, patch.object(local_server.time, "sleep"), patch.object(
                run_bakeoff, "run") as run, contextlib.redirect_stderr(io.StringIO()):
            probe.return_value.stdout = b"--reasoning-budget N  token budget"
            proc = spawn.return_value
            proc.poll.return_value = None
            inventory.side_effect = [RuntimeError("loading"), {"qwen3:8b"}, ConnectionRefusedError()]
            run_bakeoff.main(self.args)
            cmd = spawn.call_args.args[0]
            self.assertEqual(cmd[:5], [sys.executable, "-m", str(weights), "--host", "127.0.0.1"])
            self.assertEqual(probe.call_args.args[0], [sys.executable, "--help"])
            self.assertEqual(cmd[cmd.index("--reasoning-budget") + 1], "0")
            opts = run.call_args.args[0]
            self.assertEqual(opts.a_url, "http://127.0.0.1:" + cmd[cmd.index("--port")+1] + "/v1")
            self.assertEqual(opts.b_url, opts.a_url)
            self.assertEqual(opts.b_model, opts.a_model)
            proc.terminate.assert_called_once()
            proc.wait.assert_called_once()
            inventory.side_effect = [{"other"}, {"qwen3:8b"}, ConnectionRefusedError()]
            probe.return_value.stdout = b"--reasoning-budget-message MESSAGE"
            run.side_effect = RuntimeError("scoring failed")
            for _ in range(2):
                with self.assertRaises(SystemExit):
                    run_bakeoff.main(self.args)
                self.assertNotIn("--reasoning-budget", spawn.call_args.args[0])
            self.assertEqual(proc.terminate.call_count, 3)
            self.assertEqual(proc.wait.call_count, 3)

    def test_local_preflight(self):
        root = self.out.parent
        os.environ.update(DIETER_LAB_PYTHON=str(self.out), DIETER_KIWI_CASES=str(self.out))
        issues = " ".join(preflight.problems())
        for key in ("DIETER_LAB_PYTHON", "DIETER_KIWI_CASES", "DIETER_KIWI_BASE"):
            self.assertIn(key, issues)
        for name in ("model.gguf", "tokenizer.json", "config.json"):
            (root / name).touch()
        (root / "model.safetensors.index.json").write_text(json.dumps({"weight_map": {"a": "one.safetensors"}}))
        self.assertFalse(preflight.check_base(root))
        (root / "one.safetensors").write_bytes(b"fixture")
        os.environ.update(DIETER_KIWI_BASE=str(root), DIETER_KIWI_GGUF=str(root / "model.gguf"),
                          DIETER_KIWI_LLAMA_SERVER=sys.executable, DIETER_KIWI_CASES="",
                          DIETER_LAB_PYTHON=sys.executable)
        with patch.object(subprocess, "run") as check:
            check.return_value.returncode = 0
            self.assertEqual(list(preflight.problems()), [])
            self.assertEqual(check.call_args.args[0][-2:], ["--sweep", "--dry-run"])
            self.assertEqual(check.call_args.kwargs["env"]["HF_HUB_OFFLINE"], "1")

    def test_managed_fallback_scores_and_releases(self):
        os.environ["DIETER_KIWI_A_MODEL"] = "fixture"
        with patch.object(local_server, "HTTPConnection") as connection, patch.object(
                models, "HTTPConnection") as chat, contextlib.redirect_stdout(io.StringIO()) as stdout:
            conn = connection.return_value
            conn.request.side_effect = [None, ConnectionRefusedError(), None]
            conn.getresponse.return_value.status = 200
            conn.getresponse.return_value.read.return_value = '{"data":[{"id":"fixture"}]}'
            response = chat.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = '{"choices":[{"message":{"content":"{}"}}]}'
            run_bakeoff.main(self.args)
            self.assertEqual([c.args[1] for c in connection.call_args_list], [11434, 8080, 11434])
            self.assertEqual(conn.request.call_args.args[:2], ("POST", "/api/generate"))
            self.assertEqual(json.loads(conn.request.call_args.args[2]), dict(model="fixture", keep_alive=0))
            self.assertEqual(json.loads((self.out / "b.json").read_text())["model"], "b / fixture")
            self.assertEqual(set(lab_runner.read_scorecard(self.out, stdout.getvalue())), {"baseline", "a", "b"})

    def test_managed_qwen_keeps_strict_schema(self):
        with patch.object(local_server, "inventory", return_value={"qwen3:8b"}), patch.object(
                local_server, "unload"), patch.object(models, "HTTPConnection") as chat:
            chat.return_value.getresponse.return_value.status = 500
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                run_bakeoff.main(self.args + ["--models", "a"])
            body = json.loads(chat.return_value.request.call_args.args[2])
            self.assertTrue(body["messages"][0]["content"].endswith("/no_think"))
            self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
            self.assertTrue(body["response_format"]["json_schema"]["strict"])

    def test_local_only_and_missing_model_cleanup(self):
        with patch.object(local_server, "inventory") as probe, patch.object(
                local_server.shutil, "which", return_value="ollama"), patch.object(
                subprocess, "Popen") as spawn, patch.object(local_server, "kill_tree") as kill, patch.object(
                local_server.time, "sleep"), contextlib.redirect_stderr(io.StringIO()):
            for args in (["--b-url", "http://example.org/v1"], ["--a-model", "example:cloud"]):
                with self.assertRaises(SystemExit):
                    run_bakeoff.main(self.args + args)
            probe.assert_not_called()
            spawn.return_value.poll.return_value = None
            probe.side_effect = [ConnectionRefusedError(), {"other"}]
            with self.assertRaises(SystemExit):
                run_bakeoff.main(self.args)
            self.assertEqual(spawn.call_args.args[0], ["ollama", "serve"])
            self.assertEqual(spawn.call_args.kwargs["env"]["OLLAMA_HOST"], "127.0.0.1:11434")
            kill.assert_called_once_with(spawn.return_value)

    def test_specialist_and_manual_mode(self):
        os.environ.update(DIETER_KIWI_B_URL="http://localhost:9000/v1", DIETER_KIWI_B_MODEL="custom")
        with patch.object(local_server, "inventory", return_value={"qwen3:8b"}) as probe, patch.object(
                run_bakeoff, "run") as run, patch.object(local_server, "unload") as unload:
            run_bakeoff.main(["--out", str(self.out)])
            probe.assert_not_called()
            self.assertEqual(run.call_args.args[0].b_model, "specialist")
            run.side_effect = RuntimeError("failed")
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                run_bakeoff.main(self.args)
            self.assertEqual(probe.call_args.args[0].port, 9000)
            self.assertEqual(run.call_args.args[0].b_model, "custom")
            unload.assert_called_once()

    def test_qlora_disables_hub_kernels_before_training_imports(self):
        # PEFT can import Transformers itself. Check the environment at the
        # first ML import, even if the parent process enabled Hub kernels.
        original_import = __import__

        def check_import(name, *args, **kwargs):
            if name in ("torch", "peft", "transformers", "bitsandbytes"):
                self.assertEqual(os.environ["USE_HUB_KERNELS"], "0")
                self.assertEqual(os.environ["HF_HUB_OFFLINE"], "1")
                self.assertEqual(os.environ["TRANSFORMERS_OFFLINE"], "1")
                raise ImportError("fixture has no GPU dependencies")
            return original_import(name, *args, **kwargs)

        with patch.dict(os.environ, USE_HUB_KERNELS="1", HF_HUB_OFFLINE="0", TRANSFORMERS_OFFLINE="0"), patch(
                "builtins.__import__", check_import):
            with self.assertRaisesRegex(SystemExit, "optional GPU dependencies"):
                train_qlora_router.train(None, [])

    def test_qlora_sweep_ignores_imaging_pythonpath(self):
        # The companion injects imaging packages into every Lab child. A
        # conflicting import must not reach the training interpreter.
        imaging = self.out.parent / "imaging"
        imaging.mkdir()
        (imaging / "argparse.py").write_text("raise RuntimeError('imaging package loaded')\n")
        argv = build_argv("ask_qlora_sweep", python=sys.executable, out=str(self.out),
                          base=str(self.out.parent))
        result = subprocess.run([*argv, "--dry-run"], cwd=lab_runner.ROOT,
                                env=dict(os.environ, PYTHONPATH=str(imaging)),
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        configs = json.loads(result.stdout)
        self.assertEqual(len(configs), 12)
        self.assertTrue(all(c["examples"] > 0 for c in configs))
        self.assertFalse(self.out.exists())

    def test_sweep_settings(self):
        root = str(self.out.parent)
        hybrid, qlora = "ask_hybrid_sweep", "ask_qlora_sweep"
        kwargs = dict(python=sys.executable, out=str(self.out))
        for rid in (hybrid, qlora):
            self.assertNotIn("--cases", build_argv(rid, base=root, **kwargs))
            args = build_argv(rid, base=root, cases=__file__, **kwargs)
            self.assertEqual(args[args.index("--cases") + 1], __file__)
        for rid in (qlora, "calcium_p4_cuda"):
            with self.assertRaises(ValueError):
                build_argv(rid, **kwargs)
        runner = lab_runner.LabRunner(state_dir=root)
        job = {"campaign": "fixture"}
        runner._settings(hybrid, job)
        runner.base = root
        runner._settings(qlora, job)
        runner.cases = __file__
        with self.assertRaises(RuntimeError):
            runner._settings(qlora, job)
        with patch.object(train_qlora_router, "sweep") as sweep:
            args = ["--base", root, "--out", str(self.out)]
            train_qlora_router.main(["--sweep", *args])
            self.assertIsNone(sweep.call_args.args[0].cases)
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                train_qlora_router.main(args)

    def test_local_python_and_missing_overrides(self):
        os.environ["DIETER_LAB_PYTHON"] = sys.executable
        self.assertEqual(lab_runner.LabRunner().python, sys.executable)
        for key in ("DIETER_LAB_PYTHON", "DIETER_KIWI_CASES"):
            with patch.dict(os.environ, {key: str(self.out)}):
                runner = lab_runner.LabRunner()
                runner.step({"start": {"recipe": "ask_hybrid_sweep", "run": "test"}})
                event = runner.take()[0]
                self.assertEqual(event["note"], "missing")
                self.assertNotIn(str(self.out), str(event))

    @unittest.skipUnless(shutil.which("pwsh") or shutil.which("powershell"), "PowerShell required")
    def test_reinstall_preserves_quoted_literals(self):
        script = Path("scripts/install_ask_deeter_companion.ps1").read_text(encoding="utf8")
        function = script[script.index("function Get-LabAssignments"):script.index("$launcher = Join-Path")]
        # Isolate this fixture from any actual per-user settings.
        function = function.replace("[Environment]::GetEnvironmentVariable($key, 'User')", "$null")
        self.out.write_text("""$env:DIETER_KIWI_BASE = 'old'
$env:DIETER_KIWI_B_MODEL = 'it''s local'
$env:DIETER_KIWI_A_MODEL = "fixture"
$env:OTHER = 'skip'
throw 'never execute me'
""")
        env = dict(os.environ, DIETER_KIWI_BASE="new's", DIETER_KIWI_GGUF="local.gguf", LAUNCHER_TEST=str(self.out))
        result = subprocess.check_output([shutil.which("pwsh") or "powershell", "-NoProfile", "-Command",
                                          function + "Get-LabAssignments $env:LAUNCHER_TEST"], env=env, text=True)
        self.assertIn("DIETER_KIWI_BASE = 'new''s'", result)
        self.assertIn("DIETER_KIWI_GGUF = 'local.gguf'", result)
        self.assertIn("DIETER_KIWI_B_MODEL = 'it''s local'", result)
        self.assertIn("DIETER_KIWI_A_MODEL = 'fixture'", result)
        self.assertNotIn("OTHER", result)
