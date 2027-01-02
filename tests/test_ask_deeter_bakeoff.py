import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.ask_deeter_bakeoff import cases, models, run_bakeoff, sweep_hybrid, train_qlora_router


def answer(tool="workout_history", args=None, confidence=.99):
    return dict(choice=dict(tool=tool, args=args or {}), confidence=confidence, alternatives=[])


class BakeoffTests(unittest.TestCase):
    def setUp(self):
        client = patch.object(models, "HTTPConnection")
        self.conn = client.start().return_value
        self.addCleanup(client.stop)
        self.local = models.Local("http://localhost:8080/v1", "local")
        self.respond(answer())

    def respond(self, data):
        self.respond_content(json.dumps(data))

    def respond_content(self, content):
        response = self.conn.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps({"choices": [{"message": {"content": content}}]})

    def test_qwen_thinking_default_and_overrides(self):
        for model, kwargs, disabled in [
            ("qwen3:8b", {}, True), ("Qwen/Qwen3-8B", {}, True),
            ("qwen3:8b", {"no_think": False}, False),
            ("specialist", {}, False), ("specialist", {"no_think": True}, True),
        ]:
            with self.subTest(model=model, kwargs=kwargs):
                models.Local("http://localhost:8080/v1", model, **kwargs).route("List runs")
                body = json.loads(self.conn.request.call_args.args[2])
                self.assertEqual(body["messages"][0]["content"].endswith("/no_think"), disabled)
                if disabled:
                    self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
                else:
                    self.assertNotIn("chat_template_kwargs", body)

    def test_only_remove_a_complete_leading_think_block(self):
        topic = "keep <think>this</think>"
        reply = json.dumps(answer("note_search", {"topic": topic}))
        for prefix in ("", " \n<think>\nplan\nmore\n</think>\n", "<think></think>"):
            self.respond_content(prefix + reply)
            self.assertEqual(self.local.route("Find notes").args, {"topic": topic})
        for bad in ("<think>unfinished" + json.dumps(answer()), "intro <think></think>" + reply,
                    "<think></think>" + reply + " trailing", "<think></think>{}", None):
            self.respond_content(bad)
            self.assertTrue(self.local.route("Find notes").invalid)

    def test_wire_and_validation(self):
        self.assertEqual(self.local.route("List runs").ranked, ["workout_history"])
        method, path, body, _ = self.conn.request.call_args.args
        self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
        schema = json.loads(body)["response_format"]["json_schema"]
        self.assertTrue(schema["strict"])
        self.assertFalse(schema["schema"]["additionalProperties"])
        for bad in [answer("delete"), answer("recipe_search"), answer("note_search", {"topic": 1}),
                    answer(args={"bad": 1}), answer(confidence=True), answer(confidence=2),
                    dict(answer(), extra=True), dict(answer(), alternatives=["workout_history"]),
                    dict(answer(), alternatives=["unknown"])]:
            self.respond(bad)
            self.assertTrue(self.local.route("list").invalid)
        self.respond(answer("note_search", {"topic": "stars"}))
        self.assertEqual(self.local.route("Find notes about stars").args, {"topic": "stars"})

    def test_loopback_only_no_redirects(self):
        for url in ["https://example.org/v1", "http://localhost@example.org/v1", "http://127.0.0.1/foo"]:
            with self.assertRaises(ValueError):
                models.Local(url, "model")
        self.conn.getresponse.return_value.status = 307
        with self.assertRaises(RuntimeError):
            self.local.route("list")
        self.conn.request.assert_called_once()

    def test_hybrid(self):
        router = models.Hybrid(self.local)
        quick = router.route("show recent workouts")
        self.assertFalse(quick.escalated)
        self.assertEqual(quick.ranked[0], "workout_history")
        self.conn.request.assert_not_called()
        for p in ["that one", "Search notes or projects for tea", "Delete recent workouts"]:
            self.assertTrue(router.route(p).escalated)
        self.assertEqual(router.route("Delete recent workouts").ranked, ["clarify"])
        router.entropy = 0
        self.assertTrue(router.route("show recent workouts notes").escalated)
        self.respond(answer(confidence=.3))
        self.assertEqual(self.local.route("uncertain").ranked, ["clarify"])

    def test_calibration(self):
        self.respond(answer(confidence=.85))
        models.calibrate(self.local, [{"prompt": "unclear", "expected": "clarify"}])
        self.assertGreater(self.local.threshold, .85)

    def test_metrics(self):
        router = Mock()
        router.route.side_effect = [models.Result(["note_search", "recipe_search"], {"topic": "a"}),
                                    models.ask(), models.ask(True)]
        data = list(cases.examples([cases.TEST[0], cases.TEST[8], cases.TEST[9]]))
        rows, metrics = run_bakeoff.evaluate(router, data)
        self.assertEqual(rows[-1]["ranked"], ["invalid"])
        self.assertEqual(metrics["first"], 1/3)
        self.assertEqual(metrics["top3"], 2/3)
        self.assertEqual(metrics["ask-P"], 1)
        self.assertEqual(metrics["ask-R"], .5)
        self.assertEqual(metrics["args"], 1/3)

    def test_kiwi_pair_and_private_replay(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            out = Path(tmp) / "pair"
            run_bakeoff.main(["--out", str(out)])
            first = json.loads(self.conn.request.call_args_list[0].args[2])
            self.assertEqual(first["chat_template_kwargs"], {"enable_thinking": False})
            files = [json.loads((out / f"{n}.json").read_text()) for n in ("baseline", "a", "b")]
            self.assertEqual(len({f["eval_id"] for f in files}), 1)
            self.assertEqual(len({f["model"] for f in files}), 3)
            for f in files:
                self.assertEqual(set(f), {"eval_id", "model", "rows"})
                self.assertEqual(len(f["rows"]), len(cases.TEST))
                for row, case in zip(f["rows"], cases.load()):
                    self.assertEqual(set(row), {"id", "app", "prompt", "expected", "ranked", "optional_args_ok"})
                    for key in ("id", "app", "prompt", "expected"):
                        self.assertEqual(row[key], case[key])
                    self.assertIsInstance(row["optional_args_ok"], bool)
                    self.assertTrue(row["ranked"] and all(isinstance(t, str) and t for t in row["ranked"]))
            path = out / "synthetic_cases.jsonl"
            self.assertEqual(cases.load(path), cases.load())
            run_bakeoff.main(["--cases", str(path), "--models", "baseline", "--out", str(out / "again")])
            with self.assertRaises(ValueError):
                cases.load(out / "a.json")

    def test_cpu_only_training(self):
        stream = io.StringIO()
        with patch.object(train_qlora_router, "train") as train, contextlib.redirect_stdout(stream):
            train_qlora_router.main(["--dry-run", "--clarify-weight", "4"])
            train.assert_not_called()
        config = json.loads(stream.getvalue())
        self.assertEqual(config["bits"], 4)
        self.assertEqual(config["examples"], sum(4 if name == "clarify" else 1 for name, _, _ in cases.TRAIN))
        for _, target in train_qlora_router.samples(cases.load(training=True), 2):
            models.decode(json.loads(target))


    def test_frozen_splits_and_normalization(self):
        splits = cases.frozen_splits()
        cases.assert_disjoint_splits(**splits)
        for name, rows in splits.items():
            self.assertEqual(any(row["app"] == "library" for row in rows), name == "unseen")
        for left in splits:
            for right in splits:
                if left != right:
                    with self.assertRaises(ValueError):
                        cases.assert_disjoint_splits(**{left: ["One TWO"], right: [" one  two "]})

    def test_hybrid_grid_and_server_latency(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            args = ["--out", tmp, "--a-url", "http://localhost:8080/v1"]
            sweep_hybrid.main(args + ["--dry-run"])
            self.conn.request.assert_not_called()
            self.assertEqual(len(json.loads((out / "trials.json").read_text())), 60)
            self.respond(answer("delete_note"))
            card = sweep_hybrid.main(args)
            self.assertTrue((out / "champion.json").exists())
            for name in ("blind", "unseen"):
                row = card[name]
                self.assertGreater(row["server_calls"], 0)
                self.assertGreater(row["unwanted_write_rate"], 0)
                self.assertGreaterEqual(row["server_p95_ms"], row["server_p50_ms"])
            self.respond(answer())
            self.assertGreater(sweep_hybrid.main(args)["unseen"]["unwanted_read_rate"], 0)

    def test_same_cached_prediction_different_cutoffs(self):
        stage = sweep_hybrid.FastStage(cases.TOOLS)
        self.respond(answer(confidence=.75))
        cache = {}
        def predict(cutoff):
            route = sweep_hybrid.router(stage, self.local, (.75, .25, cutoff), cache)
            return route({"prompt": "which?"})[0].ranked[0]
        self.assertEqual(predict(.5), "workout_history")
        self.assertEqual(predict(.9), "clarify")
        self.conn.request.assert_called_once()

    def test_paired_budget_dry_run(self):
        with patch.object(train_qlora_router, "train") as train, contextlib.redirect_stdout(io.StringIO()):
            configs = train_qlora_router.main(["--dry-run", "--sweep"])
            train.assert_not_called()
        self.assertEqual(len(configs), 12)
        for a, b in zip(configs[::2], configs[1::2]):
            self.assertEqual(a | {"arm": "paired"}, b)
        units = list(train_qlora_router.units(cases.frozen_splits()["train"], 3))
        self.assertEqual(sum(map(len, units)), configs[2]["examples"])
        self.assertEqual(sum(len(unit) == 2 for unit in units), 8)
        for batch in train_qlora_router.batches(units, 8):
            self.assertLessEqual(sum(map(len, batch)), 8)

    def test_checkpoint_selection_is_dev_only_and_resumes(self):
        def fake_train(job, examples):
            (job.out / "adapter_config.json").touch()
            (job.out / "adapter_model.safetensors").touch()
            return {name: dict(unwanted_write_rate=0, unwanted_read_rate=0, invalid=0,
                               escalation_rate=0, first=1, args=float((name == "dev") == (job.rank == 8)))
                    for name in ("dev", "blind", "unseen")}
        with tempfile.TemporaryDirectory() as tmp, patch.object(train_qlora_router, "train",
                                                                 side_effect=fake_train) as train:
            out = Path(tmp) / "out"
            path = Path(tmp) / "train.jsonl"
            path.write_text(json.dumps(cases.load(training=True)[0]))
            args = ["--sweep", "--base", tmp, "--cases", str(path), "--out", str(out)]
            train_qlora_router.main(args + ["--through", "2"])
            self.assertEqual(train.call_count, 2)
            train_qlora_router.main(args)
            self.assertEqual(train.call_count, 12)
            self.assertEqual(len((out / "iteration_log.jsonl").read_text().splitlines()), 12)
            self.assertEqual(json.loads((out / "champion.json").read_text())["config"]["rank"], 8)
            self.assertEqual(json.loads((out / "scorecard.json").read_text())["blind"]["args"], 0)
