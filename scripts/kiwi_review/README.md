# Kiwi evaluation viewer

From Studio’s Research files, save the two prediction JSON files to your
computer if available. Use the actual prediction files from the research
machine if Studio shows only job summaries or artifact IDs. Keep them
outside this public repository. Open `scripts/kiwi_review/index.html`
directly in a modern browser. This single file can also be copied by itself.
No service, model, network or installation is needed.

Choose **Try synthetic demo**, or pick a baseline (A) and candidate (B).
The demo improves exact accuracy from 25% to 50% but stops asking before
editing an ambiguous note. Choose **Should ask first** to see both missed
clarifications, or **First choices disagree** and filter by app and expected
tool. Check errors and export to `kiwi-errors.json`. Selections persist
across filters and pages until you replace a file or restart the demo.
Exports contain prompts, labels, IDs, rankings and argument results for
selected pairs only, plus model names and the evaluation ID. Keep them private.

## JSON format

```json
{"eval_id":"example","model":"A","rows":[
  {"id":"one","app":"Notes","prompt":"Change that one","expected":"clarify",
   "ranked":["edit","clarify"],"optional_args_ok":false}
]}
```

Use nonempty strings, except IDs may also be safe integers and argument
results are booleans. IDs must match in type and value. Row order can differ.
Both files must cover the same nonempty evaluation with identical prompts,
apps and expected tools per unique ID. Extra fields are ignored.

All rates divide by all pairs, independent of filters. Exact means the first
choice matches. Top-3 counts the expected tool anywhere in the first three.
Both include clarify. Abstention counts clarify first regardless of correctness.
Only true passes arguments. Absent or nonboolean results are marked missing
and exported as null. A wrong first choice or explicit argument failure makes
a pair selectable. Missing evidence alone does not establish an error.

Other tool routers can use this viewer by producing the same JSON.
Run regression tests with Python and Node on PATH using
`python -m unittest discover -s tests -p test_kiwi_review.py`.
