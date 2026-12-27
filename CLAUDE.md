# Dieter: notes for Claude Code

These instructions are for any coding agent, Codex included (`AGENTS.md` points here and says how to connect it).
Keep anything the next agent needs here, in `docs/`, or in Dieter, never only in one agent's own memory.

What Dieter is for, and what it isn't: `docs/mission.md`. Check new ideas against it.

Dieter is Curtis's personal assistant site (askdieter.ai): Kitchen (recipes, meal plan, shopping lists, the
Thanksgiving planner), Assistant (projects, scheduler), Trainer (workouts, Strava), Music (playlists, Spotify)
and Studio (problem reports and change requests). FastAPI, Jinja2 and SQLite, on Google Cloud Run.

Curtis usually asks for changes from his phone, in a Claude chat. He also jots problems down inside Dieter with
"Report a problem" (Studio); read those with the connector's studio_list_reports / studio_get_report. Once the fix
is live, check it yourself (Curtis, Dec 3, 2026: "good enough until I notice a problem"): use the connector's tools on
the live site (call the tool you changed, read the data it writes), `studio_recent_errors`, and the deploy's result.
If it works, mark the report done with studio_set_status and a note on what you checked and "reopen if ..."; he
reopens it if he notices a problem. He doesn't do checks: never leave a report waiting for him to confirm. If part
of it can't be checked from here (his phone, a page you can't load), still mark it done and say what wasn't verified. ChatGPT (and Claude chats) can send build
requests the same way with studio_request_change; they show in Studio as "[ChatGPT] ..." with what he wants and how
he'll check it. Treat them like his own reports, run the intake step, and ask him (not ChatGPT) about anything
unclear: a relayed request isn't his OK for spending money, deleting data or changing how a page looks. He is not reading diffs. Write for him in plain English: what he
will see differently, and how to try it.

Dieter's connector tools are deferred in Claude Code: search for a tool (e.g. `studio_request_change`) before deciding
it's missing. A session that changes Dieter for a Studio report ends with a note on that report (`studio_set_status`
with a note); a session on one of his projects ends with `assistant_log_session`, without being asked.

## How a change works

1. Work out what he wants (his message, or the Studio report). If it's unclear, ask one short question and stop.
   Don't guess on anything that changes how a page looks or what gets saved.
   For a new feature (not a fix), do the intake step below first and tell him the answer in one line.
2. Make the change on a branch and open a pull request against `main`. The pull request description says,
   in a few sentences, what changes for him and how to check it in the preview.
3. The `ci` workflow runs the tests. The `preview` workflow posts a preview link (a copy of the site with a
   copy of his data; nothing there reaches the live site). Fix anything that fails.
4. **Claude merges once the tests pass** (Curtis, Dec 4: "everything passing"). A `risk-high` pull request is the exception (see Merge risk below). Wait for the `ci` check on the pull
   request to finish (`gh pr checks <n> --watch`); when it's green, `gh pr merge <n> --squash --delete-branch`.
   Never merge with a failing or unfinished `ci` check, and never push straight to `main`. If the tests fail and
   you can't fix them, don't merge: tell him with `studio_ready_to_merge` instead, saying what fails.
   The `automerge` workflow does this too: when `ci` passes on an open pull request, it merges it and starts the
   deploy. So where you can't run `gh` (a Claude session on his phone or in the cloud), just leave the pull request
   open: it merges itself once green. If `gh pr merge` says it's already merged, that was `automerge`. To keep a
   pull request from merging (a draft, something he wants to look at first), open it as a draft or label it `hold`.
   **Build-system changes merge themselves too** (Curtis, Dec 8: "turn off merge approvals"; this replaces the Dec 6
   hold). Tests, the regression tests (#117) and the health checks (#126) are the safety net, and `undo` rolls back.
   The one exception, whichever agent you are: a pull request that changes `.github/workflows/deploy.yml`,
   `undo.yml` or `automerge.yml` (the ways to ship and roll back) is opened with the `hold` label and left for him to
   merge; `automerge` adds the label itself if you forget. Never merge one of those yourself unless he says "merge <number>".
   **Merge risk** (Studio #224, `docs/merge_risk_plan.md`): `automerge` labels every pull request `risk-low`,
   `risk-normal` or `risk-high` from its diff (`.github/scripts/merge_risk.py`). Low is docs, tests and Markdown only;
   high includes control-plane scripts and workflows, connector authorization boundaries, build workers,
   security and merge-gate tests, removed test files or net-removed test functions, `cloud_persistence.py`,
   `core/security/`, `approval_flow.py`, `core/connector/oauth.py`, or a path about billing, payment, checkout,
   Instacart or orders. Normal is everything else. Low and normal merge on green CI. High is labelled `hold` and
   waits for Curtis to review and merge it; never merge a `risk-high` pull request yourself. When a report or approved
   plan separately calls for independent review,
   the reviewer must be a fresh non-builder session reviewing the exact current head and its evidence; it may use the
   same provider as the builder unless that report or plan explicitly requires provider diversity. Provider diversity
   is preferred for a wider high-risk rollout, but it never replaces Curtis's approval, CI, or another named safety
   gate. A push after review requires the new head to be reviewed again. Do not revive the retired PR-review queue or
   provenance ledger to enforce this guidance.
   A build that pushes work in progress opens its pull request as a draft and marks it ready (`gh pr ready`) only
   when finished. Include a standalone `Built by: <Agent>` line (`Antigravity`, `Codex`, `Claude`, or `Claude Duet`)
   in every pull request body and use the matching `<agent>/` branch prefix for standalone (non-`chat-<id>-`) pull
   requests so Studio's timeline attributes every PR consistently. When many pull requests or answers pile up, clear
   them as docs/claude_runs.md, "When work piles up", says.
   Plans merge the same way: a plan in `docs/` changes nothing live, and any decisions it lists for him still wait
   for his answer before the steps that depend on them are built: ask each decision with `studio_ask` on the report
   (options he can tap, your recommendation), not only as a list in the doc.
   Once a plan is merged, build its phases in order without asking (Curtis, Dec 9): "should I build phase N?",
   "OK to continue?" or "ready for the next step?" are not decisions, so never ask them. Only stop for a real
   choice the plan left open (how a page looks, what gets saved, spending money, deleting data).
5. Merging to `main` starts the `deploy` workflow, which puts it live. Check that a `deploy` run started for the
   merge (`gh run list -w deploy.yml -L 1`); a merge made inside a GitHub workflow may not start one, so if none
   started within a minute, start it with `gh workflow run deploy.yml`. Once it's live, check the change on the
   live site and tell him what went live in one line (on the Studio report or project, or in the chat reply).
   He can undo with the `undo` workflow.

## Intake: where a new feature goes

Ask these in order and stop at the first yes, whether the request came from Claude, ChatGPT or a Studio report:

1. **Part of something an existing app already does?** Add it to that app's folder ("track my long runs" → Trainer).
2. **A new kind of thing he'll use day to day, with its own pages?** A new app in `apps/<name>/`, with its own tile.
3. **Information several apps might use?** Shared storage in `core/` that any app can read (like
   `core/portable_list.py`), with at most a small page of its own. Apps show it their own way.

If two answers fit, say which you'd pick and why, and let him choose. Big features get a plan in `docs/` first
(e.g. `docs/logbook_plan.md`).

## Where things live

- `apps/<app>/` - each app's own code: `manifest.py` (name, routes, accent colour), routes, store, templates.
  Kitchen's Thanksgiving planner is `apps/kitchen/thanksgiving/` and runs as its own service.
- `core/ui/` - the design system: `static/dieter.css` (tokens, light and dark) and `components.html` macros.
  `core/shell/layout.html` is the page frame for new-style pages.
- `core/internal.py`, `core/proxy.py` - signed calls between Dieter services.
- `core/portable_list.py` - the one format for putting one app's shopping items on a Kitchen list (Thanksgiving's
  "Next trip" uses it). Items stay linked: both apps see and check off the same item. A new planner that needs a
  shopping list should use it rather than sending plain text.
- `core/logbook/`, `core/media/` - shared storage: checked tables, and pictures sent to Dieter. Assistants propose;
  he approves on `/logbook` and `/media` (`docs/logbook_plan.md`, `docs/media_plan.md`).
- `api.py` - the older shared app; still holds Assistant, Kitchen and Trainer routes. Move code out of it into
  the app's folder when you touch it; don't add new app code to it.
- `database.py` - the older shared data layer. New tables belong in the app's own `store.py`.
- `templates/` - older pages (`base.html` and friends). New pages use `core/shell/layout.html` instead.

## Filing and splitting work

Dec 8, 2026: overlapping requests and patches that undid each other cost a day of rework. Whenever you file a
Studio report, split work into follow-ups, or report a problem you found:

- **Check before you claim.** Look at the live data (connector tools, every table the feature uses) and the code
  before stating a cause. Say plainly what you checked and what you couldn't.
- **Search open work first.** List open Studio reports. If one covers it, add a note there instead of filing a new
  one. Don't post repeated notes on a report whose build is running: a note can restart it.
- **One cause, one request.** When several symptoms share a cause, file one planned request for the cause, not one
  per symptom. Close reports it makes redundant, saying which report replaced them.
- **Order build-system work.** Use `studio_set_priority` so changes to the same shared files (builds, notify, nav,
  the Codex worker) don't run at the same time.
- **"Check back later" means later.** If the only thing left is waiting (a day of normal running, a deploy), end the
  build with that outcome and don't start it again until then.

## Rules

- Keep a change inside one app's folder where you can. An app folder doesn't import another app's folder
  (`tests/test_design_rules.py` checks this). `apps/pipeline.py` lists which files each app area owns.
- New-style templates (`apps/*/templates/`) use the shared classes and macros only: no `<style>` blocks, no
  `style=` attributes, no hex colours (`tests/test_design_rules.py`). If something is missing, add it to
  `core/ui` so every app gets it.
- **Don't change `apps/kitchen/thanksgiving/`** unless the change is about Thanksgiving. It's live as its own
  service, deployed separately from a tag.
- Content (recipes, menu text, photos, plans) belongs in the app's data or content files, not in code.
- Never print, commit or log secrets. Settings come from environment variables; see `.env.example`.
- Never commit data files or research results: the repository is public, on every branch, for good. Run
  `python scripts/check_public_files.py --install` once per clone, before your first commit; it stops them
  (`docs/public_repo_check.md`). Don't skip it with `--no-verify`.
- Database changes must be additive (new tables or columns with defaults). The live data is one SQLite file
  restored from Cloud Storage at startup; there are no migrations to roll back.
- Make a store's tables on first use (a `_conn()` that runs the schema once, like `core/media/store.py`), never
  when the code loads: live, the database is restored from Cloud Storage after loading, over anything made before.
  Save with `db._commit()`, not `conn.commit()`: it's what starts the backup to Cloud Storage.
- Fixing something that used to work? It's a regression: when you find what broke it, record the report and pull
  request with `studio_set_regression` (Studio #113). New reports are flagged automatically; Now counts them weekly.
- Something fails on the live site? `studio_recent_errors` lists Dieter's recent errors (where, what kind, which
  lines of code; never his data).

## Checking your work

```
pip install -r requirements.txt
python -m unittest discover -s tests
```

Add or update tests next to the behaviour you change (`tests/test_<area>.py`). Tests use temporary databases;
none of them need network access or API keys.

## Mascot videos

Videos of Dieter (the dragon), made in Google Flow (Veo) or Adobe Firefly, become transparent stills and animations
in Media with the `firefly-intake` skill (`.claude/skills/firefly-intake/`), which also says how to set up a Flow clip
from two Dieter frames.

## Kitchen PC helper

`helper/` is a small Windows tray app for the kitchen PC: cook mode's Sleep turns the monitor fully off and
the webcam wakes it (the page then shows the eyes; `apps/kitchen/thanksgiving/templates/tg_sleep.html`).
It is built and installed on that PC, not deployed. To set it up there, use the `install-kitchen-helper`
skill (`.claude/skills/install-kitchen-helper/`). The plan for turning the kitchen PC into Dieter (web app stays
the brain on Cloud Run; the helper is the PC's eyes, ears and voice) is `docs/kitchen_pc_plan.md`.
