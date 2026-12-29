import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.ask_deeter_bakeoff import cases, models, run_bakeoff, train_qlora_router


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
        response = self.conn.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps({"choices": [{"message": {"content": json.dumps(data)}}]})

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
        self.assertEqual(config["examples"], 4 + 3 * 4)
        for _, target in train_qlora_router.samples(cases.load(training=True), 2):
            models.decode(json.loads(target))
