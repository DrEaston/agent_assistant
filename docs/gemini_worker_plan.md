# Gemini / Antigravity build worker: feasibility and plan (Studio #208)

Studio #208 restores #166 as its own piece of work: can Dieter add an independent build worker that runs on
Google's Antigravity CLI (`agy`) with the Google AI Pro plan Curtis already pays for, at no extra cost? This is a
separate lane. It is **not** part of staged model routing (#173), which stays as it is.

This document is the feasibility half. Activation needs his laptop and his own sign-in, so it waits for his answer
(below) and a session on that PC.

## What changed since #166 (checked December 13, 2026)

- **Gemini CLI is no longer an option for AI Pro.** Google's developer blog (May 19, 2026) said Gemini CLI and the
  Gemini Code Assist extensions stop serving Google AI Pro and Ultra on June 18, 2026, and moved those users to
  Antigravity CLI. Gemini CLI only continues with paid API keys, which this report rules out.
- **Antigravity CLI has a supported headless mode.** Google's Antigravity FAQ says running the *unmodified*
  Antigravity CLI headless (`agy -p`) is permitted, including when another harness calls it as a tool or subagent.
- **What the FAQ forbids:** using Antigravity entitlements or credentials (such as OAuth tokens) directly inside
  other software, and repurposing the Antigravity harness as a raw model proxy for an outside agent loop. Breaking
  these can suspend Antigravity access (with an appeal path).
- **Quota:** headless runs draw on the same Google AI Pro quota and rate limits as interactive use. The FAQ gives no
  numbers; Google's plans page is the source. A Google forum staff reply (October 8, 2026) said the same about
  quota; Dieter would run one build at a time to stay well inside it.
- **History of mixed answers.** In October, forum replies disagreed about whether a local orchestrator may launch
  `agy`; one staff reply said third-party coding agents wrapping `agy` under a consumer login were not supported.
  Google then revised its terms and FAQ (reported December 1, 2026) to the position above. The FAQ is the current
  source; the forum threads are history.

## Feasibility verdict

**Feasible within Google's current terms, if the worker hands `agy` a whole build and lets it work.** Dieter's PC
worker would start the official, unmodified `agy` binary in headless mode inside the build's own worktree, the same
way `scripts/codex_build_worker.py` starts `codex exec`. `agy` does the build itself (reads the repository, edits,
runs tests, pushes). Dieter never reads or stores Google tokens, never sends single model prompts through `agy` as if
it were an API, and never shares the sign-in with anyone else.

Not yet verified (needs his laptop): the installed `agy` version's exact headless flags, whether it runs a full
build without stopping for approval, how it reports usage, and whether overage charges can be switched off for
this account. Until those are checked on the PC, the lane stays off.

## How it would fit what exists

Nothing here changes Claude Code, Codex or Claude Duet:

- **Runner:** a `gemini` runner in the existing PC worker, chosen per slot, with its own worker id
  (`gemini/<computer>`) so leases, heartbeats and claims stay separate (#149, #154, #159).
- **One slot, off by default.** An opt-in switch on Now, like the Codex slots switch (#191). Sequential only.
- **Same safety net:** file claims and area locks (#111, #195), approval gates (#139, #156), the build prompt
  (`docs/build_prompt.md`) and automerge rules apply unchanged. The worker never touches deploy, undo or automerge
  workflows.
- **Telemetry:** usage readings under provider `google` (the Gemini row already reserved in
  `core/usage_monitor/capabilities.py`), runner `antigravity_local`, with "unknown" where `agy` reports nothing.
- **Stop rule:** if `agy` reports a quota or rate limit, the lane stops for the day and the build goes back to the
  queue; it never retries into overage.

## Phases

1. **Feasibility (this document).** Done.
2. **PC probe** (a session on his laptop, after his yes). Install the official Antigravity CLI, sign in once
   interactively (his step), confirm in the account's settings that overage or AI-credit spending is off, then run
   one tiny headless task in a scratch folder (for example, "reply with OK") and record: version, the headless
   flags it accepts, whether it ran without asking for approval, exit code, and any usage it reports. Nothing goes
   into Dieter's repository from this run.
3. **Worker lane.** Add the `gemini` runner to the PC worker and Studio's reservation, with tests: separate worker
   identity, lease renewal, a stopped build releasing its claim, quota stop, and nothing running while the switch
   is off. Build it from what phase 2 recorded, not from guesses.
4. **Trial and activation.** Turn the switch on for one small, low-risk report; check the pull request, tests and
   telemetry; then leave it on (or off) as he chooses.

## Decision for Curtis

One decision before phase 2: whether to sign the Antigravity CLI in with his Google AI Pro account on the laptop
and let an opt-in, one-slot Dieter lane use that quota. It costs nothing extra as long as overages stay off; the
risk is that Google changes its terms again, and a breach of them can suspend Antigravity access. If he says no,
#208 closes as "feasible but not activated".

## Sources

- Google Developers Blog, "An important update: Transitioning Gemini CLI to Antigravity CLI" (May 19, 2026):
  https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/
- Google, "Gemini Code Assist consumer accounts" deprecation:
  https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals
- Antigravity FAQ: https://antigravity.google/docs/faq
- The New Stack, "Google Antigravity orchestration terms" (December 1, 2026):
  https://thenewstack.io/google-antigravity-orchestration-terms/
- Google AI Developers Forum staff reply on automating `agy` (October 8, 2026):
  https://discuss.ai.google.dev/t/is-google-ai-pro-antigravity-cli-automation-with-codex-permitted/187241
