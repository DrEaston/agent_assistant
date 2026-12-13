# Adaptive Claude reserve plan (Studio #193)

## Goal

Replace Claude Code's fixed weekly floor with a reserve that protects Curtis's likely personal Claude use until
the weekly reset, while letting Dieter spend allowance that would otherwise expire. Now will show the protected
reserve and the allowance currently available to builds, and will let Curtis adjust the reserve policy. A Claude
build must also fit the rolling five-hour window before Dieter starts it.

This belongs in the shared build scheduler: Chat, Studio, projects, scheduled runs, and Always on all ask
`core/chat/builds.py` whether the Claude lane may start. Now is the first consumer of the resulting policy summary;
another app can call the same scheduler method instead of reimplementing usage math.

## Existing behavior and inputs

- Studio #187 gives Claude an independent lane, stops it at a configurable fixed weekly floor, and falls back to
  one Claude build at a time when readings are missing or stale.
- Studio #192 records current Claude Code five-hour and weekly allowance readings, including their reset times,
  and marks them stale after two hours.
- `build_token_usage` records attributable Claude usage when the runner exposes it. Completed build durations also
  remain available in `dieter_chat_builds`.
- `pause_for_limit` is the authoritative emergency pause after Claude reports an actual plan limit. The predictive
  policy in this plan must not clear or shorten that pause.

## Policy contract

The scheduler will expose one provider-neutral-looking `claude_capacity(user_id)` result containing the reading
ages and reset times, weekly remaining percentage, base reserve, effective reserve, build-available percentage,
five-hour remaining percentage, typical-build requirement, and an allow/reason decision. Every Claude admission
path will use this result so Start now, the picker, drains, and Codex handoff cannot disagree.

### Personal-use reserve

The saved setting becomes a **minimum reserve**, defaulting to 10% and clamped to 10–100%. Existing
`claude_weekly_floor` values migrate by being read as this minimum until the new key is saved; no database migration
is needed.

For current weekly snapshots in the preceding four completed weeks, calculate allowance drops between consecutive
readings. Exclude intervals that cross a reset or have unusable timestamps. Attribute the share overlapping Dieter
Claude builds using their recorded token totals when both sides expose comparable counts; otherwise conservatively
exclude build-overlap intervals instead of calling them personal use. Group the remaining drops by weekday/time
before reset and use a robust recent median to project Curtis's non-build use from now to the next reset. Sparse
history falls back to the saved minimum. The base reserve is the larger of the minimum and that projection, capped
at the allowance currently remaining.

The **effective reserve** tapers linearly during the final 24 hours before the weekly reset: the projected portion
above the saved minimum falls to zero first, then the minimum falls toward zero by reset. Thus the rule protects
normal personal use early in the week but deliberately makes expiring allowance available during the last day.
`build_available = max(0, weekly_remaining - effective_reserve)`.

### Five-hour admission

Estimate a typical Claude build from the median of recent completed Claude builds with attributable token usage,
translated into the observed five-hour percentage movement for matching intervals. Use a conservative percentile
once enough samples exist. When token-to-window samples are sparse, use recent successful build duration and a
small configurable safety margin; with no usable history, require a fixed conservative 20% of the rolling window.

A fresh rolling reading admits a build only when its remaining percentage is greater than the estimated typical
requirement plus margin. Zero or a known insufficient amount blocks a start until a later reading/reset, without
creating a `pause_for_limit` pause. The existing fast-failure and explicit limit paths still call
`pause_for_limit`.

### Stale and missing data

If either required reading is absent or older than two hours, retain #187's safe fallback: at most one Claude build
may run, and no reserve or availability number is presented as current. The fallback does not infer extra capacity
from old history. A current weekly reading with an insufficient reserve or a current rolling reading that cannot
fit a typical build blocks new Claude work and lets eligible work route to Codex or Duet as it does today.

## Now

Replace the fixed-floor control with a compact reserve summary in Build controls and details:

- “18% kept for you · 31% available for builds,” using effective values from the shared capacity result;
- the five-hour room and typical-build requirement when current;
- a clear stale/missing-reading explanation when Dieter is in one-build fallback mode; and
- a number input labelled “Minimum kept for you,” default 10%, that saves the new setting and immediately drains
  eligible work.

The status line will name the actual blocking reason (personal reserve, five-hour room, stale meter, or explicit
plan-limit pause). This is a requested change to the existing control rather than a new page design.

## Phases

### 1. `capacity` — Compute reserve and build capacity

- Add the capacity result and pure helpers for reset-aware allowance deltas, personal-use projection, last-day
  tapering, and typical-build requirement.
- Preserve the old setting as a compatibility input and store the new minimum-reserve setting additively.
- Make fresh/stale handling deterministic under an injected clock.
- Test resets, build-overlap exclusion/attribution, sparse history, the 10% minimum, the final-day taper, and typical
  build estimation without storing any conversation or usage-log content.

### 2. `admission` — Apply one rule to every Claude start

- Replace fixed-floor checks with the capacity decision in direct starts, queue drains, Always on, background
  routing, and handoff messaging.
- Require both weekly room above the effective reserve and five-hour room for a typical build.
- Keep one-build fallback for stale/missing readings and keep `pause_for_limit` authoritative after a real limit.
- Test early-week reserve stops, final-day use-it-or-lose-it priority ahead of Codex, insufficient five-hour room,
  stale readings, and emergency pauses.

### 3. `now` — Show and adjust the reserve

- Return the shared capacity summary from `always_on`, replace the old floor form with the minimum-reserve control,
  and show kept/available and five-hour figures with their freshness.
- Keep the old POST route as a compatibility redirect while changing the visible form to the new setting.
- Add `test_studio_193_...` regression coverage and the Studio regression manifest row for the complete promised
  behavior.

## Verification

- Run the complete unit suite before merging each implementation pull request.
- In synthetic scheduler tests, prove the same readings produce the same decision for Start now and Always on;
  stale readings never start a second Claude build; the last-day taper releases allowance; and a too-small
  five-hour window starts no build.
- On the live site, verify Now reports current reserve/available values from #192 readings, saving the minimum changes
  the decision, and no recent application errors appear. If live history is too sparse to estimate personal use or
  a typical build, record that the documented conservative fallback was what could be checked.

No decision is needed before implementation: the report specifies an adjustable reserve, a roughly 10% lower
bound, a final-day taper, and a typical-build gate. The conservative fallbacks above make those choices concrete
without spending allowance merely to calibrate the estimator.
