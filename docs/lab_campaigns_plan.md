# Autonomous Lab campaigns (Studio #428)

One start should run a finite list of experiments on the paired computer. Lab shows
which step is running, which result leads and why a step is waiting. Finishing a
list ends the campaign. Deploying, opening Lab or reading status starts nothing.
Training stays offline. A winning score never changes production routing.

## Control choice

The owner selected Campaigns with connected assistant controls in Studio.
The signed-in admin and connected assistants acting as that admin can start
fixed runs and campaigns and stop campaigns. Pause and Resume are on the page.

The **Campaigns** section sits below **Bertha right now**. It offers
Kiwi, Calcium and both in sequence, each with **Start campaign**. During a
campaign the card shows the current recipe, step (for example, 2/4), state,
cooldown or blocker, and the best eligible score for each family. **Pause**,
**Resume** and **Stop** act on this campaign. Keep the individual run buttons
and previous scorecards. Use the shared cards, tags and forms in both themes.

### Companion setup

The Windows companion installer packages the fixed Lab modules alongside the
chat worker. A website deploy cannot update that installed copy. Check
`lab_status` for companion protocol version 2 after the paired device checks
in. Version 0 means this server has not seen a check-in yet. Earlier clients
cannot pick up a campaign, GPU run or sweep.

On Bertha, from a clean checkout of main as the companion user, preview with
`powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\sync_bertha_lab.ps1 -WhatIf`
and omit `-WhatIf` to sync.
The script fast-forwards main (`-NoPull` uses the local commit), backs up
`lab-v2` and `p24.py` together under `backup-before-sync-*` without duplicating
credentials, and updates recipes, scoring, crash reporting, bake-off modules and the read-only
hardware probe in `lab-v2/scripts`. An older P24 runner gets two insertions at the
known crash and event sites during idle sync. The local GPU gate stays untouched.
An unrecognized runner stops the update before the task is stopped. The sync hashes
all installed Lab Python files for `manifest.json` and the single `PINNED`
dictionary in `p24.py` before restarting P24. Wait for Lab to
finish first. Using `-Force` bypasses the job checks and can interrupt a run.

Use local environment variables `DIETER_KIWI_CASES` for the training JSONL,
`DIETER_KIWI_BASE` for the local model directory and `DIETER_CALCIUM_P4_MOVIE`
for one recording. Both Kiwi sweeps use the same built-in development, blind
and unseen sets. The hybrid sweep uses the CPU lexical stage. Offline model
and GPU dependencies are described in the bake-off folders. Run journals
and outputs stay in the user's local application data under Dieter/lab-state.
The supervisor enforces timeouts during disconnected periods. Do not remove
a running experiment's directory.

For new campaign crashes the runner reads at most the last 32 KiB of the log locally.
Studio receives the exit code, Python exception type, a recognized diagnostic phrase
and up to five Python file names and line numbers. Other message text is redacted.
Source lines, folders and logs stay on the paired machine. Older events still file
the generic report. No run folder access is needed by the repair build.

## 1. Recipes and scoring (`recipes`)

Extend [the shared registry](../core/chat/lab_recipes.py). Keep the four existing
commands and both family definitions intact. Each campaign has a fixed title,
ordered recipe IDs and a scoring rule and project destination for each family.

| Campaign | Ordered steps | Primary score |
| --- | --- | --- |
| `kiwi_autonomous_ladder` | `ask_cpu_floor`, `ask_gpu_bakeoff`, `ask_hybrid_sweep`, `ask_qlora_sweep` | Higher exact tool and argument accuracy (`args`) |
| `calcium_autonomous_ladder` | `calcium_eval_calibrate`, `calcium_synthetic_cuda`, `calcium_p4_cuda`, `calcium_context_sweep` | Higher `dff_snr_gain` |
| `full_dual_track` | Kiwi, then Calcium | Separate champions |

Use the existing modules for the hybrid sweep, QLoRA router with `--sweep`,
calibration and the CUDA context sweep. Register `calcium_loss_sweep` as a
separate fixed `--preset loss_sweep` run so each ladder stays four steps.
Every command has a fixed timeout. Pass `--max-vram-gb 20` where supported.
QLoRA already caps its PyTorch allocator at 20 GiB. Its required local base
and training cases, and the recording for calibration and real-data sweeps,
come from companion settings. Use the same frozen splits for both Kiwi sweeps.
Missing settings yield a fixed setup error. Never accept commands, paths,
URLs, model names, extra flags or project destinations from a client.

Treat floor checks, calibration and synthetic data as reference results.
Compare like evaluations only. For Kiwi, select on development scores, require
zero unwanted writes and reject worse unwanted reads or invalid outputs.
Report blind and unseen scores separately without tuning on them. Legacy
tables lack the write metric. Missing evidence cannot count as zero. For
Calcium compare trained methods on matching recording and evaluation windows.
Require no drop in spike correlation and no increase in absolute peak shift
or false activity. A different window needs its own matching baseline before
promotion. Keep the incumbent on ties, missing guardrails or incomparable
scores. Preserve the winning run, row and metrics for each family.

## 2. Campaign state and project notes (`campaigns`)

Add `lab_campaigns` on first use in [LabStore](../core/chat/lab_store.py)
and migrate existing runs with a nullable `campaign_id`. Store owner, key,
family, title, frozen step IDs, state, zero-based index, active run, champion
run and score, cooldown seconds, next eligible time, timestamps and a fixed
status note. Keep per-family winners for the combined campaign. Revalidate
each step against the registry at dispatch. Use the normal database commit
and backup path. Scope every read, transition and callback to the owner.

* Start reserves the owner's single slot, including during pauses and cooldown.
  Use a transaction and uniqueness checks to prevent concurrent starts or two
  check-ins creating two runs. The paired companion's existing check-in is the
  only scheduler. Repeat the same queued run ID until acknowledged.
* Apply a terminal event only once to the current run. Completion can improve
  a champion. Failure and timeout leave it unchanged. Except for the repair
  wait below, advance once, clear the
  active run and wait 45 seconds by default (configurable in the store) before
  the next eligible check-in. Finish after the last step. Show failed steps.
* Pause holds queued work and lets a running step finish. Save progress while
  paused. Resume honors any remaining cooldown. Stop cancels queued work or
  requests a process-tree stop, and prevents all later steps. A late result
  cannot revive a stopped campaign. Stale queue cleanup must never strand it.
* Wire an optional callback from [chat routes](../core/chat/routes.py) to the
  owning Kiwi or Calcium project. Save a pending note with the transition.
  Deduplicate by run ID, retry delivery on check-in and keep advancement
  independent of delivery. Use fixed labels, step, outcome and finite numeric
  metrics only. Never forward unchecked section or metric names.

### Waiting for a fix (Studio #447)

When a campaign reports missing setup or a crash, keep the failed attempt
and reserve its step. On the existing check-in, retry delivery of any unsent
Studio evidence. Match the owner, recipe and cause, including the three known
Kiwi cases in #446. Keep timeouts, checkpoint mismatches, GPU cooldown and
individual runs on their existing paths. This is separate from recovering a
possibly running research job in #405.

Studio's scheduled refresh checks for a finished report and a successful
main deployment containing its merged repair. A fix requiring personal
approval stays out of automatic retries. Only the paired companion can
start the step again, under the usual pause, stop, cooldown and GPU checks.
Use a new run ID once per step. A repeat failure adds evidence and stops
the campaign. Keep both attempts in the notebook and count the step once.

## 3. GPU admission and recovery (`runner`)

Before every GPU launch, [LabRunner](../scripts/lab_runner.py) queries
`nvidia-smi` for free memory, compute PIDs and temperature. Require at least
20,480 MiB free, zero compute applications and at most 82 °C. Windows desktop
graphics and engine counts do not block Lab. Leave the separate synthetic
research job checks intact. A failed probe blocks launch. Support legacy
test samples without a temperature. Above 82 °C keep the same job queued,
show “Cooling down: GPU above 82 C” and probe again after cooldown.
Retain process-tree termination on stop and timeout.

Use a private directory outside Git. Atomically journal the run ID, recipe
version, remaining time budget, checkpoint identity and unacknowledged
numeric event. The current companion drains events before making its request.
Retain terminal events until a successful exchange and replay safely after
network failures. After restart reconcile with the server's active run and
stop state before launching anything. Never launch from a local file alone.
Avoid a second process for a surviving run. Resume compatible Calcium
checkpoints with `--resume` and QLoRA's completed adapters in the same
directory. Restart interrupted non-resumable work in a fresh directory only
within the original deadline. Reject mismatches. Keep all paths, logs,
prompts, frames, predictions and weights local.

## 4. Lab and assistant controls (`controls`)

Use one store for the page and connector. Extend `lab_view` with progress,
eligibility and champions. Protect each `/lab/campaign/` start, pause, resume
and stop POST like the existing admin run form. Disable conflicting starts
when unpaired or busy and enforce the same checks on the server. Show the
actual launch policy. Keep sweep rows separate from model freshness checks.

In Studio's connector, expose a read-only `lab_status` with fixed fields and
numeric scorecards. Under the assistant-control choice, add
`lab_start_campaign`, `lab_stop_campaign` and `lab_start_run`. Require admin
access and derive the owner from the session. Reject foreign IDs and unknown
inputs. Another app can register a fixed recipe, family score rule and note
destination and use the same store and companion.

## 5. Verification (`verify`)

Use a fake clock, temporary SQLite database, fake process tree and stubbed
GPU samples in the Lab tests. Cover migration, double clicks, duplicate and
out-of-order events, failed steps, pause during execution, stop during
cooldown, separate winners, missing guardrails, note retries, and redaction
of keys as well as values. Exercise 82/83 °C, busy compute, low memory,
desktop graphics, probe failure, reboot and lost acknowledgements. Test
the rendered forms, connector permissions and cross-owner refusals.

Run the Lab, Lab compare, Studio research jobs, research check-in and design
tests, then the full suite for shared infrastructure. After CI and deploy,
check the signed-in page, read status, review Studio errors and verify the
paired companion version. Distinguish simulated results from a real GPU run.
Do not launch training as a side effect of verification.
