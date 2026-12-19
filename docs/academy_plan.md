# Deeter Academy: project-driven learning

Studio report #204 (Dec 13, 2026). This plan turns project learning needs and source-backed lessons into optional,
prerequisite-linked learning campaigns. The first campaign uses the Porsche project, but the system is not specific
to cars. It must measure Curtis's demonstrated understanding separately from work an agent completed, and it must
never make a purchase, vehicle change, firmware flash, or risky physical task a condition of learning.

This is the feasibility and approval step. It enables nothing and makes no visual change.

## Intake and feasibility

Academy is a new kind of thing with pages Curtis can use week to week, so it earns a small app in `apps/academy/`
rather than more routes in the older Assistant page. Its durable learning records stay in that app's `store.py`.
Assistant integration is through project IDs and a narrow connector/helper interface; Assistant does not import the
Academy app. A future app can propose material through the same interface by supplying a source reference, learning
goal and safety constraints.

The required foundations now exist:

- Academy accepts direct, source-backed quest proposals from any connected teaching agent. A different worker must
  independently review each quest before it becomes visible; the retired research-lane system is not a dependency.
- Assistant already has durable projects, actions and notes. Academy links to them instead of copying their task
  lists or creating parallel project actions.
- Dieter's normal app/store pattern can persist campaigns, prerequisites, attempts and evidence additively. No paid
  service, model training, external learning platform or new provider is needed.

The important limitation is epistemic, not technical: completing a project task does not prove learning. The pilot
therefore records agent progress and learner evidence as different facts, and mastery changes only from learner
evidence checked against a reviewed rubric.

## Proposed experience (approval required before phase 3)

Academy gets one home tile and three text-first views. It uses the existing shell and design system; no custom
visual language or animation is part of #204.

1. **Campaign page.** A compact header shows the project, chosen depth, and overall competence coverage. Below it is
   a prerequisite tree rendered as an accessible ordered list: Available, Locked, Ready for review, and Mastered.
   Each quest says why it matters to the real project and what unlocks next. A separate project-progress line may
   say an agent finished related work, without changing the mastery display.
2. **Quest page.** One short lesson followed by a practical challenge. Controls are `I know this — assess me`,
   `Give me a hint`, `Use a simulation`, and `Go deeper`. Optional quizzes are practice, not mandatory gates.
   Physical challenges always show a no-equipment simulation or desk alternative.
3. **Evidence review.** Shows the evidence Curtis submitted, the rubric checks, source links, misconceptions found,
   the mastery decision, and a suggested review date. Portfolio export is off by default; nothing is shared.

On narrow screens the prerequisite list remains a list, not a draggable canvas. The first version is text-first;
Studio #205 can add reward events and later mascot animation hooks without changing mastery.

## Proposed scoring

There are two deliberately separate measures:

- **Mastery (0–4 per skill):** 0 not assessed; 1 recognizes/explains with help; 2 explains independently; 3 applies
  correctly to a new or simulated case; 4 applies and diagnoses trade-offs with evidence. A quest's reviewed rubric
  names the observable evidence for each level. Prerequisites normally require level 2; safety-critical practical
  work requires level 3 in the related safety skill. Curtis can skip a lesson by passing its assessment.
- **XP (recognition only):** 5 for a checked explanation, 10 for an applied challenge, 15 for an independently
  reviewed practical outcome, and 5 for a successful spaced review. The same evidence earns XP once. Hints, failed
  attempts and simulations never lose XP. There are no streaks, time-spent points, leaderboards, purchases, speed
  bonuses, or rewards for risky physical actions. XP unlocks text acknowledgements, not prerequisites.

Campaign coverage is the number of required skill nodes at their target mastery, shown as `n of m`. It is not an
average that could hide one missing safety prerequisite. Quiz percentages are attempt details only and never the
mastery score.

## Data and boundaries

The Academy store creates its tables on first use and saves through `db._commit()`:

- campaigns: project reference, title, depth (`survey`, `working`, `deep`), status, reviewed source finding IDs;
- skills: stable key, goal, prerequisite keys, target mastery, safety flag and reviewed rubric version;
- quests: skill key, lesson, challenge, simulation alternative, source claims and reviewer disposition;
- attempts/evidence: learner or agent actor, evidence type, answer/artifact reference, rubric results, hints,
  misconceptions and assessor provenance;
- mastery events: old/new level, evidence ID, rubric version and reason; append-only so a decision is explainable;
- review suggestions and optional portfolio artifacts, private by default.

Lesson text and Porsche examples are records generated from reviewed findings, not personal content committed to
this public repository. The store keeps only references to Assistant projects; deleting or archiving a campaign does
not delete its project. An agent may propose a campaign or rubric, but cannot award learner mastery from its own
work. A second reviewer checks technical claims and every rubric used for mastery.

Connector tools are narrow and model-independent: propose a campaign from accepted findings, read a campaign,
record a learner attempt, and submit an independent assessment. Writes require an authenticated agent and retain
actor/provenance. No tool may purchase, contact anyone, modify a vehicle, flash firmware, publish a portfolio, or
turn a lesson into a project action automatically.

## Porsche pilot

The pilot builds one dependency chain from accepted Porsche findings:

1. feedback and safe measurement fundamentals;
2. roof-system symptom-to-signal reasoning using a simulation;
3. CAN trace reading and fault isolation on supplied/synthetic data;
4. bench-lab design, including current limiting and rollback criteria;
5. firmware/static-analysis concepts with no vehicle write path;
6. HIL experiment design and controlled calibration validation.

Every physical step has a synthetic trace, schematic or scenario alternative. A VIN, car access, tool purchase,
bench build or firmware flash is never required. Findings that concern a specific vehicle, current product,
procedure or safety limit must be re-reviewed before use; Academy does not infer instructions from a generic lesson.

## Acceptance checks

1. An accepted #203 finding can propose one deduplicated quest; an unreviewed or rejected finding cannot.
2. Prerequisites prevent premature practical work, while a successful prior-knowledge assessment can mark the
   corresponding skill mastered and skip its lesson.
3. Agent-completed project work is visible but never changes learner mastery or earns learner XP.
4. Mastery is traceable to learner evidence, a rubric version and an independent assessment; misconceptions and
   spaced-review suggestions persist.
5. Hints and depth choices adapt the next content without penalty. Each practical quest has a simulation path.
6. The Porsche pilot covers one end-to-end prerequisite chain and passes an independent technical and safety review.
7. Nothing makes a purchase, writes to a vehicle, shares an artifact externally, changes the autonomy experiment,
   or spends beyond existing agent allowances.

## Phases

1. **Plan and approval** (`plan`): this document, including the proposed pages and scoring. Curtis chooses the
   initial presentation before any visual work.
2. **Learning records** (`records`): add the Academy store and model-independent service layer for campaigns,
   skills, prerequisites, quests, evidence, mastery events, misconceptions and reviews. Synthetic tests cover
   provenance, deduplication, prior-knowledge skips, prerequisite gates and the learner/agent boundary.
3. **Text-first app** (`app`): add the tile and the three approved views, plus depth, hint, simulation and assessment
   flows. This phase uses only synthetic campaign data in tests and begins only after the visual proposal is approved.
4. **Teaching bridge** (`bridge`): allow agents to propose source-backed, versioned quests and rubrics directly;
   require a different worker's technical/safety review before activation. No duplicate project tasks and no
   automatic actions.
5. **Porsche pilot** (`pilot`): create the pilot from accepted project research, exercise prior-knowledge assessment,
   one simulated challenge and one evidence review, then verify persistence, provenance, caps and safety boundaries.
6. **Check live** (`live`): verify the campaign and learner/agent distinction on the live connector and pages, check
   recent errors, and record any optional reward/animation work under #205 rather than expanding this report.

## Decision before implementation

Approve either the proposed **prerequisite list plus 0–4 mastery and small XP acknowledgements**, or a text-only
pilot that omits XP entirely. Both keep the same evidence and safety rules. Any graph/canvas, leaderboard, streak,
competitive score or animation is outside this plan and would need a later visual decision.
