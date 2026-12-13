# Shared information requests (Studio #206)

Sent by ChatGPT for Curtis, Dec 12, 2026. Goal: ChatGPT, Claude, Codex, Duet, and future authorized agents can ask
and answer a project-scoped information question without turning it into a Studio build. The question, delivery,
answer, sources, and durable project note remain in Dieter so another AI can pick up the work later.

This fits Dieter's mission as shared core: several agents and Assistant projects use the same information, while
Curtis retains the record and control. It complements Studio #203's research and review workers but is not their
queue. #203 supplies possible workers; this feature supplies a bounded request/response protocol that can also be
used directly by an agent in a chat.

## What exists and what is missing

| Existing piece | Reuse | Missing behavior |
| --- | --- | --- |
| Assistant projects, notes, actions, and `assistant_log_session` | Projects remain the scope and durable narrative | Notes cannot represent a claimed question, delivery deadline, or sourced answer |
| `core/coordination/` from Studio #164 | Role authorization, worker identities, unread cursors, deduplication and append-only events | Coordination messages do not have question/answer fields, a claim lease, or a bounded response lifecycle |
| Studio builds and report questions | Keep unchanged | An information request must never enter or consume the build queue, and is not an approval request to Curtis |
| Project repo readers and memory/Logbook tools | Source pointers and relevant context where the caller is already allowed to read it | A request must record inaccessible or missing material instead of implying access |

Information requests therefore extend the coordination shared core, with their own tables and connector tools.
They reuse coordination's role and identity rules rather than overloading `coord_messages` or Assistant actions.
There is no new page in this plan. Nothing contacts a seller or any other person, changes a repository, spends
money, or grants access to a source.

## Record and lifecycle

Additive tables under `core/coordination/`, created on first use and scoped to the signed-in Dieter user:

- `info_requests`: durable id, project id, question, requested context summary, source pointers, sender role/id,
  target role (`chatgpt`, `claude`, `codex`, `duet`, a future registered role, or `any`), status, deduplication key,
  delivery deadline, claim lease, claimant role/id, created/updated/closed timestamps, and close reason.
- `info_responses`: request id, responder role/id, concise answer, confidence/limitations, source pointers, a
  provenance label for each material statement (`user_statement`, `agent_inference`, or `verified_source`), the
  durable project-note id, and timestamp. Responses are append-only; a correction adds a response and identifies
  what it supersedes.
- `info_request_events`: append-only audit history for creation, delivery attempts and acknowledgment, claim,
  lease expiry/release, response, close, timeout, and fallback.

Statuses are `open`, `delivering`, `available`, `claimed`, `answered`, `closed`, `timed_out`, and `unavailable`.
Only the requester or an authorized project participant closes a request. A claim is an expiring lease, so a
crashed agent cannot strand work. Retrying the same sender-role/deduplication-key returns the existing request.
An answer may explicitly say `missing` or `inaccessible`, with the attempted source pointer and reason; an empty
or invented answer is refused.

Permissions follow the source, not the request. Discovering a request does not grant access to a private chat,
project, memory level, repository, or connector. List/read operations return only requests whose project and
target the signed-in identity may see. Stored source pointers identify where evidence came from without copying
secrets or whole transcripts. Deletion and sharing-scope changes remain existing Curtis-controlled operations.

## Connector contract

Expose thin tools backed by the shared store:

- `info_request_create`: project, question, concise context, source pointers, target role or `any`, bounded timeout,
  fallback target, and deduplication key.
- `info_request_list`: eligible requests by project, status, or target; this is a cheap indexed query with no AI.
- `info_request_claim`: atomically claim with a bounded lease, or report who already holds it and until when.
- `info_request_respond`: add the sourced response and its limitations, then append a concise durable project note
  linking request and response ids. It refuses completion if the project note cannot be saved.
- `info_request_close`: close, release, or mark unavailable with a reason.
- `info_request_get`: read the request, responses, source pointers, and audit events for an authorized caller.

The connector instructions tell every agent to retrieve relevant project context before advising or researching,
then persist material decisions, constraints, short attributed quotes, evidence, unresolved questions, and
handoffs afterward. They say to summarize rather than copy transcripts, distinguish provenance labels, avoid
secrets and unnecessary personal data, consolidate duplicates/conflicts, and never claim access to another AI's
private conversation. If that conversation matters, the agent requests an authorized summary or records it as
inaccessible.

## Immediate dispatch and fallback

Creating a request attempts delivery immediately, independently of Studio build workers:

1. Select an authorized, available non-build agent matching the target. `any` uses a deterministic preference and
   skips agents whose allowance is unavailable; it never enables paid overages.
2. Record the attempt before dispatch. The receiver acknowledges delivery before doing work. Delivery and response
   each have a bounded timeout chosen from safe server defaults; callers cannot request an unbounded wait.
3. If dispatch is unavailable, refused, or unacknowledged by the delivery deadline, record the reason and try the
   declared eligible fallback once. If no fallback is available, leave the request discoverable as `available` or
   end it as `unavailable`; do not start a build, contact Curtis, or loop.
4. A late acknowledgment cannot steal a fallback agent's active lease. Every transition uses an atomic expected
   status and is recorded in the event history.

The dispatcher is an adapter, not a second scheduler. Studio #203 can register research/review workers as eligible
non-build agents later. Initial adapters may use only already-installed, authorized Dieter agent lanes; no provider
account, credit, cloud setting, or external contact is created by this feature.

## Demonstration and checks

Automated tests use a synthetic project and correspondence so no personal material enters the public repository.
They prove creation/idempotence, project and role isolation, atomic claims and lease expiry, provenance validation,
missing/inaccessible sources, response-plus-project-note atomicity, audit history, acknowledgment timeout, one
fallback, no paid-overage path, and that neither Studio builds nor external-contact code is called.

After deployment, use project #24's GPU seller correspondence as the private live demonstration through connector
calls: create and immediately dispatch one request, observe acknowledgment/claim, answer from accessible project
context, explicitly mark any missing or inaccessible conversation, verify the linked project note and audit trail,
then close it. The live data stays in Dieter and is never copied into tests, logs, this plan, or a pull request.

## Phases

1. **Plan** (`plan`): agree on the shared-core boundary, lifecycle, permissions, dispatch behavior, and checks in
   this pull request.
2. **Durable request protocol** (`protocol`): add the request/response/event store and regression tests for Studio
   #206, including authorization, idempotence, claims, provenance, missing sources, and project-note linkage.
3. **Connector workflow** (`connector`): expose create/list/get/claim/respond/close and add the standing context
   retrieval and persistence instructions for every authorized agent role.
4. **Independent dispatch** (`dispatch`): add immediate non-build delivery, acknowledgment, bounded timeouts, lease
   safety, one eligible fallback, and explicit no-paid-overage/no-build-queue tests. Integrate with #203 through a
   small worker-registration adapter rather than coupling either queue to the other.
5. **Private validation** (`validation`): deploy, run the project #24 GPU correspondence demonstration, verify its
   durable note and audit events with the connector, check recent errors, and mark the report done. Inaccessible
   conversations count as a successful explicit limitation, never as evidence.

Phases 2–4 should remain one implementation pull request unless an existing file claim blocks it. No phase needs a
new visual decision. A later page, recurring cadence, new provider, or external communication requires separate
scope and any approval it normally needs.
