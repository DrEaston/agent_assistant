# Reflect on a run in Ask Deeter (Studio #515)

A runner opens Reflect, describes the run in their own words and adds detail later.
The selected run keeps both notes even during the sync settling window, without a
required effort score or an activity summary in the reply.

## Decision before implementation

Studio #515 approved immediate saving on Send for the selected run only.

[Ask Deeter #355](ask_deeter_conversation_plan.md) requires a visible preview for
actions. [Subscription conversations #349](subscription_conversation_plan.md)
reserves action-taking for a separate decision. Keeping the companion tool-free
alone does not authorize the server to act on its output.

Recommend treating the visible Reflect prompt plus Send as permission to save
that message to that one run. Show which run and that Send saves before entry.
The alternative is to preview the note and require Save each time. Keep previews
for all other changes in either case. Record the owner's Studio answer before
implementing. No change to Studio conversations, provider eligibility or spending.

## 1. Bind the note to one run (run_target)

- In api.py and Trainer resolve reflection_workout_id on both overview and detail
  before ChatSetup.where discards the query. Validate a single positive ID against
  the signed-in athlete's live runs and any detail path. Carry the binding across
  follow-ups in server-owned thread state. Reject conflicts, deleted copies, stale
  or foreign IDs at save time. Never fall back to latest or expose raw query text.
- Pass only an opaque target to the model. Resolve the external run ID and local
  day server-side. save_run_reflection currently expands even a specific ID to
  its whole session. Add a single-workout save path for Reflect, preserving
  grouped session logging elsewhere. Dismiss only a matching open prompt.
  No open check-in is required. Filter replaced rows in get_trainer_weekly_run_summaries
  with COALESCE(strava_deleted_at, '') = ''.
- In ShoeStore.save and the connector preserve omitted effort, support explicit
  clear_feel and a cleared form selection, and accept notes alone. Keep pain
  severity in the note. Require explicit overall effort evidence for feel.
  Append follow-ups from stored text once per submission, protecting concurrent
  edits and retries. Test two nearby runs, a newer sync, missing check-in, tenant
  isolation, clearing, follow-ups and weekly totals in temporary databases.

## 2. Route and authorize chat (chat_policy)

- Resolve identity and route on the server before warming or invoking a model.
  Use the verified subscription for owner Trainer and subscription-selected dock
  turns. Skip metered warm-up. Preserve Trainer and Kitchen pilot handlers and
  IncludedProvider checks for other accounts, including consent, quotas and
  budget. Verify every route with spies on warm, model and tool calls.
- In core/connector/chat.py supply answer with a model_call adapter using
  core/chat/routes.py subscription_turn. Bound turns, time, input, history,
  schemas and results. Preserve paired worker and model eligibility. Keep the
  companion isolated with plain text only. Accept exactly one JSON object
  containing reply alone or tool and args. Reject extra or duplicate keys,
  wrong types, unknown names, oversized data and invalid arguments.
- Before dispatch recheck user, app, target, consent, schema, allowed fields
  and action authorization independently of model output. Default deny. Bind
  any preview approval to the exact action and current user. A reflection never
  authorizes injury, recovery or shoe edits. Other apps can register a bounded
  schema and server authorization check with this same adapter.
- Offline, busy, timeout or invalid output must never trigger paid inference.
  Offer the After the run form if unavailable. Confirm saves from committed
  results only, including when a subsequent model call fails. Preserve backup.
  Test spoofed context, replay, forged success and unauthorized proposals.
- Switch over in one release. Remove reflection and shoe regex branches and
  their unused parsers, prompts and load helpers from api.py. Replace old form
  expectations with end-to-end action tests for both entry links, voice text,
  follow-ups, explicit effort and shoe logging. Assert no raw load output.

## 3. Check Kiwi and the rollout (kiwi_checks)

- Add invented two-turn cases to the offline read router and a separate Trainer
  proposal benchmark. Expect no read lookup on either turn, one authorized
  note per turn on the same target, both details retained and no inferred effort.
  Include ambiguous targets, explicit corrections and cross-user denials.
- Keep exact source turns in authorized private storage only. Use the private
  example for offline regression and a separately tracked training example
  under existing capture permissions. Never count training overlap as unseen
  accuracy. No raw text in logs, public fixtures or CI. No training job or
  production Kiwi switch. A later Kiwi adapter must pass the same policy tests.
- Run focused tests, design rules, public file checks and the full parallel
  suite for shared core changes. Preserve existing review and rollout gates.
  After deploy check both entry points, saved state and recent errors without
  modifying real workout history. Record unavailable signed-in or private checks.
