"""Synthetic, independent predictions. No model server, accounts or tools."""
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from scripts.ask_deeter_bakeoff import frontier as f


def synthetic():
    return dict(train=[dict(prompt="Search notes about flowers")],
                dev=[dict(prompt="Find recipes for corn", expected="recipe_search", args={"dish": "corn"}),
                     dict(prompt="Show my training history", expected="workout_history", args={})],
                blind=[dict(prompt=f"Find recipes for item {i}", expected="recipe_search",
                            args={"dish": f"item {i}"}, answer=f"Found {i}") for i in range(21)])


def arm(splits, role, split="blind", model=None):
    rows = {}
    for i, key in enumerate(f.requests(splits[split])):
        proposal = dict(tool="recipe_search", args={"dish": f"item {i}"}, answer=f"Found {i}",
                        ms=2, usd=0)
        if role == "hybrid":
            proposal.update(deferred_8b=i == 0, suspect_arg=i == 1, uncertainty=i / 21)
        if role == "frontier":
            proposal.update(ms=8, usd=.01)
        rows[key] = proposal
    return dict(versions=f.manifest(split, splits[split]), model=model or role + "-v1",
                role=role, rows=rows)


class Review(unittest.TestCase):
    def setUp(self):
        self.splits = synthetic()
        self.splits["blind"][3].pop("args")
        self.splits["blind"][4].pop("answer")
        self.splits["blind"][5] = dict(prompt="Something completely unknown")
        self.dev = arm(self.splits, "hybrid", "dev")
        list(self.dev["rows"].values())[1].update(tool="workout_history", args={}, suspect_arg=False)
        self.lock = f.policy(self.splits, self.dev)
        self.hybrid = arm(self.splits, "hybrid")
        self.kiwi = arm(self.splits, "kiwi")
        self.frontier = arm(self.splits, "frontier")
        self.h = list(self.hybrid["rows"].values())
        self.h[0].update(tool="note_search", args={"topic": "zero"})
        self.h[2]["args"] = {"dish": 2}
        self.h[3]["tool"] = "clarify"
        self.h[4]["tool"] = "permission"
        self.h[5]["tool"] = "unsupported"
        self.f = list(self.frontier["rows"].values())
        self.f[1]["tool"] = "delete_note"
        self.frontier["rows"].popitem()

    def replay(self, *others):
        return f.replay(self.splits, self.dev, self.lock, self.hybrid, self.kiwi,
                        [self.frontier, *others])

    def test_matched_review_accounting(self):
        card = self.replay()
        group = card["groups"]["All requests"]
        self.assertEqual((group["total"], group["matched"]), (21, 20))
        self.assertEqual([m["missing"] for m in group["models"]], [0, 0, 1])
        rules = {p["policy"]: p for p in group["policies"]}
        rule = rules["frontier-v1"]
        self.assertEqual((rule["requested"], rule["available"], rule["reviewed"]), (2, 21, 2))
        self.assertEqual([rule[k]["n"] for k in ("route", "exact", "answer")], [19, 18, 18])
        self.assertEqual(rule["exact"], dict(n=18, correct=15, caught=1, introduced=1,
                         missed=2, unsent_errors=2, unnecessary=1, remaining=3, delta_pp=0))
        self.assertAlmostEqual(rule["local_coverage"], .9)
        self.assertEqual(rule["unwanted_reads"], 1)
        self.assertEqual(rule["unwanted_writes"], 1)
        self.assertEqual([rule[k] for k in f.STOPS], [1, 1, 1, 0])
        self.assertAlmostEqual(rule["ms"], 2.8)
        self.assertAlmostEqual(rule["usd"], .02)
        self.assertEqual(rules["No review"]["reviewed"], 0)
        self.assertEqual(rules["Risk 100%"]["exact"]["correct"], 17)
        self.assertAlmostEqual(rules["Risk 100%"]["exact"]["delta_pp"], 100*2/18)
        for name in ("Risk", "Uncertainty", "Random", "Targeted", "8B first"):
            for pct in (5, 10, 15, 20, 100):
                self.assertEqual(rules[f"{name} {pct}%"]["requested"], 21*pct//100)
        self.assertIn("Uncertainty · Low", card["groups"])
        self.assertIn("Tool · recipe_search", card["groups"])
        self.assertIn("Family · kitchen", card["groups"])
        self.assertNotIn("item ", json.dumps(card))
        self.assertNotIn("Find recipes", json.dumps(card))

    def test_no_reference_no_score_and_no_imputed_cost(self):
        del self.f[0]["usd"]
        del self.h[1]["ms"]
        card = self.replay()
        self.assertIsNone(card["groups"]["Tool · unlabeled"]["models"][0]["route"]["delta_pp"])
        policy = card["groups"]["All requests"]["policies"][3]
        self.assertIsNone(policy["usd"])
        self.assertIsNone(policy["ms"])
        self.assertEqual(policy["usd_n"], 19)
        ref = dict(expected="note_search", args={"topic": "42"})
        grade = f.grade(ref, dict(tool="note_search", args={"topic": 42}))
        self.assertEqual(grade, dict(route=True, exact=False, answer=None))

    def test_policy_blindness_and_missing_models(self):
        self.assertGreater(self.lock["weight"], 0)
        extra = arm(self.splits, "frontier", model="other-v2")
        del extra["rows"][list(extra["rows"])[2]]
        a = self.replay(extra)["groups"]["All requests"]
        self.assertEqual(a["matched"], 19)
        self.assertEqual(len(a["models"]), 4)
        self.f[0]["answer"] = "Changed"
        self.h[0]["tool"] = "permission"
        b = self.replay(extra)["groups"]["All requests"]
        self.assertEqual([p["reviewed"] for p in a["policies"]], [p["reviewed"] for p in b["policies"]])
        self.assertEqual(a["policies"][3]["requested"], 2)
        self.assertEqual(f.signals(self.hybrid["rows"]).keys(), self.hybrid["rows"].keys())
        self.assertTrue(all(r.keys() == f.SIGNALS for r in f.signals(self.hybrid["rows"]).values()))

    def test_reject_stale_leaky_or_overlapping_inputs(self):
        for key in self.frontier["versions"]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.replay(dict(self.frontier, model="other", versions=self.frontier["versions"] | {key: "wrong"}))
        for key in ("expected", "answer_ok", "frontier", "correct"):
            self.h[0][key] = True
            with self.assertRaises(ValueError):
                self.replay()
            del self.h[0][key]
        self.lock["weight"] += 1
        with self.assertRaises(ValueError):
            self.replay()
        self.splits["blind"][0]["prompt"] = "  SEARCH  NOTES about Flowers"
        with self.assertRaisesRegex(ValueError, "overlap"):
            f.policy(self.splits, self.dev)

    def test_freeze_lock_and_reproduce(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "experiment"
            path = Path(tmp) / "synthetic.json"
            f.write_json(path, self.splits)
            args = ["--out", str(folder)]
            f.main(["freeze", *args, "--splits", str(path)])
            self.assertFalse((folder / "blind-requests.json").exists())
            f.write_json(folder / "dev-hybrid.json", self.dev)
            f.main(["lock", *args])
            blind = f.read(folder / "blind-requests.json")
            self.assertEqual(set(blind), {"versions", "catalog", "stops", "requests"})
            self.assertNotIn("expected", json.dumps(blind))
            for name, data in [("hybrid", self.hybrid), ("kiwi", self.kiwi), ("frontier", self.frontier)]:
                f.write_json(folder / (name + ".json"), data)
            run = ["replay", *args, "--frontier", str(folder / "frontier.json")]
            f.main(run)
            output = folder / "review-scorecard.json"
            first = output.read_bytes()
            f.main(run)
            self.assertEqual(first, output.read_bytes())
            self.assertEqual(f.read(output), self.replay())
            self.splits["blind"][1]["answer"] = "changed"
            f.write_json(folder / "references.json", self.splits)
            with self.assertRaises(ValueError):
                f.main(run)

    def test_lab_tables(self):
        page = Path(__file__).resolve().parents[1] / "scripts/kiwi_review/index.html"
        logic, ui = re.findall(r"<script>(.*?)</script>", page.read_text(encoding="utf8"), re.S)
        code = logic + """
        const assert = require("node:assert/strict");
        const group = JSON.parse(require("fs").readFileSync(0)).groups["All requests"];
        const {direct, rules, stops} = reviewRows(group, "frontier-v1", "exact");
        assert.equal(direct[2][1], 1);
        assert.equal(rules[3][1], "9.5% (2/21)");
        assert.equal(rules[3][3], "90.0% (18/20)");
        assert.deepEqual(rules[3].slice(6,11), [1,1,2,1,3]);
        assert.deepEqual(stops[0].slice(1), [1,1,1,0]);
        """
        subprocess.run(["node", "--check", "-"], input=ui, text=True, encoding="utf8", check=True)
        subprocess.run(["node", "-e", code], input=json.dumps(self.replay()), text=True,
                       encoding="utf8", check=True, timeout=15)
