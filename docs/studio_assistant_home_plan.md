# Studio, Assistant and the homepage: what each is for

Studio request #75 (Dec 6, 2026). Priority low; it goes after #63, #64, #68 and #72 (they change the same
Now screen and Board files, so building it earlier would collide).

## The split

| Place | Is for | Holds |
| --- | --- | --- |
| **Studio** (`apps/issues/`) | Building Dieter | problem reports, change requests, **Now** (what's running, ready to merge, Claude's questions about building Dieter), pull requests, builds |
| **Assistant** (`apps/assistant/`) | General help | to-dos, events and things to remember, projects, Reading |
| **Homepage** | What's due | one list across every app: Studio items that need him ("ready to merge", a question waiting), Trainer, Assistant, Kitchen... |

## Intake

Parts of existing apps; no new app and no new tables. The homepage list reads For you (`core/notify`), which
already collects "what needs him" from each app.

Decision 1 answered (Dec 7): keep the name "Now". Step 1 and the Board-top part of step 2 are built: Now lives at
`/apps/issues/now` (code in `core/now.py` and `apps/issues/routes.py`; Assistant registers what the Board knows with
`core.now.register`), and `/apps/assistant/now...` redirects. Steps 3 and 4 wait for decision 3.

## Steps (each its own pull request, in this order)

1. **Move Now to Studio.** The page, its buttons and its data address move from `/apps/assistant/now...` to
   `/apps/issues/now...`; the old addresses redirect so bookmarks and pushes keep working. The Now tab leaves
   Assistant's menu and joins Studio's. The code moves from `apps/assistant/now.py` into `apps/issues/`
   (an app doesn't import another app's folder, so the pieces both need go in `core/`).
2. **Assistant's Board top.** It no longer shows Now. Project to-dos stay. Projects that are Dieter builds
   (waiting on Claude) are shown in Studio's Now; his own projects stay in Assistant.
3. **Homepage to-do list.** One list from `core/notify`: each app adds what's due (Studio: ready to merge,
   questions; Trainer: check-ins; Assistant: to-dos due), tapping an item opens its app. Replaces nothing he
   uses; the app tiles stay.
4. **Check nothing lost its home**: every link, push and button that pointed at Now still lands somewhere.

## Decisions for him (asked with studio_ask on the report)

1. **Name:** keep "Now" as the Studio tab, or call it something else (e.g. "Running")? Recommended: keep "Now".
2. **Projects:** do the Board's projects (Capstone, Trainer V1...) stay in Assistant, or move to Studio, since
   Claude builds them? Recommended: stay in Assistant; only Claude's questions and builds show in Studio.
3. **Homepage list:** show everything due, or only the top 5 with "see all"? Recommended: top 5.

Steps that depend on an answer wait for it.
