# Academy grading and question feedback (Studio #439)

Extend Academy. Today the evidence POST saves an attempt and redirects. Only
an independent assessment changes mastery. Keep that boundary and the
[Academy rules](academy_plan.md) for rubric review, safety and rewards.

## Decision before implementation

The proposal came through an agent. Ask the owner whether to enable the
proposed Academy experience. On submit, the configured AI provider receives
the question, grading material, answer and hint count. Calls can incur usage
charges under existing limits. The review will show the grade and comparison,
and both pages will offer contextual chat. Save feedback only on explicit
request. An alternative keeps the same pages and feedback but sends an answer
for grading only on Grade now. Do not change provider settings or limits.

## 1. Reviewed answers (rubrics)

Extend AcademyStore.clean_structured and STRUCTURED_HELP with optional
rubric.model_answer (nonblank, up to 1200 characters) and criteria (2-6
nonblank strings of up to 240 characters). Discard an invalid rubric as a
unit without losing other fields. Give each of the five Security chapters
a concise example and 3-4 observable checks grounded in its accepted lesson.
Obtain independent review of technical claims and criteria before use for
mastery. Record the reviewed version and evidence of review in Studio.

Prefer the accepted quest's rubric. For the existing Security campaign,
match skill IDs 7-11 and verify the accepted challenge against the bundled
content before using a missing rubric. Never attach a sample by ID alone.
For other legacy lessons use the reviewed goal, lesson, challenge, contrast
and hints without inventing a reference answer. Retain the quest version
used for new attempts so a later edit cannot silently change a review.
Use additive storage only. Test valid and malformed input, content round
trips, legacy matches, changed questions and independent review boundaries.

## 2. Grade and show the result (grading)

Save learner evidence first. For automatic grading call apps/academy/grader.py
before redirecting. Reuse it for owner-only POST
/academy/{campaign_id}/review/{evidence_id}/grade on pending attempts.
Never grade from a GET, chat or background sweep. Send only the necessary
lesson, simulation, rubric, answer and hint context to
core.ai.get_provider("academy_review").structured. Treat learner text as
data, give the grader no tools and keep chat history out of assessment.

Validate an integer 0-4 using the existing level definitions, a short reason,
one verdict per criterion, up to three misconceptions and an optional ISO
review date for mastered work. Reject invalid output. On missing credentials,
limits, provider errors or invalid results leave the saved attempt pending
with Grade now. Never convert a failure into a low score.

Call store.assess with academy-auto:<provider>:<model> from actual usage.
Make its pending check atomic so racing retries and manual review cannot
double-award XP or rewards. Keep prerequisite and safety checks authoritative.
Join the latest mastery event for this attempt in evidence_for. Show the
score out of four, target, reason, checks, misconceptions and review date.
Only assessed attempts can show a reference answer. Offer Continue to next
chapter when available, Revise & try again below target, and Back to campaign
always. Test with FakeProvider, including outages, retry, duplicate requests,
wrong owners, unlocks, safety thresholds and hidden answers.

## 3. Discuss a question and save feedback (chat)

Register Academy navigation, tools and notes with DIETER_CHAT in api.py.
Support both Academy path prefixes in routing and KEEP_CHAT_ON. Any app can
use data-open-ask and optional data-ask-prompt to open and focus the shared
sheet without sending a message or overwriting a draft. Put the question
button beside the challenge and the review button below the result.

Use page IDs to load the current user's accepted chapter or review. Expose
only safe Academy reads and academy_feedback_record in chat. Check all read
paths including campaign reads for premature answer disclosure. Never offer
proposal, review, assessment or campaign creation. academy_evidence_read
returns the owned attempt, accepted question and assessment context, with
the comparison only after grading. Validate campaign, skill and evidence
relationships on every read and write. Store requested feedback in
academy_feedback with owner, campaign, skill, optional evidence, category,
text, timestamp and ID. Scope academy_feedback_list by owner and campaign.
Test cross-user access, mismatched IDs, chat tool selection and feedback
round trips with no mastery changes.

Run Academy, rewards, pedagogy, Security content, design and public-file
checks, plus the full suite for the shared shell. Exercise signed-in preview
with synthetic attempts and verify chat across navigation. After deployment
check read-only behavior and recent errors. Never grade real pending work
as a test. A rollback leaves additive records intact.
