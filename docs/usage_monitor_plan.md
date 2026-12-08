# Codex usage and credit monitor

Studio #104 (Dec 7, 2026): Curtis wants enough warning about Codex allowance and purchased credits to avoid a
surprise stop. The useful part is a trustworthy history owned by Dieter, not another estimate that looks exact.

## Intake

This is **shared information with a small Assistant page**. Collection and history belong in
`core/usage_monitor/` so a later Claude adapter can write the same kind of snapshots. Assistant owns the phone
dashboard and setup page. The existing notification system owns warning delivery.

This fits Dieter's mission: it keeps builds moving, keeps the state independent of one model company, and leaves
Curtis in control. It does not buy credits, redeem resets, change limits, or use a model to collect data.

## What OpenAI supports today

Checked Dec 7, 2026:

- OpenAI says the authoritative personal-account displays are **Settings > Usage** in ChatGPT and **Usage &
  billing > Analytics** in the Codex app. They can show remaining allowance, reset times, credit balance, credit
  history, and usage by model where available. An active CLI session can show usage with `/status`.
  ([OpenAI: Using Codex with your ChatGPT plan](https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan))
- Allowances can be shared across Codex, Work, and other agentic products. A Codex-only burn rate must therefore be
  labelled as an estimate of the shared pool, not attributed entirely to Codex.
  ([OpenAI: Understanding ChatGPT and Codex usage limits](https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-usage-limits))
- Purchased credits are used after included allowance, and the supported place to see the balance and recent use
  is the same Usage/Analytics UI.
  ([OpenAI: Credits for flexible usage](https://help.openai.com/en/articles/12642688-using-credits-for-flexible-usage-in-chatgpt-personal-plans))
- A reset can change both the short and weekly windows and can change the next weekly reset date. Dieter must store
  each window separately instead of inferring one from the other.
  ([OpenAI: How resets work in Codex](https://help.openai.com/en/articles/20001498-how-resets-work-in-codex))

There is no documented, non-interactive personal-account usage API or CLI JSON export. `/status` is interactive.
The first version therefore uses explicit manual reporting of values Curtis can verify in the supported UI. It
does not inspect Codex authentication, scrape ChatGPT, parse private endpoints, or copy session tokens. Automatic
collection is an adapter to add only when OpenAI documents a machine-readable source.

## What he sees

`/apps/assistant/usage` is a phone-sized page with one section per provider. The Codex section shows:

- each current allowance separately (for example, 5-hour and weekly): percentage remaining, reset time, when it
  was last verified, and `current`, `stale`, or `unavailable`;
- purchased credit balance when reported, kept separate from included allowance;
- recent snapshots and consumption since the preceding comparable snapshot;
- projected exhaustion only after there are at least two comparable snapshots in the same reset window. It is a
  range with an `estimate` label, and disappears when usage rises, a reset occurs, the source is stale, or the
  points are not comparable;
- warning choices, defaulted on at 50%, 25%, and 10% remaining. Each threshold warns once per allowance window and
  may warn again after a reset starts a new window.

The page never combines a short rolling limit, a weekly limit, and credits into one misleading percentage. A
snapshot older than 6 hours is stale for the short window; one older than 24 hours is stale for weekly allowance
and credits. `Unavailable` includes a reason and preserves the last known value with its timestamp.

The first setup page gives two reporting paths:

1. Open OpenAI's Usage/Analytics screen and enter the displayed values on the phone page.
2. On the PC, run a standard-library helper, `scripts/report_ai_usage.py`, which prompts for the values copied from
   `/status` or the supported Usage screen and sends only the normalized snapshot to Dieter. The Dieter device
   token is stored in Windows Credential Manager, following the existing tracked-repository helper pattern.

The helper never launches Codex, reads its sign-in files, watches the clipboard, or runs on a schedule in this
manual phase. Setup instructions say exactly which OpenAI screen supplied each field.

## Shared data model

`core/usage_monitor/store.py` creates additive tables on first use:

- `usage_sources`: user, provider (`openai` initially), source kind (`manual_web` or `manual_cli`), last success,
  last attempt, and unavailable reason;
- `usage_snapshots`: source, observed time, received time, provider, product/pool label, period kind, remaining
  percent, reset time, credit balance and unit, availability, and a schema-versioned raw normalized payload;
- `usage_warning_settings`: user, provider, period kind, threshold, enabled;
- `usage_warnings_sent`: user, provider, period kind, window identity, threshold, snapshot and sent time.

Percentages, money/credits, and timestamps stay typed and separate. Unknown is stored as null, never zero. The
store accepts multiple providers without importing an app. Each snapshot keeps its source and observed time so a
future adapter can coexist with manual entries and so Dieter can prefer the freshest verified source.

`core/usage_monitor/service.py` validates snapshots, detects resets, calculates deltas and conservative linear
projections, and posts threshold crossings through `core/notify`. The public interface is provider-neutral:
`record_snapshot(user_id, snapshot)`, `current(user_id, provider)`, `history(...)`, and
`configure_warnings(...)`. Another app or provider uses those calls and supplies its own adapter.

The authenticated ingestion route accepts only the small normalized schema, rejects future timestamps and
out-of-range values, rate-limits by device, and never accepts tokens or arbitrary provider responses.

## Steps (one pull request each)

1. **Shared history and calculations.** Add the tables, validation, reset/window identity, staleness, deltas,
   projection rules, and provider-neutral interfaces in `core/usage_monitor/`. Tests cover unknown values,
   separate windows, resets, shared-pool labels, stale data, and projections that correctly decline to guess.
2. **Assistant dashboard and manual entry.** Add the phone page, Codex cards, history, explicit source/freshness
   labels, warning settings, and a manual snapshot form. Tests cover authentication, validation, rendering, and
   ownership. This is the first useful release even if OpenAI never adds automation.
3. **Warnings.** Post idempotent notifications at enabled 50/25/10 crossings, once per period window, and clear
   the crossing state on a verified reset. Tests cover skipped thresholds, repeated reports, reset boundaries,
   stale snapshots, and disabled warnings.
4. **PC reporting helper.** Add the interactive local helper, token setup instructions, and normalized ingestion
   endpoint. The helper sends no authentication material except Dieter's own device token and logs no reported
   balances. Tests fake input and transport. Because its filename is not `scripts/codex_*` and it does not run
   builds, this is not a build-system change.
5. **Documented automatic adapters, when available.** Add an adapter only after OpenAI publishes a supported
   non-interactive interface. Keep manual reporting as fallback and show adapter failures as unavailable rather
   than silently reusing old data.

## Boundaries

- No ChatGPT or Codex session token ever reaches Dieter.
- No scraping private endpoints, browser automation, local database reverse-engineering, or parsing undocumented
  Codex files.
- No inference call is used for collection, parsing, projection, or warnings.
- Dieter never buys credits, enables automatic reload, redeems a reset, or changes an account limit.
- The dashboard describes the OpenAI pool exactly as the source does; it does not assume ordinary ChatGPT limits
  are part of the same pool, and it does not call shared usage “Codex usage.”
- Future Claude support is another provider adapter and UI section, not another storage system.

## Definition of done

Curtis can enter a supported OpenAI usage reading from his phone or PC, see distinct verified windows and credits
with freshness, view defensible recent consumption and exhaustion estimates, and receive each configured warning
once. Unsupported automation is plainly deferred, and a provider outage or missed report can never masquerade as
a current zero balance.
