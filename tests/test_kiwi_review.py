"""Run the offline viewer's actual comparison functions with Node."""
import re
import subprocess
import unittest
from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "scripts/kiwi_review/index.html").read_text(encoding="utf8")
LOGIC, UI = re.findall(r"<script>(.*?)</script>", HTML, re.S)


class KiwiReviewTest(unittest.TestCase):
    def check_js(self, assertions):
        result = subprocess.run(
            ["node", "-"], input=LOGIC + UI[UI.index("function demoFiles"):UI.index('$("demo").onclick')] +
            """
            const assert = require("node:assert/strict");
            const [a,b] = demoFiles();
            """ + assertions, text=True, encoding="utf8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_paired_rates(self):
        self.check_js("""
            b.rows.reverse();
            const pairs = compare(a,b);
            assert.deepEqual(metrics.map(([,test]) => score(pairs,test)),
              [[1,2,25],[2,4,50],[1,0,-25],[1,2,25]]);
            assert.equal(pairs[3].b.args, null);
            b.rows[3].ranked = ["a","b","c","search"];
            b.rows[3].optional_args_ok = "true";
            assert.deepEqual(score(compare(a,b), metrics[1][1]), [2,3,25]);
            assert.deepEqual(score(compare(a,b), metrics[3][1]), [1,1,0]);
        """)

    def test_incompatible_files(self):
        self.check_js("""
            assert.throws(() => compare(a,{...b,eval_id:"other"}), /evaluation IDs/);
            for (const [field,value,message] of [
              ["id",2,/duplicate/], ["id",null,/missing/], ["expected","x",/differs/],
              ["app","X",/differs/], ["prompt","x",/differs/], ["ranked",[],/ranked/]
            ]) {
              const bad = JSON.parse(JSON.stringify(b));
              bad.rows[0][field] = value;
              assert.throws(() => compare(a,bad), message);
            }
            a.rows.pop();
            assert.throws(() => compare(a,b), /Missing ID in A/);
            assert.throws(() => compare(b,a), /Missing ID in B/);
        """)

    def test_filters_and_selected_export(self):
        self.check_js("""
            a.rows[0].extra = "ignored";
            const pairs = compare(a,b);
            const ids = (...args) => pairs.filter(p => matches(p,...args)).map(p => p.id);
            assert.deepEqual(ids("diff","Notes","clarify"), [2]);
            assert.deepEqual(ids("ask"), [2,4]);
            pairs[2].a = pairs[2].b;
            const out = selectedErrors(pairs,new Set([1,3,4]));
            assert.deepEqual(out.map(p => p.id), [1,4]);
            assert.equal(out[1].a.optional_args_ok, null);
            assert(!JSON.stringify(out).includes("ignored"));
            pairs[2].a.args = false;
            assert(errorPair(pairs[2]));
        """)

    def test_offline_text_only(self):
        self.assertIn("default-src 'none'", HTML)
        self.assertNotRegex(HTML, r"innerHTML|outerHTML|insertAdjacentHTML|eval\(|new Function|<script src|fetch\(")
