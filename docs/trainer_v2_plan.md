# Trainer V2: adaptive guidance (Studio #251)

Trainer V2 turns the history and plans already in Trainer into decisions an athlete can inspect and accept. It
does not diagnose, silently edit a coach's plan, or use restricted Strava activity data as AI input. Calculations
stay deterministic and versioned; AI may later explain their output but may not change their outcome.

## Shared model

The stable boundary is `apps/trainer/guidance.py`: a plan context (mode, goal, block and session intent), planned
and completed workload, stimulus-v1 development, recovery feedback, evidence provenance and permissions produce a
versioned recommendation. A recommendation contains a `maintain`, `progress`, `modify` or `review` decision,
confidence, evidence, missing-data flags, conservative alternatives and an immutable decision id. Validated measures
and provisional estimates are labelled separately. Only permitted first-party/COROS/FIT or manual evidence may be
passed to an AI explanation; Strava-derived activity evidence stays out.

## Phases and acceptance tests

1. **foundation — shared model and guardrails.** Define the versioned input and recommendation shapes, source
   policy, permissions and safety invariants. Synthetic tests cover missing data, injury symptoms, excessive load,
   interrupted training, recovery feedback, coach conflict and unsafe increases.
2. **guidance — read-only daily and weekly recommendations.** Connect planned/completed sessions, stimulus-v1 and
   recovery check-ins to the deterministic engine. Show evidence, uncertainty and missing fields through an existing
   Trainer surface and keep a decision history. Repeated familiar work is the default; progression is capped and
   requires adequate consistent evidence. This report's first slice implements the pure engine and synthetic tests;
   it does not read or save personal data and changes no page.
3. **coached — suggestions beside the coach's plan.** Suggest maintain/modify options without overwriting the coach.
   Athlete and coach can accept or decline, conflicts are explicit, and every outcome is audited.
4. **self_coached — multiweek drafts and adaptation.** Draft coherent blocks from familiar session templates, then
   review weekly and adapt only after athlete approval. Deterministic progression and recovery limits constrain any
   generated explanation.
5. **validation — pilot before broad use.** Run the synthetic matrix plus review with Curtis and Daniel; compare
   recommendations with actual decisions and corrections. Keep provisional scores labelled and do not broaden use
   until disagreement, missing-data and source-rights checks pass.

Studio #296 adds three general-product phases to the completed pilot: `rolling_load` provides a history-anchored
two-to-four-week summary with periodized, profile-specific key workouts; `readiness` provides deterministic feel,
structured pain and cross-training adjustments; and `independent_reviews` provides isolated, revocable coach
threads for a self-coached block. Restricted Strava evidence is never a planner input.

The follow-up connects the rolling card to permitted stored mileage, stimulus-v1, speed-model and injury history,
and exposes linked-coach request, private review, and revocation controls. The existing Trainer plan, coach consent,
source permissions, stimulus-v1 and capstone constraints remain authoritative.
