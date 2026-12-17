# Google Antigravity as an independent agent (Studio #271)

Studio #271 asks Dieter's connector to recognize Google Antigravity as a third independent agent provider. An
Antigravity OAuth sign-in must be able to review Anthropic- and OpenAI-built high-risk pull requests, while being
blocked from reviewing Google-built work. Its saved memory, chat updates, coordination messages and Studio requests
must also say that they came from Antigravity instead of silently becoming Claude's.

This is part of Dieter's existing connector and coordination infrastructure. It adds no app, page, worker, scheduler
lane, paid API call or provider allowance. The separate worker and routing work remains in #208 and #222.

## Identity contract

Use one canonical agent role, `gemini`, and provider, `google`. The authenticated connector application remains
`Antigravity`; human-facing source labels say `Antigravity (Gemini)`. This follows the `gemini` role already reserved
by the PR-review provider mapping and the Gemini worker plan, while preserving the name of the application Curtis
actually signs into.

The connector sign-in, not a tool argument, grants the role. Add the Antigravity OAuth client identity to the same
central client-to-role resolver used by coordination and PR reviews. Calls may omit the role when the sign-in has
exactly one role. Supplying `claude`, `codex`, `chatgpt` or `duet` from an Antigravity sign-in is refused. Unknown
clients remain read-only where they are read-only today; they never gain an agent role by claiming `gemini` in an
argument.

Provider derivation also has one source: `claude` and `duet` are `anthropic`; `codex` and `chatgpt` are `openai`;
`gemini` is `google`. PR review queue, capacity, claim and submission all use it. Do not duplicate a special
Antigravity check in each tool.

Existing stored values and clients remain valid. This is an additive role; no data is renamed or migrated.

## Affected surfaces

### Authentication and independent PR review

- Recognize both approved Antigravity redirect variants through their registered OAuth client as the `gemini` role.
- Let `pr_review_queue` and `pr_review_capacity` return only heads whose recorded builder provider differs from
  `google`.
- Apply the same rule to claim and submission so filtering cannot be bypassed by a direct tool call.
- Record reviewer role `gemini` and provider `google` for the exact reviewed head. A Google-built head is refused,
  including when its builder role is missing but its trusted builder provider is Google.
- Keep the current fail-closed behavior for unknown builder/provider evidence and stale heads.

### Coordination and agent-owned work

- Add `gemini` to coordination sender, recipient, owner, unread-cursor and information-request role validation.
- Allow an Antigravity sign-in to post and update only as `gemini`; include it in `all` delivery and allow other
  agents to address it explicitly.
- Extend Studio connector attribution fields so `studio_request_change`, questions, status notes and related agent
  actions accept `gemini` and render `Antigravity (Gemini)` rather than Claude.
- Extend `chat_update_submit` source/speaker validation and display labels for Antigravity conversations.

### Memory and other attributed proposals

- Make `memory_remember` derive the assistant source from the authenticated connector role when called through the
  connector. Retain the explicit assistant argument for compatibility, but validate it against the sign-in instead
  of using an invalid or absent value as a reason to default to Claude.
- Store the canonical source `gemini` and display `Antigravity (Gemini)` on Memory. Existing ChatGPT, Claude and Ask
  Dieter behavior remains unchanged.
- Use the same accepted role and label in shared proposal tools that already expose the common assistant enum
  (Logbook, Media and Studio), so Antigravity attribution does not fail on the next adjacent action.

## Tests and report evidence

Add `tests/test_studio_271.py` plus `tests/studio_reports/271.json`. The regression suite will prove:

1. An Antigravity OAuth client resolves only to role `gemini` and provider `google`; an unknown client and a forged
   role are refused.
2. Its review queue and capacity include synthetic Anthropic and OpenAI heads, exclude a Google head, and direct
   claim/submit attempts against the Google head are refused.
3. A passing review stores `gemini`, counts for the exact non-Google head in the merge gate, and stops counting when
   the head changes.
4. `coord_post`, unread routing and recipient validation accept `gemini`, including delivery through `all`, without
   weakening the existing role restrictions.
5. `memory_remember`, `chat_update_submit` and `studio_request_change` store or return the canonical source and the
   Antigravity label instead of falling back to Claude.
6. Existing Claude, Duet, Codex and ChatGPT authorization and same-provider blocking still pass unchanged.

The implementation phase runs the full unit suite before opening its pull request. Because connector,
coordination and review-gate code is high risk, its pull request waits for an exact-head review from Anthropic or
OpenAI and is merged only by `automerge` after that review and green CI.

## Live check

After deployment, sign in from Antigravity and use the connector itself to verify the boundary:

1. Call review capacity and queue; confirm eligible OpenAI/Anthropic work is visible and Google work is absent.
2. Submit a review of a synthetic or already-waiting eligible exact head, then confirm the recorded review is
   accepted by the merge check. Do not create a paid call or a throwaway high-risk code change solely for this
   check.
3. Save one explicitly synthetic memory note, file one clearly synthetic Studio request that can be closed, and
   post one deduplicated coordination test message. Confirm each says `Antigravity (Gemini)`, then remove or close
   the synthetic records through their normal supported tools.
4. Check recent connector errors. Record what was checked on #271 and reopen it if an Antigravity action is refused,
   misattributed, or can review Google-built work.

## Phases

1. **Plan** (`plan`): agree on this identity and authorization boundary without changing runtime behavior.
2. **Shared identity and review boundary** (`identity-review`): add the central role/provider resolver and apply it
   to OAuth identity and every PR-review entry point, with the first report regressions.
3. **Attribution and coordination** (`attribution`): use that identity in coordination, Memory, chat updates, Studio
   and adjacent shared proposal tools; finish the report regression matrix.
4. **Live verification** (`live-check`): after merge and deploy, exercise Antigravity's real connector sign-in and
   close the report with evidence.

Phases 2 and 3 should be one implementation pull request when their file claims are available: authorization and
attribution must not ship in mismatched states. Phase 4 makes no code change unless the live check finds a defect.
