# Studio Now: backlog and rolling forecast (Studio #209)

Sent by ChatGPT for Curtis, Dec 13, 2026. This plan changes nothing live. The page design in it needs Curtis's
approval before any phase that changes how Now looks is built (his words: concept approved, earlier mockup
aesthetics rejected, concept approval is not blanket visual approval).

## Intake

Part of **Studio** (Now screen, `apps/issues/`, `docs/now_screen_plan.md`). No new app. The forecast reads scheduler
data in `core/chat/`; the pages stay in `apps/issues/`.

## What exists and is reused

- The **build timeline** (`apps/issues/templates/studio_now.html`, `dieter-timeline.js`, `/apps/issues/now/timeline`):
  one row per builder (#181), outcome colours, Released (#182), pull request markers (#197/#210), pinch/swipe
  history. It stays as is: it is the "history" panel.
- Scheduler facts in `core/chat/builds.py`: report eligibility and lane (`report_eligibility`, `can_run`), file claims
  and waits (`claim_blockers`, `waiting_for`), runner preference, Codex alive/paused, Duet room, usage snapshots.
- Studio report priority (`studio_set_priority`) and status.

No second source of truth: the backlog is computed from the same records the scheduler uses, so it cannot disagree
with what actually dispatches.

## Agreed direction (from his answers)

1. **Shared pool, not lane queues.** Backlog is grouped by readiness, not by lane. Lanes are fluid.
2. **Actual vs forecast kept apart.** Running work is a fact; the forecast is a scenario and is labelled "Forecast".
   Nothing in it is a reservation or fixed assignment.
3. **Two panels** (history and forecast), joined by a shared Now edge, matching lane labels and colours, and a subtle
   highlight on the build IDs that are running. No bridge cards, no extra colours, no repeated labels.
4. **Rolling:** recalculated on every load from live data (completions, quota changes, dependencies, new priority).
5. **No invented ETAs.** A time shows only when grounded; otherwise "unknown" with the reason.

## Design proposal (for approval)

Mobile first (phone, ~390 px wide). Existing timeline panel unchanged and stays first. Below it, one new section
"Backlog and forecast", built from existing shared classes only (section, chips, list rows, the timeline's lane
colours); no new colours.

```
Build timeline                    (existing, unchanged)
  Claude  ──[#541]──[#543 PR]──▮━━━━ now
  Codex   ──[#540]────[#542]──▮━━━━ now
                               ^ running builds cross the Now line

Backlog and forecast
  6 ready · 2 waiting on another build · 1 blocked · 3 watching        (chips; tap to filter)

  Next up (forecast, can change)
  1  #209 Backlog forecast         high    ready
  2  #204 Academy                  normal  ready
  3  #203 Research lane            normal  after #206
  ...

  Forecast timeline  (dashed)
  Claude  ┆ now ▮━━━ ┄┄[#209]┄┄┄[#204]┄┄
  Codex   ┆ now ▮━━━ ┄┄[#203]┄┄┄
          "Dashed bars are a forecast; any lane may take any eligible build."
```

- **Shared Now edge:** the forecast chart starts at the same vertical Now line, same row order and lane colours as
  the history chart; running builds appear in both with a subtle outline (same build number), counted once in the
  summary chips.
- **Ranked list is the main view on phones;** the dashed chart is secondary and scrolls sideways like the timeline.
- Each list row: build/report number, title, priority, one reason chip (ready / waiting on #N / blocked by files in
  use / waiting on you / watching until <day>), and which lanes could take it ("Claude, Codex"), in muted text.
- Rows from future lanes (research, information requests) join the same list with a small kind label and a separate
  count once those lanes exist (#203, #206); nothing is shown for lanes that aren't built.
- Estimates: bar lengths use the median of observed durations for that report area and runner (last 14 days, at least
  3 builds), and capacity from live lanes and quota floors. Fewer than 3 samples, or quota unknown: the bar is a
  plain dashed stub with "duration unknown", no time. No ETA text anywhere unless both are known.

## Phases

1. **Backlog data** (no UI): one function in `core/chat/` that lists queued, running, blocked, waiting and watching
   work with priority, dependencies, eligible lanes and a reason, reconciled against report and build records; JSON
   endpoint `/apps/issues/now/backlog`. Tests with synthetic builds.
2. **Forecast data** (no UI): ranked dispatch order by running the scheduler's own eligibility and claim rules forward
   on a copy; durations from observed history only. Tests: no ETA without data, claim conflicts serialise, priority
   reorders, running work counted once.
3. **Backlog and forecast section** on Now, as designed above (after he approves it). Existing timeline untouched.
4. **Future lanes:** research and information kinds join the list when their lanes ship.

## Decisions for Curtis

- Approve the design above, or say what to change (it reuses the existing timeline look; phases 1 and 2 don't change
  any page and can go ahead either way).
- Whether "watching" reports show in the list by default or only under a chip.
