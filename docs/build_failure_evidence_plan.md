# Actionable build failure evidence

Studio report #276, planned Dec 17, 2026. This is build-system work: it improves the existing build record and
lifecycle instead of adding another pipeline, logger, poller, or paid service. It follows the repository rule that
GitHub is the source of truth for pull-request state while Dieter remains the source of truth for what happened to
each build attempt.

## Outcome

Every newly terminated attempt has a durable, queryable termination record containing:

- a normalized reason and the time Dieter observed it, using `unknown` when available evidence cannot identify it;
- the actual runner, machine/slot when reported, phase, start/end time and duration;
- the last meaningful progress line already accepted by Dieter;
- bounded diagnostic fields that are safe to retain: exit code, exception class, and a sanitized final stderr
  excerpt when the terminating component actually has them;
- a recovery disposition: retry scheduled, waiting on a dependency or claim, or intervention required.

The attempt outcome is immutable evidence. GitHub reconciliation updates the linked pull request's independently
stored state, merge commit and check time; it never turns a failed attempt into a successful one. Thus build 871 can
remain failed while its linked PR #626 is shown as merged, and a later dependency-blocked retry can be distinguished
from build 837's earlier unknown failure. The recovery picker uses the reconciled result to avoid repeating work
that has already merged.

## Boundaries

- Reuse the current build row, lease/heartbeat timestamps, progress stream, runner identity, claims, GitHub PR
  fields and incident deduplication. Do not create a competing scheduler or incident system.
- Studio #275 owns truthful execution bars and slot presentation. This work supplies structured termination data
  and consumes its actual slot attribution after that change lands; it does not redraw timeline occupancy.
- Studio #267 owns trusted builder provenance, and Studio #274 owns area-lock normalization. Their data may be
  displayed beside a failure but is not reimplemented here.
- Existing historical records are not guessed from elapsed time or generic prose. A narrow reconciliation may
  attach authoritative current PR state and mark the failure reason `unknown`; it must not invent a timeout.
- No raw prompts, transcripts, full logs, environment values, credentials, URLs with query strings, or arbitrary
  exception messages are retained.

## Data contract

Add additive columns to `dieter_chat_builds`, made on first use with the existing schema:

- `failure_reason`: one of `worker_timeout`, `lease_released`, `lost_heartbeat`, `hard_ceiling`, `provider_quota`,
  `nonzero_exit`, `tests_or_ci`, `dependency_blocked`, `claim_blocked`, `cancelled`, `connector_or_network`, or
  `unknown`;
- `failure_observed_at`, `failure_phase`, `failure_exit_code`, `failure_exception_type`, and
  `failure_evidence_excerpt`;
- `recovery_disposition`: `retry_scheduled`, `waiting_dependency`, `waiting_claim`, `intervention_required`,
  `completed_elsewhere`, or `none`;
- `started_at` and `finished_at` when the lifecycle does not already provide an unambiguous boundary.

Reason is about why this attempt terminated, not why later work waited. `outcome` continues to describe the
attempt's business result, while `status` remains its lifecycle state. A single shared finalizer writes termination
fields once using an atomic conditional update. Later reconciliation may update only GitHub fields and recovery
disposition. Duration is derived from the stored boundaries, not inferred from progress frequency.

Use a small typed failure payload at runner boundaries. The Claude workflow and Codex worker map only evidence they
directly observe: a subprocess timeout is `worker_timeout`, the existing 90-minute ceiling is `hard_ceiling`, an
expired owned lease is `lease_released` or `lost_heartbeat` according to the predicate that fired, and a known exit
status is `nonzero_exit` unless a narrower tested classifier identifies quota, CI/test, or connector/network failure.
Dependency and claim blockage are non-failure waiting outcomes when detected before execution; if they terminate an
already-running attempt, they retain their specific reason and waiting disposition. Unmatched evidence is
explicitly `unknown`.

## Safe evidence

One shared sanitizer, used before persistence and again before API serialization, accepts only:

- integer exit codes in a bounded range;
- an exception class name matching a conservative identifier pattern;
- phase names from a fixed allowlist;
- at most 500 characters from the final stderr excerpt after removing control characters, credentials and common
  secret/token, authorization-header, signed-URL and environment-assignment patterns.

The runner sends no excerpt when it cannot prove the text came from stderr. Sanitization failure drops the excerpt
and keeps the normalized reason; it never blocks finalization. Tests use synthetic secrets and assert they are
absent from the database, API and rendered page.

## Reconciliation and recovery

Extend the existing GitHub reconciliation path, without new polling. On the same events that already check a linked
PR, record `open`, `merged`, or `closed`, merge SHA and checked time. A merged PR changes the recovery disposition to
`completed_elsewhere` and suppresses retry of the completed report step, while preserving the failed attempt and its
diagnostics. A closed-unmerged or still-open PR follows existing recovery rules.

For old generic failures, run a bounded, idempotent backfill through the existing scheduled queue pass: set missing
reasons to `unknown`, preserve all original status/outcome/text/timestamps, and reconcile only explicitly linked PRs
through GitHub. Builds 871 and 837 become regression fixtures: 871 shows failed + unknown alongside merged PR #626;
837 remains its own unknown failure, while retry 879 is separately dependency-blocked. No historical notification is
emitted by the backfill.

Retries and incidents use a stable key of build id plus normalized reason. A transition can update one existing
incident, but repeated sweeps create no duplicate and send no new notification unless the existing incident policy
says Curtis must act. Recovery state is returned by the existing build detail/agent audit response so an agent can
decide whether to resume, wait, or stop.

## Delivery phases

1. **Capture contract (`capture`).** After #275 lands, add the schema, reason vocabulary, sanitizer, atomic
   finalizer and runner payload. Wire every existing termination path, including lease release, heartbeat loss,
   ceiling, cancellation and unknown fallback. This phase changes capture only, not scheduling policy.
2. **Outcome reconciliation (`reconcile`).** Reconcile authoritative linked PR state independently, add the bounded
   historical backfill, set recovery disposition, deduplicate incidents, and prevent a merged result from being
   rebuilt. Cover the 871/837/879 scenarios with synthetic records.
3. **Readback (`readback`).** Expose structured fields through existing build detail and connector/audit reads, and
   show concise reason, evidence availability, PR state and recovery status in the existing Studio build detail.
   Coordinate labels and slot display with #275 rather than adding another timeline.
4. **Live verification (`verify`).** Exercise synthetic timeout, unknown, blocked and nonzero-exit attempts on the
   live system; verify database/API/UI agreement, merged-PR suppression, incident deduplication and secret redaction.
   Record what could not safely be forced live and mark #276 done only after this readback.

The phases may share one implementation pull request when no collision or hard run cap intervenes. `capture` must
follow the open #275 change because both touch `core/chat/builds.py`; planning can merge independently now.

## Tests and acceptance checks

- a table-driven regression test covers every normalized reason and the explicit unknown fallback;
- every finalization path records observed time, real runner/slot, phase, duration and last meaningful progress;
- timeout is classified only from an observed timeout signal, never duration alone;
- simultaneous finalizers preserve the first terminal evidence, while reconciliation can still refresh PR fields;
- sanitizer tests prove synthetic credentials, bearer tokens, signed URLs, prompts and overlong stderr cannot leak;
- failed + merged, failed + open, failed + closed-unmerged, dependency-blocked retry and missing-PR cases preserve
  attempt truth and choose the expected recovery disposition;
- repeated reconciliation/backfill/incident passes are idempotent and cause no duplicate retry or notification;
- agent audit and Studio detail return the same structured facts, with unknown displayed honestly;
- `test_studio_276_...` regression coverage and `tests/studio_reports/276.json` are added with the implementation,
  and the full unit suite passes before each implementation merge.

## Decisions recorded

Use a fixed, small reason vocabulary plus bounded sanitized evidence; do not store arbitrary logs. Keep attempt
outcome and GitHub PR outcome independent. Backfill only what authoritative evidence proves and label everything
else unknown. Reuse existing lifecycle, reconciliation, incident and notification mechanisms, so this adds no paid
logging resource, background poller or noisy alert stream.
