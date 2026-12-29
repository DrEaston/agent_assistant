"""Synthetic CPU checks only. No weights, services, grades or tools for producers."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from scripts.ask_deeter_bakeoff import cases, frontier as f, models, produce as p


class Producers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.evaluator = self.root / "evaluator"
        self.args = ["--out", str(self.evaluator)]
        f.main(["freeze", *self.args])
        self.dev = self.root / "dev.json"
        self.blind = self.root / "blind.json"
        shutil.copyfile(self.evaluator / "dev-requests.json", self.dev)

    def produce(self, name, *args):
        packet = self.dev if name == "dev-hybrid" else self.blind
        if name != "synthetic-reviewer" and not args:
            args = ["--stub"]
        return p.main([name, "--packet", str(packet), "--out", str(self.root / name), *args])

    def lock(self, *args):
        path = self.produce("dev-hybrid", *args)
        shutil.copyfile(path, self.evaluator / path.name)
        f.main(["lock", *self.args])
        shutil.copyfile(self.evaluator / "blind-requests.json", self.blind)

    def test_independent_packets_through_matched_replay(self):
        self.lock()
        packet = f.read(self.blind)
        # No evaluator directory, reference loader or grade function available.
        hidden = self.root / "hidden"
        self.evaluator.rename(hidden)
        with patch.object(cases, "frozen_splits", side_effect=AssertionError), \
                patch.object(f, "grade", side_effect=AssertionError), \
                patch.object(p.subprocess, "run", side_effect=AssertionError):
            hybrid = self.produce("hybrid")
            kiwi = self.produce("kiwi")
            reviewer = self.produce("synthetic-reviewer")
        hidden.rename(self.evaluator)
        h, k = f.read(hybrid), f.read(kiwi)
        self.assertEqual(h["model"], k["model"])
        self.assertTrue(h["model"].startswith("kiwi-stub-"))
        self.assertEqual(f.read(reviewer)["model"], "synthetic-reviewer-always-clarify-v1")
        self.assertEqual(h["rows"].keys(), packet["requests"].keys())
        self.assertEqual(k["rows"].keys(), h["rows"].keys())
        audit = f.read(hybrid.parent / "audit.json")
        self.assertEqual(audit["run"]["config"]["fast"], "tfidf")
        for key, row in h["rows"].items():
            trace = audit["decisions"][key]
            self.assertEqual(trace["proposal"], row)
            self.assertEqual(row["deferred_8b"], trace["path"] == "specialist")
            self.assertGreaterEqual(trace["elapsed_ms"], 0)
            self.assertFalse(f.SIGNALS.intersection(k["rows"][key]))
            self.assertNotIn("ms", row)
        fast = cases.prompt_hash("Check notes about nets")
        self.assertFalse(h["rows"][fast]["deferred_8b"])
        self.assertEqual(h["rows"][fast]["args"], {"topic": "nets"})
        self.assertEqual(k["rows"][fast]["tool"], "workout_history")
        bad = h["rows"][cases.prompt_hash("Look for oatmeal")]
        self.assertEqual((bad["tool"], bad["suspect_arg"], bad["uncertainty"]), ("invalid", True, 1))
        for path in (hybrid, kiwi):
            shutil.copyfile(path, self.evaluator / path.name)
        args = ["replay", *self.args, "--frontier", str(reviewer)]
        f.main(args)
        card = f.read(self.evaluator / "review-scorecard.json")
        group = card["groups"]["All requests"]
        self.assertEqual(group["matched"], len(packet["requests"]))
        self.assertTrue(all(m["ms"] is None for m in group["models"]))
        k["model"] = "another-revision"
        f.write_json(self.evaluator / kiwi.name, k)
        with self.assertRaisesRegex(ValueError, "locked local revision"):
            f.main(args)

    def test_strict_version_split_and_unlabeled_checks(self):
        self.lock()
        packet = f.read(self.blind)
        key = next(iter(packet["requests"]))
        malformed = [dict(packet, expected={}), dict(packet, grades={}), f.read(self.dev),
                     dict(packet, requests={key: "different"}), dict(packet, requests={key: {}}),
                     dict(packet, catalog={}), dict(packet, stops=[])]
        for field in packet["versions"]:
            malformed.append(dict(packet, versions=packet["versions"] | {field: "stale"}))
        for wrong in malformed:
            with self.subTest(wrong=wrong.keys()), self.assertRaises(ValueError):
                p.unpack(wrong, "blind")
        for changed in ["different", None]:
            with self.assertRaisesRegex(ValueError, "Wrong model"):
                p.collect(dict(packet, local_revision=changed), "kiwi", p.SyntheticStub(), self.root)
        with self.assertRaisesRegex(ValueError, "Checkpoint"):
            p.collect(packet, "hybrid", p.SyntheticStub(), self.root / "dev-hybrid")

    def test_resume_only_unfinished_decisions_and_reject_damaged_checkpoint(self):
        self.lock()
        prompts = list(f.read(self.blind)["requests"].values())
        calls = []
        predict = p.SyntheticStub.predict

        def interrupt(stub, prompt, catalog, *, raw):
            if len(calls) == 2:
                raise InterruptedError
            calls.append(prompt)
            return predict(stub, prompt, catalog, raw=raw)

        with patch.object(p.SyntheticStub, "predict", interrupt), self.assertRaises(InterruptedError):
            self.produce("kiwi")
        self.assertFalse((self.root / "kiwi" / "kiwi.json").exists())
        audit = self.root / "kiwi" / "audit.json"
        first = f.read(audit)["decisions"]
        self.assertEqual(len(first), 2)
        with patch.object(p.SyntheticStub, "predict", autospec=True, side_effect=predict) as model:
            result = self.produce("kiwi").read_bytes()
            self.assertEqual(result, self.produce("kiwi").read_bytes())
            calls.extend(call.args[1] for call in model.call_args_list)
        self.assertEqual(calls, prompts)
        saved = f.read(audit)
        for key in first:
            self.assertEqual(saved["decisions"][key], first[key])
        saved["decisions"].popitem()
        f.write_json(audit, saved)
        with self.assertRaisesRegex(ValueError, "Checkpoint"):
            self.produce("kiwi")

    def test_file_only_adapter_permission_missing_and_changed_weights(self):
        exe, weights = self.root / "fake binary.exe", self.root / "fake model.gguf"
        exe.write_bytes(b"synthetic")
        weights.write_bytes(b"synthetic")
        args = ["--exe", str(exe), "--gguf", str(weights)]
        seen = []

        def complete(cmd, *, cwd, env, **kwargs):
            self.assertEqual(cmd[:3], [str(exe.resolve()), "-m", str(weights.resolve())])
            self.assertEqual(cmd[cmd.index("-ngl")+1], "0")
            self.assertEqual(cmd[cmd.index("--device")+1], "none")
            self.assertIn("--offline", cmd)
            self.assertFalse(any(k.startswith("LLAMA_ARG_") for k in env))
            self.assertEqual(f.read(cwd / "schema.json"), models.SCHEMA)
            prompt = (cwd / "request.txt").read_text(encoding="utf8")
            self.assertNotIn("expected", prompt)
            self.assertNotIn("references", prompt)
            self.assertNotIn("Read permission denied. Read permission denied.", prompt)
            seen.append(prompt)
            data = dict(choice=dict(tool="note_search", args={"topic": "invented"}),
                        alternatives=[], confidence=.9)
            output = json.dumps(data).encode() + b" [end of text]\n"
            if "oatmeal" in prompt:
                output = b""
            if "fruit" in prompt:
                output = b'{"choice":{"tool":"delete_note"}}'
            if "parsnips" in prompt:
                output = b"not json"
            return p.subprocess.CompletedProcess(cmd, 0, stdout=output)

        with patch.dict(p.os.environ, LLAMA_ARG_RPC="unused"), patch.object(
                p.subprocess, "run", side_effect=complete):
            self.lock(*args)
            self.assertTrue(any("Read permission denied." in text for text in seen))
            hybrid = self.produce("hybrid", *args)
            kiwi = self.produce("kiwi", *args)
            trace = f.read(hybrid.parent / "audit.json")
            self.assertEqual(trace["run"]["config"]["backend"], "llama.cpp-cpu-chatml")
            self.assertEqual(trace["run"]["config"]["gguf_sha256"], p.file_id(weights))
            rows = f.read(hybrid)["rows"]
            self.assertNotIn(cases.prompt_hash("Look for oatmeal"), rows)
            self.assertEqual(rows[cases.prompt_hash("Delete a note about fruit")]["tool"], "delete_note")
            self.assertEqual(rows[cases.prompt_hash("Can I cook parsnips?")]["tool"], "invalid")
            self.assertTrue(rows[cases.prompt_hash("Open the project")]["suspect_arg"])
            self.assertTrue(all(row["ms"] >= 0 for row in rows.values()))
            for path in (hybrid, kiwi):
                shutil.copyfile(path, self.evaluator / path.name)
            f.main(["replay", *self.args, "--frontier", str(self.produce("synthetic-reviewer"))])
            group = f.read(self.evaluator / "review-scorecard.json")["groups"]["All requests"]
            self.assertEqual(group["matched"], group["total"] - 1)
            self.assertEqual(group["models"][0]["unwanted_writes"], 1)
            weights.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "Wrong model"):
                self.produce("kiwi", *args)
            with self.assertRaisesRegex(ValueError, "Checkpoint"):
                self.produce("dev-hybrid", *args)

    def test_missing_dev_response_cannot_lock(self):
        with patch.object(p.SyntheticStub, "predict", side_effect=p.MissingResponse):
            with self.assertRaisesRegex(ValueError, "Missing development"):
                self.lock()
        self.assertFalse((self.evaluator / "policy.json").exists())
        self.lock()


if __name__ == "__main__":
    unittest.main()
