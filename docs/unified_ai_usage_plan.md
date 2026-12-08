# Unified AI usage dashboard

Studio #105 (Dec 8, 2026): extend the OpenAI usage monitor from Studio #104 into one trustworthy place for
Claude, ChatGPT/Codex, and eventually Gemini. The page must keep unlike limits and spending separate, say when a
value is unsupported, and remain useful when the only supported collection method is a manual reading.

## Intake

This is **part of something Assistant already does**. Keep the page and reporting forms in `apps/assistant/`, and
extend the provider-neutral history and calculations in `core/usage_monitor/`. Another app can use the same data
through `UsageMonitor.current()`, `history()`, and `record_snapshot()` without importing Assistant.

It fits Dieter's mission because it helps him keep AI-assisted work moving while Dieter, rather than one provider,
owns the history. It does not change provider settings, buy credits, combine unrelated allowances, or depend on an
AI model to interpret account data.

## The distinction the page preserves

A reading has four independent labels:

- **provider**: `anthropic`, `openai`, and later `google`;
- **product**: for example Claude chat, Claude Code, ChatGPT, Codex, or a provider-described shared agent pool;
- **kind**: included allowance, purchased credits, or API spend;
- **period**: the provider's named rolling, daily, weekly, or monthly window.

The provider's own wording is stored as `product_pool`; Dieter does not infer that two products draw from one pool.
When a provider explicitly reports a shared pool, the card says so and may list the products the source names.
ChatGPT is never relabelled as Codex, Claude chat is never relabelled as Claude Code, and API billing is never added
to a subscription allowance or purchased-credit balance.

## What he sees

`/apps/assistant/usage` remains one phone-sized page. It gains:

1. A compact summary at the top: each provider's tightest current allowance, purchased-credit status, freshness,
   and warnings. Missing data reads `Not reported` or `Not supported`, never `0`.
2. One section each for **Claude** and **OpenAI**, using the same card component. Within a provider, separate cards
   show each reported product/pool and period. API spending, when configured later, is a separate subsection with
   currency and billing period.
3. A provider-specific `Add reading` form. Choosing the provider reveals only the products and fields relevant to
   that source. The existing OpenAI history remains intact.
4. Recent history and warning controls grouped by provider and product/pool. Each card names its source, observation
   time, freshness, and unavailable reason.
5. A quiet **Gemini — not connected** row. It proves a third provider fits the structure without pretending Dieter
   can collect a value today.

The first visual change reuses the existing Assistant layout, cards, pills, progress bars, and form controls. It
does not introduce a new navigation tile or a second usage page.

## Collection and support rules

Each collector declares its capabilities instead of the template assuming every provider supplies every field.
A capability says which products, kinds, periods, reset times, balances, and spend values the source can report.
The page renders unsupported fields explicitly and does not ask for them in the form.

Collection order is:

1. a documented provider interface that Dieter can call without copying a browser session;
2. a documented local command or local file, read by an opt-in PC helper and normalized before upload;
3. a manual snapshot copied from the provider's supported usage or billing screen.

A collector failure records an attempt and reason but does not turn an old value into a current one. Browser
scraping, private endpoints, authentication-file reverse engineering, and copying provider session tokens remain
out of scope. Before implementing an automatic collector, its pull request must link the provider documentation
and tests must use recorded normalized fixtures, not a live account.

Initial support is deliberately conservative:

| Provider/product | Subscription allowance | Purchased credits | API spend | First collection path |
| --- | --- | --- | --- | --- |
| OpenAI shared agent pool / Codex | Existing supported fields | Existing supported field | Not connected | Existing manual web or PC helper |
| ChatGPT | Only when its screen reports a distinct value | Only when explicitly distinct | Not connected | Manual snapshot |
| Claude chat | Values and resets shown by Anthropic | Mark unsupported if absent | Separate, not connected | Manual snapshot |
| Claude Code | Only when Anthropic identifies it separately | Mark unsupported if absent | Separate, not connected | Manual snapshot or documented local collector |
| Gemini | Not connected | Not connected | Not connected | Future adapter |

## Shared model changes

Extend the additive `core/usage_monitor` schema rather than replacing Studio #104's snapshots:

- add normalized `product` and `usage_kind` fields with defaults derived from old OpenAI rows;
- retain `product_pool` as the provider's display label and comparison boundary;
- allow named period kinds while validating them against the selected collector capability;
- add provider capability metadata in code, including explicit unsupported fields and freshness limits;
- keep currency amounts, provider credits, percentages, and timestamps in distinct typed columns;
- key warning settings and sent warnings by provider, product/pool, period, and window identity;
- expose a provider summary that selects the most constrained fresh allowance without combining values.

Old OpenAI records continue to render and warn without a migration command. Tables and columns are created on first
use, after the live database has been restored, and writes continue through `db._commit()`.

## Steps (one pull request each)

1. **Provider/product model and compatibility.** Add the normalized dimensions, capability registry, provider
   summary, and compatibility defaults for existing OpenAI snapshots. Test old rows, distinct products, unrelated
   spending, unsupported values, and warning identities.
2. **Unified page.** Refactor the existing page into the summary plus Claude, OpenAI, and future-Gemini sections;
   add provider-aware manual entry and grouped history/settings. Test mobile content, ownership, validation, and
   that missing values never render as zero.
3. **Claude manual reporting.** Add Claude-specific choices and PC-helper prompts based only on fields Anthropic's
   supported screens expose. Keep Claude chat and Claude Code separate unless the source calls the pool shared.
4. **Supported collectors.** Research and add any documented, non-interactive Anthropic or OpenAI collector one at
   a time. Each adapter keeps manual entry as fallback and reports failures as stale/unavailable.
5. **Gemini adapter.** Add Google only when a supported source and useful metric are identified; the data model and
   page need no redesign.

## Collector research (Dec 8, 2026)

No supported non-interactive collector currently exposes a personal Claude/Claude Code or ChatGPT/Codex
subscription's remaining allowance and reset time. Keep those readings manual; do not scrape the providers' web
pages, reuse browser sessions, read authentication files, or reinterpret an interactive `/status` display as a
machine interface.

Both providers document organization-level API usage and cost interfaces, but those report API consumption rather
than personal subscription allowance:

- Anthropic's [Usage and Cost Analytics API](https://platform.claude.com/docs/en/manage-claude/usage-cost-analytics-api)
  requires an organization analytics/admin credential. Its cost figures belong to the separate `api_spend` kind.
- OpenAI's [organization usage API](https://developers.openai.com/api/reference/python/resources/admin/subresources/organization/subresources/usage)
  likewise requires an organization admin key and reports API use, not ChatGPT/Codex subscription allowance.
- OpenAI documents that the remaining combined ChatGPT/Codex allowance is shown in Settings > Usage
  ([usage-limits help](https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-usage-limits));
  it does not document a programmatic personal-account endpoint for that value.

An API-spend adapter should be added only when an organization credential is deliberately connected. It must stay
separate from subscription and purchased-credit cards. Until then, the existing manual source is the supported
fallback and the API cards remain `Not connected` rather than zero.

## Checks for every phase

- Existing Studio #104 OpenAI snapshots, warnings, helper payloads, and routes keep working.
- Every number displays provider, product/pool, kind, period, source, observed time, and freshness.
- No calculation crosses provider, product/pool, kind, currency/unit, billing period, or reset-window boundaries.
- Unknown, unsupported, unavailable, and stale remain different states.
- Provider data belongs to the signed-in Dieter user and ingestion remains authenticated and rate-limited.

## Definition of done

Curtis has one mobile page with honest Claude and OpenAI sections, clearly separate ChatGPT/Codex and Claude
chat/Claude Code readings wherever their sources distinguish them, separate subscription/credit/API figures,
reset and freshness information, and warnings for supported allowances. Unsupported metrics are labelled rather
than guessed, the current OpenAI monitor still works, and Gemini can be added as another capability and adapter
without changing the storage model or page structure.

## Automatic local collectors (Studio #112, Dec 8, 2026)

Path 2 above (a documented local file read by the opt-in PC helper) now has two collectors in
`scripts/collect_ai_usage.py`. Both post through the existing device-token ingestion and keep manual entry as the
fallback; each reading's source shows on the page (`codex_session_log`, `claude_statusline`, or manual) with its age.

- **Codex**: `python scripts/collect_ai_usage.py --codex` reads the newest `payload.rate_limits` sample Codex wrote
  to `~/.codex/sessions/**/rollout-*.jsonl` (primary ≈ 5 hours, secondary = weekly, optional credits) and posts
  used% as remaining%. Schedule it about every 15 minutes (Task Scheduler). It sends a sample only once.
  It never opens `auth.json` or calls a ChatGPT endpoint.
- **Claude Code**: set the status line command to `python scripts/collect_ai_usage.py --claude-statusline`. Claude
  Code passes JSON on stdin; when it includes `rate_limits.five_hour` / `seven_day` (`used_percentage`,
  `resets_at`) they are posted at most every 2 minutes. Field names are read from Claude Code's documented status
  line input; if an installed version differs, the script prints plain "Claude" and posts nothing.
- Cloud builds (claude-code-action) are not covered: no documented output exposes plan usage there.
- The Codex worker (`scripts/codex_build_worker.py`) runs `collect_ai_usage.py --codex` from its clone after each
  build and about every 15 minutes while idle, so no separate schedule is needed where the worker runs. The log
  says only `usage: ok`, `skipped` or `failed`.
