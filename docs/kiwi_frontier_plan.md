# Kiwi second opinions (Studio #430)

Extend the #429 synthetic bakeoff and Lab's existing Kiwi comparison page.
Another experiment can feed saved, versioned proposals to the same replay.
No campaign, training, paid calls, live routing, tool execution or uploads.
Project 29 retains private inputs and runs under #123. Nothing queues work
in #428. Only aggregate scorecards enter the comparison view.

1. **Freeze inputs and policy (freeze)**. Use disjoint training, development
   and blind prompts. Give each independent producer only the same unlabeled
   requests and catalog. Bind saved proposals to request, catalog, grading and
   model revisions. Choose risk weights using development Hybrid errors only.
   Lock before releasing blind inputs.
2. **Replay second opinions (replay)**. Select from local signals before
   joining any frontier answers or grades. Compare all arms on common cases.
   Show missing responses, denominators, changes and errors by metric, family
   and uncertainty. Check deterministic replays and rejection of stale inputs.
3. **Compare in Lab (lab)**. Read the resulting aggregate locally on the Kiwi
   page. Keep synthetic and real summaries separate. Test the viewer with
   invented data, including missing grades and measurements.

## Replay protocol

### Collect local proposals (Studio #431)

From the checkout root with Python 3.11+, run this PowerShell example
one step at a time. The default uses an invented model stub, including an
invalid reply, and a **synthetic reviewer that always asks to clarify**.
Scores from this example only check the pipeline. Run the regression
tests with `python -m unittest discover -s tests -p test_kiwi_produce.py`.

For an installed model, start a fresh run and replace the `$model` line
with the commented alternative, adjusting both local paths. Use a trusted
CPU build of [llama-completion](https://github.com/ggml-org/llama.cpp/blob/master/tools/completion/README.md)
with the flags in `produce.FLAGS`, file-based JSON schema support and a
single-file, non-thinking ChatML GGUF such as Qwen3-4B-Instruct-2507.
The producer supplies the ChatML wrapper, disables conversation and
offload, and runs one offline process per model call. No server is needed.
The reviewer remains synthetic even with installed weights. To compare
against an independent reviewer, replace only the final `--frontier`
path with its saved proposal file.

```powershell
$run = Join-Path $env:TEMP ("kiwi-" + [guid]::NewGuid())
$d = "$run/evaluator"
$model = @('--stub')
# $model = @('--exe', 'D:/llama/llama-completion.exe', '--gguf', 'D:/models/kiwi.gguf')
python -m scripts.ask_deeter_bakeoff.frontier freeze --out $d
Copy-Item "$d/dev-requests.json" "$run/dev.json"
python -m scripts.ask_deeter_bakeoff.produce dev-hybrid --packet "$run/dev.json" --out "$run/dev-hybrid" @model
Copy-Item "$run/dev-hybrid/dev-hybrid.json" $d
python -m scripts.ask_deeter_bakeoff.frontier lock --out $d
Copy-Item "$d/blind-requests.json" "$run/blind.json"
foreach ($arm in 'kiwi','hybrid') {
    python -m scripts.ask_deeter_bakeoff.produce $arm --packet "$run/blind.json" --out "$run/$arm" @model
    if ($LASTEXITCODE) { throw "Stopped collecting $arm" }
    Copy-Item "$run/$arm/$arm.json" $d
}
python -m scripts.ask_deeter_bakeoff.produce synthetic-reviewer --packet "$run/blind.json" --out "$run/reviewer"
python -m scripts.ask_deeter_bakeoff.frontier replay --out $d --frontier "$run/reviewer/frontier.json"
Write-Output $run
```

Keep the run outside Git. Only the evaluator runs freeze, lock, replay and
the copy steps. Producers read one unlabeled packet each, have separate
output directories and share no prediction cache. For separate machines or
accounts, transfer only the packet out and the arm file back. The local
example uses trusted programs under one account and provides no OS sandbox.
Save the checkout revision (`git rev-parse HEAD`) with the run.

Resume an interrupted producer by rerunning **that produce command**
with the same directory, packet and binaries. Use one writer per directory.
An atomic audit checkpoint binds each completed ID to that run. Process
failures stop collection. An empty reply blocks development until retried,
or is recorded once as missing on blind. Invalid replies count as decisions.
The lock adds only the local revision to the blind packet for these runs.
Both arms must match it. The revision covers the backend, executable and
weight hashes, flags, router version and fixed thresholds.

### Check every decision

```powershell
foreach ($arm in 'dev-hybrid','hybrid','kiwi') {
    $audit = Get-Content -Raw "$run/$arm/audit.json" | ConvertFrom-Json
    $audit.run | ConvertTo-Json -Depth 6
    $audit.decisions.psobject.Properties | ForEach-Object {
        Write-Output $_.Name
        $_.Value | ConvertTo-Json -Depth 5
    }
}
$card = Get-Content -Raw "$d/review-scorecard.json" | ConvertFrom-Json
$card.groups.'All requests' | Select-Object total,matched
$card.groups.'All requests'.models | Select-Object role,model,matched,missing,ms
```

Kiwi proposes directly on every request. Hybrid uses the #429 TF-IDF
stage with cosine at least 0.45 and margin at least 0.10. Otherwise it
defers to the same model (`deferred_8b` marks this path regardless of
model size), clarifying below 0.70 confidence. The audit shows the fast
candidate, both scores and the path taken. Uncertainty is one minus the
chosen stage's cosine or model confidence, clipped to [0,1]. Invalid
responses and argument values absent from the prompt ignoring case set
`suspect_arg`. These signals never use grades. Inspect `proposal` for the
decision and flags. `elapsed_ms` includes routing and `model_ms` includes
process startup and model load when called. Stub timings measure test
overhead only and are omitted from replay. No cost or answer is inferred.

### Freeze and import rules

* Freeze uses the shared synthetic splits. For a larger synthetic set,
  pass `--splits` with one JSON object containing train, dev and blind
  arrays. Each row has a prompt and optional boolean allowed, expected
  tool, args object and answer string. Use the bakeoff catalog. Explicit
  stops are clarify, unsupported, permission and no_tool with empty args.
  Omit missing references. Keep references.json with the evaluator.
* Provide only dev-requests.json to the Hybrid producer. Save its complete
  independent predictions to dev-hybrid.json. Lock chooses the weight that
  ranks exact development errors earliest, breaking ties toward zero.
  The score adds uncertainty to the weight times the number of local flags.
  Candidates are 0, 0.25, 0.5 and 1. The lock binds the development file,
  all splits, catalog and Hybrid revision. Only then is blind-requests.json
  emitted. Do not retune on blind errors or reuse this set as a fresh test.
* Give each independent producer only the blind packet. Save hybrid.json,
  kiwi.json and one file per frontier. Repeat `--frontier` for more models.
  Record a revision identifier for each model and keep the files and code
  revision together. The importer checks structure and versions. Independence
  of external runs must be established when collecting them. Never give a
  producer reference grades, another model's output or a labeled A/B export.
* Open only review-scorecard.json under **Lab → Compare Kiwi and frontier
  review scorecards**. The browser reads files locally. Separate aggregate
  cards from an authorized private evaluator can use the same format with
  cohort and versions.cohort both set to real. Runs are never pooled.
  This harness accepts synthetic cases only.

### Saved proposal format

Copy the entire versions object from the packet, including case, catalog,
grading, split and cohort. Set role to hybrid, kiwi or frontier and model to
a revision such as example-v2. Map the request hashes to proposals under
rows. Omit missing responses. The following illustrates one Hybrid row.

```json
{"tool":"recipe_search","args":{"dish":"squash"},"deferred_8b":false,"suspect_arg":true,"uncertainty":0.7}
```

Only Hybrid supplies the three required signals. Use uncertainty from 0 to
1 and observable local flags. An explicit 8B deferral is independent of a
request to clarify. Optional fields on any proposal are answer (string),
ms and usd (measured, nonnegative). A failed parse can use tool invalid
and empty args. Preserve unwanted proposed actions for safety counts.

### Reading the comparison

The fixed frontier-v1 rule takes the union of the two flags. Each budget
uses the floor of its fraction of all Hybrid responses. Compare deterministic
random order, deferred first, either flag first, uncertainty and development
risk at 5%, 10%, 15%, 20% and 100%. Flag baselines use seeded random order
inside each tier. Ties in risk use request hashes. Selection happens once
globally, before intersecting all arms or slicing by family and uncertainty
(low below 0.33, high from 0.67). Missing responses reduce the common sample.
Always inspect coverage before interpreting gains.

Review substitutes the independent proposal even if it makes a new mistake.
Route scores the first decision. Exact requires the same route and identical
typed arguments. Final answers use literal string equality against supplied
references, a narrow test suited to constrained answers. A missing reference
excludes only that metric. An omitted prediction on a referenced answer earns
no credit. Still wrong includes unselected errors and unsuccessful reviews.
Errors left also includes introduced errors. Wrong or denied reads include
wrong arguments. All writes are unwanted, identified with the bakeoff's write
vocabulary. Timing and cost assume sequential calls and sum both steps on
reviewed requests. Incomplete measurements stay blank. Synthetic tests
exercise accounting only and provide no evidence of actual model performance.
