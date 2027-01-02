# Keep research together and make each experiment readable

Studio #483. Start at **Research**, choose a track, and open its notebook. A reader
should be able to tell what was tried, what worked, what remains uncertain and
where to find the evidence for a particular run. A project is another way in.

**Ownership.** Studio (`apps/issues`) already serves Research, Lab and individual
tests. It owns the full notebook page and download. Assistant keeps project links
and old addresses working. The shared reader in `core/chat/lab_notebooks.py`
supplies both apps and the connector. Another app can register a family, methods
and scoring rules and link to the same reader without copying a notebook.

## Where the evidence lives today

| Evidence | What survives | What needs attention |
| --- | --- | --- |
| Lab | `lab_runs` holds attempts, times, sanitized scorecards and a recipe fingerprint. `lab_campaigns` groups steps and winners. | Preserve retries, partial campaigns and standalone runs. The recent retry and crash-report work (#479 and #480) belongs to Lab. |
| Research | [Track and test views](../apps/issues/templates/studio_research.html) already exist. The complete notebook and download use project routes. | The overview replaces the notebook's advice. The notebook can repeat resolved setup failures, and a changed metric name can hide a newer comparison. |
| Projects | `lab_notebooks` stores structured content and Markdown by owner, project and slug. Sync also writes the Markdown to `project_artifacts`. | Two copies can age independently. A successful sync check by run ID alone misses changes to the summary rules. |
| Workstation | The [Lab runner](../scripts/lab_runner.py) reads the top-level scorecard. QLoRA keeps individual adapter results and hybrid keeps a trial grid. Calcium already exports multiple rows and keeps finer evidence locally. | The winning card cannot reconstruct all trials. The temporary run directory loses its association with the Lab ID when the journal advances. Local outputs need a separate recovery copy. |
| Other history | The [standalone loop](../scripts/run_bertha_research_loop.py) can publish numeric project notes per iteration. Earlier studies and project summaries have their own sources. | Notes lack a reliable Lab identity. Keep their origin visible and avoid counting them as new runs. |

The database backup covers committed records. It cannot recover files that never
left the workstation. Keep the [campaign rules](lab_campaigns_plan.md), [sweep
definitions](research_sweeps_plan.md) and [public repository checks](public_repo_check.md).
No raw data, real scores, account details or private source locations belong in Git.

## Implementation order

After this plan merges, work through these phases in order. Continue on the same
implementation branch while dependencies allow. Reading a page, syncing evidence
or checking a deploy must never launch training, change production routing or
authorize an upload.

### 1. Open current notebooks from Research (`home`)

Keep the track overviews and test URLs. Add **Full notebook** to each card and
overview. Serve `/research/kiwi/notebook` and `/research/calcium/notebook` with
`/notebook.md` appended for downloads. Register the fixed routes before the
generic test route. Use the shared layout and macros. Resolve the public track
name through the registry (Kiwi uses the internal family `ask`). Show the question
and method even before the first score, with an explicit empty result.

* Give each card two or three sentences drawn from the notebook hypotheses and
  method, followed by one result line linked to the run. Kiwi asks whether a
  local router picks the right tool and inputs safely. Compare keywords, a GPU
  model, a hybrid and a trained adapter. Calcium asks whether reducing noise
  preserves real activity. Explain calibration, simulated signals, recordings
  and varying the number of neighboring frames.
* Use only completed, sanitized evidence. Label the metric and evaluation split
  or window. Show the best eligible result within a comparable group. When only
  a reference or observed high score exists, label it accordingly. Preserve
  separate Calcium windows and the spike, timing and quiet-region checks.
  Check actual values before claiming an improvement, including ties and missing
  metrics. A higher blind score alone cannot promote a router.
* Generate interpretation and advice once for the overview, notebook, Markdown
  and connector. Use latest completed scores per recipe, with a stable tie break.
  Count distinct scored steps. Say “baseline only” only when that is all that
  scored. Keep every failure in history. Recommend setup only for unresolved
  failures. A later failed retry leaves the last completed comparison intact.
* For Kiwi, distinguish development selection from blind and unseen evaluation.
  Compare hybrid and QLoRA exact tool and input matches on like splits. Report
  unwanted reads and median response time when measured. Recommend reducing
  unwanted reads when present. Suggest the existing hybrid plus adapter test
  (#482) if both stages scored and the combination has yet to score. Once it
  has, report its results and handoff rate. For charts, normalize `ask-R` and
  `clarify_recall` and select the newest comparable card containing each metric.
  Keep each chart's rows and source link together.
* Update project links and connector URLs. Validate owner, project and slug
  before redirecting old detail and download links. Retain project index and
  sync behavior. Enforce Research admin and scope checks on both reads and
  downloads, without exposing another owner's data through redirects.

Test empty, baseline-only, all four steps with recovered failures, a newer
combination, out-of-order results, the recall alias, incomparable windows and
old bookmarks. Check both projects and both tracks, owner isolation, denied
access, download contents and agreement across surfaces.

### 2. Generate notebooks from Lab history (`history`)

Make owner and family the lookup key. Keep `project_id` as a relationship.
Build a single view from all owned attempts and campaign membership, independent
of the recent Lab display limit. Preserve original IDs, retries, timestamps,
source links and failure evidence. Overlay active work separately. A stopped
or failed attempt never contributes a winning score.

Preserve existing rows in place. Use the shared projection on read, including
in phase 1 so a stale snapshot never needs another run to refresh it. Reuse
stored notebooks as a fallback for missing historical source records, label
the snapshot and flag discrepancies. Keep old artifact bodies intact for
recovery. Resolve generated notebook artifacts as private links by type and
verified ownership. Write only a link for new ones. Leave unrelated or edited
artifacts alone. Remove the full-body mirror from sync and keep retries
idempotent. Use additive schema changes on first use and `db._commit()`.

Test a populated old database before and after two syncs, including a missing
source, an edited artifact, a mixed campaign and two owners. Compare IDs,
attempt counts and preserved bodies. No page read should rewrite history.

### 3. Keep every configuration and code version (`trials`)

At launch, persist a private local manifest binding the Lab run ID, recipe,
version and output directory. Keep it after terminal acknowledgement. Reuse
`lab_runs.version`, the fingerprint of the recipe command, timeout and source
files from [recipe_version](../core/chat/lab_recipes.py). Also capture the
installed source revision at sync time when verifiable. Distinguish the release
from the fingerprint. Never infer an old run's revision from today's checkout.

* Add an owner-scoped child table keyed by run, configuration ordinal and
  evaluation group. Keep versioned, bounded numeric settings and metric maps,
  selection flag, and completeness. Use recipe-defined numeric codes for
  categories. Validate both ends against fixed keys, ranges and finite values.
  Only fixed identifiers and validated version digests accompany the numbers.
* Read each QLoRA result marker once (all 12 settings combinations, including
  rank, clarification weight and training arm), hybrid trial thresholds and
  development scores, and each Calcium configuration, method, radius and
  recording ordinal where available. Keep measured splits separate. Do not
  copy a winner's blind results to other trials or invent absent settings.
* Send bounded batches with durable retry and independent acknowledgement.
  Verify owner and recipe against the run. Deduplicate replays and quarantine
  conflicting records. Missing batches must be visible and retryable without
  replaying a campaign transition. Preserve old companions and scorecards.
  Accept partial evidence separately from a successful run.
* Show a run's versions, configuration count and expandable comparison in
  Research. Backfill only when local evidence proves the association. Leave
  unmatched history marked unavailable. Never match by score or time alone.
  Update the companion packaging and idle sync together, preserving local
  safety checks. A website deployment alone cannot update the runner.

Test all configurations with synthetic fixtures, truncated and duplicated
batches, restarts, old clients, foreign runs, invalid keys, paths, nonfinite
numbers and missing versions. Verify that champion selection is unchanged.

### 4. Connect earlier studies (`sources`)

Add an owner-scoped relation from track to source type and stable internal
reference. Under **Earlier work**, connect [Model 1](model1_denoiser_plan.md)
to Calcium and its verified study record. Distinguish the brief from results.
Locate the earlier Research Summary artifacts through owned projects and
verify subject and destination before linking. An ambiguous source stays
unassigned. Link to authorized records without copying private repository
contents, publishing local paths or converting old notes into scores.
Recheck access when opening a link. Test repeat indexing, missing records,
renames, revoked access and cross-owner isolation.

### 5. Back up and recover private outputs (`backup`)

Use the owner's existing private Google Drive storage. Keep this separate from
numeric sync to Dieter. Before enabling transfers, verify the intended account,
private destination, authorization and available space. Never create sharing
links, use a shared folder, change permissions or buy space. If privacy or
capacity cannot be verified, pause with a reason. If space runs short, show
the shortfall and ask the owner before any paid change.

1. After each terminal run, queue closed adapter files, completed checkpoints,
   run logs and per-configuration results. Include useful completed outputs
   from interrupted runs. Exclude datasets, recordings, prompts, private inputs,
   credentials, base models and files containing private inputs. Skip unsafe
   logs, links, temporary files and unknown files. Never copy a whole run tree.
2. Run a daily reconciliation for missed work and eligible existing outputs.
   Keep a private durable queue. Verify sizes and checksums, retry interruptions
   without duplicating files and retain originals. A successful training run
   and a verified backup are separate states.
3. Organize the private copy by track, Lab run ID and configuration. Store a
   recovery manifest with file roles, checksums and private object references
   alongside it. Show backup status and the run lookup key in the notebook.
   Use that key in the private archive to find the manifest and recover a
   chosen file into a fresh location. Keep file paths, Drive identifiers,
   log text and credentials out of Dieter.

Test with a fake destination, low space, wrong account, inherited sharing,
missing files, interrupted uploads and corruption. Verify a synthetic restore
by checksum without overwriting a working file. Require actual authorized
workstation evidence before reporting a real backup as verified.

## Release checks

Extend `tests/test_research.py`, `tests/test_lab_notebooks.py` and the Lab,
runner and sync tests. Run design checks for templates and the full suite for
shared changes. Compare old and new history counts privately. After CI and
deployment check both notebooks, downloads, legacy links, connector output and
Studio errors. Verify companion delivery separately. Roll back readers and
stop new transfers if evidence disagrees, preserving old rows, local outputs
and queued work for reconciliation.

## Workstation recovery procedure

Only the workstation companion can transfer files. Website deployment, notebook
reads and numeric sync do not authorize Drive access. Choose one option below.

### Use Drive for Desktop without an OAuth file

When Lab is idle, click **Update Lab**. Once the companion restarts, open
PowerShell and run

```powershell
Set-Location -LiteralPath "$env:USERPROFILE\Deeter\companion\lab-v2"
python -m scripts.lab_backup connect-folder
python -m scripts.lab_backup check
```

Choose an existing, dedicated private folder in My Drive outside Git and Lab
state, or pass its quoted path after `connect-folder`. Check the signed-in
account, sharing and free space before typing `ENABLE`. No Google Python
packages are needed. The path stays in local `drive.json`. **Verified** means
Lab restored from the mounted folder. Check Drive for Desktop separately
for completed cloud sync and check sharing in Drive.

The companion reopens each new file before and after publishing it, allowing
up to 3.5 seconds of retry delays at each step for a mounted drive to catch up.
It never replaces a conflicting copy. The read-only `check` command also shows
the last recorded result and step for each run checked by this version.
These details stay on the workstation. A failed check leaves the original
in place for the next reconciliation. Only a successful sample restore can
produce the first Verified receipt.

If the mounted copy fails a file safety check, the local step names the
reason. A missing link count is acceptable only when Windows reports that
the open file's volume cannot create hard links. A failed or empty volume
query leaves the backup paused. Multiple links and reparse points always
stop the check. This exception never applies to the original Lab outputs.

### Connect Google Drive on Bertha with OAuth

This option needs an existing desktop OAuth client with the Drive API available and
the optional Python packages `google-api-python-client` and
`google-auth-oauthlib` in the companion environment. Keep all authorization
files in the private user profile, outside Git. Never send them to Studio.

1. Have the original JSON file for an existing [Google Desktop app](https://developers.google.com/identity/protocols/oauth2/native-app)
   ready in a private folder outside Git.
   Never paste the file or a sign-in code into chat.
2. When Lab is idle, click **Update Lab** in the workers window. Wait for
   **Lab updated. Companion started.** Open PowerShell and run these lines
   one at a time. Stop if a command fails.

   ```powershell
   Set-Location -LiteralPath "$env:USERPROFILE\Deeter\companion\lab-v2"
   python -m pip install --user google-api-python-client google-auth-oauthlib
   python -m scripts.lab_backup connect
   ```

3. Choose the file in the picker. Enter the intended private account email
   locally and review Google's consent page. The helper requests only
   [file access for this app](https://developers.google.com/workspace/drive/api/guides/api-specific-auth)
   (`drive.file`). It checks the account and My Drive root, then shows free
   space. Type `ENABLE` only if this is the intended account. Cancel to leave
   transfers off. Run `python -m scripts.lab_backup check` for a read-only check.

### Find and recover a file

1. After each terminal run and daily while the companion is running, it checks
   locally bound runs and writes private My Drive files named
   `Dieter <track> <run> <role>`. Search for the notebook lookup key to find
   `manifest.json`. The manifest contains file roles, sizes, SHA-256 checksums
   and private references. The original Lab files stay in place. Unknown older
   directories without proof of their Lab ID remain untouched.

   For Kiwi Unseen Guard, restore both `masked-weights.safetensors` and
   `masked-config.json` into separate fresh folders. These are the trained
   adapter and its filtered settings. Use the original base model and tokenizer
   locally. For Calcium's held-out adaptation and hybrid loss runs,
   `out-SUPPORT.pt` is the shared model. Each separate fit has a role such as
   `recording-1-P4Finetune-SUPPORT.pt`. The number identifies a recording
   within that run. No recording is included in the checkpoint.

2. Before showing **Verified**, Lab retrieves the manifest and restores the
   smallest archived file to a temporary folder. It checks the file against
   the original checksum, removes the temporary copy and keeps a local receipt.
   Daily checks still inspect all remote sizes and checksums. A repair repeats
   the restore check.
3. Use the role in that manifest with
   `python -m scripts.lab_backup restore <track> <run> <role> <new-folder>`.
   A failed check leaves any partial download separate from working files.
   To pause transfers set the private `drive.json` setting `enabled` to false.
   Never fix a privacy or space warning by sharing a folder or upgrading storage.
