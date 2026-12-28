"""Exercise the exact offline reader and comparisons in the shipped page."""
from pathlib import Path
import shutil
import subprocess
import unittest


PAGE = Path(__file__).resolve().parents[1] / "scripts/calcium_review/index.html"


@unittest.skipUnless(shutil.which("node"), "requires Node.js")
class CalciumReview(unittest.TestCase):
    def run_js(self, assertions):
        source = PAGE.read_text(encoding="utf-8").split("<script>")[1].split("</script>")[0]
        result = subprocess.run(
            ["node", "-"], input=source + """
const assert = require("node:assert/strict");
const [f,r]=synthetic();
const options={a:"independent",b:"original",lo:0,hi:47,filter:0,sort:0};
""" + assertions, encoding="utf-8", capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_matching_window_sort_and_disagreements(self):
        self.run_js("""
const data=parse(f,r.split("\\n").slice(0,1).concat(r.split("\\n").slice(1).reverse()).join("\\n"));
const all=compare(data,options);
assert.equal(all.regions.length,12);
assert.equal(all.frames.length,48);
assert.equal(all.frames[0].delta,4);
assert.equal(all.frames.at(-1).delta,-5);
const selection=compare(data,{...options,hi:7,group:"North",sort:1,filter:2});
assert.deepEqual(selection.groups.get("North"),{total:6,n:2,a:1,b:2,ab:1});
assert.equal(selection.regions[0].region,"1");
assert.equal(selection.regions.length,1);
assert.equal(selection.frames.length,8);
assert.equal(selection.frames[0].delta,0);
assert.equal(compare(data,{...options,b:"random",sort:2}).frames[0].delta,3);
""")

    def test_reject_unpaired_or_ambiguous_inputs(self):
        self.run_js("""
assert.throws(()=>parse(f+"\\n0,1,2,3",r),/Duplicate frame/);
assert.throws(()=>parse(f.replace("0,5,6,8","0,5,,8"),r),/invalid number/);
assert.throws(()=>parse(f,r+"\\n"+r.split("\\n")[1]),/Duplicate group/);
assert.throws(()=>parse(f,r.replace("North,Raw","west,Raw")),/needs Raw/);
assert.throws(()=>parse(f.replace("0,5,6,8","90,5,6,8"),r),/Peak frame/);
assert.throws(()=>parse(f.replace("Original","Independent"),r),/duplicate/i);
assert.throws(()=>parse(f,r.replace("Raw","Other")),/without MSE/);
""")

    def test_csv_keys_are_literal(self):
        self.run_js("""
const data=parse("\\uFEFF"+f,r.replaceAll("North",'"<a>, ""x""\"').replaceAll("\\n","\\r\\n"));
assert.equal(data.groups[0],'<a>, "x"');
assert.equal(data.regions.length,12);
""")
