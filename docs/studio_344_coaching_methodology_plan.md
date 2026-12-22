# Trainer coaching methodology and progression specification (Studio #344)

## Decision and scope

Trainer should use a **constrained, evidence-visible coaching model**, not choose one famous coach's system. The
stable core is: mostly easy running; a small number of purposeful harder sessions; gradual movement from general to
event-specific work; recovery and athlete response as inputs; and explicit human review when evidence is missing,
symptoms appear, or a coach's instructions conflict. Event, athlete profile, training age, available time and recent
response select among compatible methods.

This document is the review gate before Studio #345 changes production planning. It inventories the work already
delivered by #251, #296 and pull requests #705/#707, checks the sources behind it, identifies unsupported defaults,
and specifies the smallest reusable rules and tests. It contains no private training data and makes no production
change. Examples use invented athletes.

### Evidence labels used here

- **Empirical:** peer-reviewed experimental, observational, review or consensus evidence; the source and limitation
  are named.
- **Coach practice:** a published coaching system or observed elite practice. It can supply useful templates and
  hypotheses, but success does not prove causation or transfer to another athlete.
- **Inference:** a conservative product rule that combines evidence and practice. It must be tested and remain
  inspectable.
- **Provisional metric:** Dieter's own operational estimate. It may summarize a signal, but is not a validated
  physiological construct or injury predictor.

## Existing Trainer inventory

| Existing behavior | Location | Current status | Keep, revise or remove |
| --- | --- | --- | --- |
| Versioned `maintain`, `progress`, `modify`, `review` recommendation; no automatic plan edit | `apps/trainer/guidance.py` (#251) | Inference with strong safety value | Keep the decision contract and explicit acceptance. |
| Symptoms, poor recovery, interrupted training and coach conflict take precedence | `guidance.py` | Evidence-aligned inference | Keep precedence; replace text matching with structured inputs when available. No diagnosis. |
| Progress after 3 consistent weeks, good recovery and 90% completion; change no more than 5% | `guidance.py` | Provisional product rule | Keep as a conservative default, not an evidence claim. Make the 5% a configurable cap and do not equate miles with total load. |
| Two-to-four-week rolling block; `rebuild_base`, `sub_threshold`, `race_specific`, `taper` | `apps/trainer/multiweek.py` (#296/#705) | Coach-practice skeleton | Keep phase semantics; derive transitions from event and completed prerequisites, not only weeks-to-race. |
| First week uses permitted 4-/12-week history; later mileage rises at most 5%, 10% over baseline | `multiweek.py` | Provisional metric/rule | Keep conservative bounds until replaced, but label them. Do not claim the 10% rule prevents injury. |
| Broken threshold is offered to every profile; profile adds alactic speed, aerobic strength or strides | `multiweek.py` | Incomplete coach template | Replace the universal workout with stimulus slots selected by event/profile/phase and familiar session history. |
| Fixed taper in race week reduces target mileage by 30% | `multiweek.py` | Directionally evidence-aligned but underspecified | Expand to an event- and athlete-specific 7–21 day taper; preserve some intensity/frequency while reducing volume. |
| `fresh`, `tired`, `improving_niggle`, `pain_flare`; pain ≥4 removes fast load | `multiweek.py` | Safety-oriented provisional rule | Keep the fail-safe effect; label the numeric cutoff as policy, not a diagnostic threshold. Escalate worsening/function-limiting symptoms regardless of score. |
| Threshold minutes, speed points and near-sprint metres | `stimulus.py`, `speed.py`, `multiweek.py` | Provisional Dieter metrics | Keep dimensions separate, versioned and visible. Never combine them into a validated readiness or injury score. |
| COROS/FIT/manual/stimulus inputs; restricted Strava evidence excluded from AI planning | `source_policy.py`, #705/#707 | Product/data-rights invariant | Keep fail-closed row-level filtering. Source permission is separate from evidence quality. |
| Self-coached draft review is isolated and revocable; coach review does not mutate a plan | #705/#707 | Product invariant | Keep. Record instructions, conflicts, acceptance and later outcome as separate events. |

The implemented planner is therefore a sound guarded scaffold, not yet a validated coaching methodology. In
particular, its 5%, 10%, 90%, three-week and pain-4 constants are policies chosen for caution. They must appear in
an explanation as "Trainer's current guardrail," never "research shows."

## Source registry

The registry is deliberately small. It prefers syntheses and primary descriptions that establish a rule or its
uncertainty; it does not collect workout folklore.

| ID | Source and type | Claim supported here | Important limitation |
| --- | --- | --- | --- |
| E1 | Kenneally, Casado & Santos-Concejero (2018), [systematic review](https://pubmed.ncbi.nlm.nih.gov/29182410/), DOI 10.1123/ijspp.2017-0327 | Pyramidal and polarized distributions have better support than threshold-heavy distributions in middle/long-distance running; race-pace zoning can reconcile periodization descriptions. | Only 16 included studies, varied designs; it does not prescribe an individual percentage or session. |
| E2 | Casado et al. (2022), [systematic review](https://pubmed.ncbi.nlm.nih.gov/35418513/), DOI 10.1123/ijspp.2021-0435 | Highly trained/elite distance runners usually accumulate the largest volume below LT1, with less between thresholds and least above LT2. | Elite descriptive practice is not a causal prescription for recreational or masters runners. |
| E3 | Bosquet et al. (2007), [meta-analysis](https://pubmed.ncbi.nlm.nih.gov/17762369/), DOI 10.1249/mss.0b013e31806010e0 | A roughly two-week taper with a substantial progressive volume reduction while intensity/frequency are retained performed well on average. | Mixed endurance sports and athletes; the mean result is not a universal duration or exact reduction. |
| E4 | Damsted et al. (2018), [systematic review](https://pmc.ncbi.nlm.nih.gov/articles/PMC6253751/), DOI 10.26603/ijspt20181014 | Evidence does not validate a universal weekly 10% progression rule; sudden changes may matter, but studies are sparse and heterogeneous. | Few eligible studies and inconsistent load/injury definitions. |
| E5 | Fredette et al. (2022), [systematic review](https://pmc.ncbi.nlm.nih.gov/articles/PMC9528699/), DOI 10.1177/19417381211032534 | Associations between running injuries and distance, duration, frequency, intensity or their changes are conflicting; no universal progression can be issued. | Observational heterogeneity prevents a precise safe-load algorithm. |
| E6 | Soligard et al. (2016), [IOC consensus, part 2](https://stillmed.olympics.com/media/Documents/Athletes/Medical-Scientific/Consensus-Statements/2016_How-much-is-too-much-load-sport-risk-illness-part-2.pdf), DOI 10.1136/bjsports-2016-096572 | Monitor external work, internal response, symptoms and non-sport stress; subjective well-being can be sensitive, and no single marker consistently predicts illness/overtraining. | Consensus combines evidence and expert interpretation; it does not validate a Dieter readiness score. |
| E7 | Gabbett et al. (2017), [athlete-monitoring cycle](https://bjsm.bmj.com/content/51/20/1451), DOI 10.1136/bjsports-2016-097298 | Interpret performed work, response, tolerance and readiness as a cycle rather than one number. | Practical framework, not a trial of a particular decision threshold. |
| E8 | Tanaka, Tarumi & Rittweger (2020), [masters-athlete review](https://journals.physiology.org/doi/full/10.1002/j.2040-4603.2020.tb00104.x), DOI 10.1002/cphy.c180052 | Masters athletes retain substantial function, while aerobic capacity, muscle mass and neuromuscular power generally decline with age; continued training moderates but does not remove aging effects. | Healthy, selected athletes create survivorship bias; age alone does not determine an individual's recovery. |
| E9 | Sandford et al. (2021), [middle-distance review](https://pmc.ncbi.nlm.nih.gov/articles/PMC7739647/), DOI 10.3389/fspor.2020.614172 | Middle-distance athletes lie on a speed–endurance continuum; aerobic markers alone miss meaningful profile differences. | Primarily elite middle-distance evidence; profiling cutoffs are not yet universal prescriptions. |
| E10 | Sandford et al. (2019), [review](https://pubmed.ncbi.nlm.nih.gov/30374943/), DOI 10.1007/s40279-018-1010-5 | Maximal sprint speed and anaerobic speed reserve can describe speed capacity relative to aerobic speed and 800 m demand. | Useful construct, but limited intervention evidence and no basis for automatic workout dosing. |
| E11 | Casado, Bakken & Tjelta (2023), [practice review](https://pubmed.ncbi.nlm.nih.gov/36900796/), DOI 10.3390/ijerph20043782 | Lactate-guided threshold intervals inside high-volume low-intensity training describe a successful contemporary elite model. | Largely descriptive/mechanistic; direct experimental evidence for double-threshold organization is limited. |
| E12 | Solli et al. (2025), [world-class coach interviews](https://pmc.ncbi.nlm.nih.gov/articles/PMC12031707/) | Successful Norwegian coaches report high low-intensity volume, two–three hard days, load variation and sometimes double-threshold days. | Coach practice and selected winners, across sports; not proof that double threshold transfers or causes success. |
| E13 | World Athletics, *Run! Jump! Throw!* (official coach-education guide), [middle/long-distance chapter](https://indianathletics.in/wp-content/uploads/2021/02/IAAF-Run-Jump-Throw.pdf) | General endurance uses continuous/extensive work; event-specific endurance increasingly manipulates pace, repetition volume and recovery. | Education/practice source, not comparative evidence; example sessions require individual scaling. |

### Coaching traditions: useful ideas, not interchangeable proof

| Tradition | Reusable principle (coach practice) | Product treatment |
| --- | --- | --- |
| Lydiard | Large aerobic foundation, hills/strength, then anaerobic and race-specific sharpening | Represent as one valid sequencing template. Do not require a long pure-base phase or copy schedules. |
| Daniels | Current-performance-based intensity zones, purpose assigned to each session, limited quality volume | Use measured/current anchors and session intent; never turn a VDOT estimate into certainty or mix editions' formulas. |
| Pfitzinger | Marathon-specific endurance, medium/long runs, threshold work, recovery and taper | Offer only for long-distance profiles with adequate history; not a middle-distance default. |
| Coe/Martin | Multi-pace development and year-round contact with speed for middle distance | Preserve small, low-fatigue speed exposure; progress toward race-specific density only after prerequisites. |
| Canova | Move from general to special to race-specific endurance; extend the duration/density achievable near race demand | Model specificity as a continuum, but scale to the athlete and do not import elite marathon volume. |
| Magness | Integrate physiology, mechanics and individual response; avoid rigid single-model labels | Use as design philosophy: explain the why, observe response, and revise. Not an empirical dosing source. |
| Norwegian threshold practitioners | High easy volume plus tightly controlled threshold accumulation, sometimes doubled on a hard day | Advanced optional template only with reliable intensity control, history and recovery; never infer "controlled" from planned pace alone. |

Bibliographic anchors for the practice inventory are Lydiard & Gilmour, *Running to the Top*; Daniels, *Daniels'
Running Formula*; Pfitzinger & Douglas, *Advanced Marathoning*; Martin & Coe, *Better Training for Distance Runners*;
Magness, *The Science of Running*; and published descriptions E11–E13. These books establish what their authors
teach, not that one system is superior. No book text or proprietary schedule is reproduced.

## Progression model

Trainer should plan at four nested levels. Each level constrains the next, while the weekly review can move work
backward as well as forward.

1. **Season:** goal event(s), available weeks, athlete profile, training age, constraints and review authority.
2. **Block (normally 2–6 weeks):** one primary adaptation, maintained secondary qualities, entry/exit evidence and
   an event-specific destination. Calendar time is a maximum, not proof of readiness.
3. **Week:** mostly low-intensity volume, zero to a small number of purposeful key sessions, separation/recovery,
   and a familiar fallback. The distribution is evaluated over a rolling period, not forced into every week.
4. **Session:** intent, intensity anchor, volume/density, recovery, surface/modality, stop rule and acceptable
   substitution. Completion means the intended stimulus was tolerated, not merely that distance was logged.

### Event and profile matrix

| Profile | Aerobic emphasis | Speed emphasis | Race-specific destination |
| --- | --- | --- | --- |
| 800 m / speed-adapted mile | Maintain enough easy volume for repeatability; threshold is supporting work | Frequent low-dose acceleration/max-speed skill with full recovery; later speed endurance | Repeated fractions at/around race demand with controlled density; not a full race simulation every week |
| Endurance-adapted mile / 5K | High low-intensity share; threshold and aerobic power developed progressively | Strides/hills maintain mechanics and speed reserve | Longer repetitions or accumulated work at race rhythm, with recovery shortened or reps lengthened gradually |
| 10K / half marathon | High aerobic volume and durable threshold/specific endurance | Small neuromuscular maintenance dose | Increasing continuous or broken time near event demand while overall hard-load concentration stays bounded |
| Marathon | Aerobic durability, long-run tolerance, fueling and recovery dominate | Strides/hills primarily maintain economy/coordination | Long-run segments and sustained work near marathon demand, followed by an individualized taper |

For middle distance, Trainer records both aerobic speed and maximal sprint speed when reliable measurements exist.
It may describe a speed- or endurance-adapted profile (E9–E10), but it must show the underlying measures, confidence
and date. Profile changes selection and starting dose; it does not label talent or predict a result.

### From submaximal speed to repeated race-specific work

Progress only one main lever at a time and require the previous version to be familiar and well tolerated:

1. relaxed strides or short hills with complete recovery (skill/neuromuscular exposure);
2. more repetitions at the same relaxed quality, still with complete recovery;
3. controlled repetitions below race demand with stable mechanics;
4. longer reps **or** shorter recovery **or** slightly faster pace, not all three together;
5. accumulated race-specific work in fractions, bounded by event/profile history;
6. race or time trial only when it serves the season, not as a routine progression test.

This sequence is a product inference from specificity, multi-pace practice and speed-reserve literature, not a
validated universal ladder. A step can be repeated, reduced or skipped when the athlete's history supports that.

## Testable decision rules for #345

Rules are ordered: a higher row wins over optimization below it.

| Priority | Inputs | Deterministic decision | Explanation/evidence |
| --- | --- | --- | --- |
| 1. Safety | New/worsening or function-limiting symptom; clinician restriction; pain during altered gait | `review`; remove intensity/impact implicated; present rest or symptom-free alternative; never diagnose | Product safety policy; symptom/function state is stronger than a numeric pain score. |
| 2. Coach authority | Active coach instruction conflicts with draft | `review`; preserve coach plan and show conflict; only named athlete/coach acceptance creates a new decision | Existing #251/#296 invariant. |
| 3. Missing/uncertain | No permitted recent history, missing recovery, stale anchors, or contradictory measures | `maintain` with low confidence; use familiar work; request the smallest missing input | E6–E7; no single proxy fills another missing domain. |
| 4. Poor tolerance | Key session abandoned for non-logistical reason, recovery poor/worsening, or repeated under-completion | `modify`; reduce the implicated intensity/volume/density or substitute; do not "make up" missed work | E6–E7 plus conservative inference. |
| 5. External interruption | Missed work from schedule/weather with good recovery and no symptoms | `maintain` or reschedule only if recovery spacing remains; do not lower fitness or raise load to catch up | Distinguishes completion from tolerance. |
| 6. Stable response | At least 2–3 comparable exposures completed as intended, recovery stable, no adverse symptom trend | Allow one-lever progression within the current guardrail; still require acceptance | Conservative inference; exposure count is configurable and provisional. |
| 7. Event transition | Block exit evidence met and race proximity warrants greater specificity | Change the primary stimulus while retaining small doses of other qualities | E1–E3, E13 and coach practice. |
| 8. Taper | Key race in 7–21 days, adequate specific work completed | Reduce volume progressively; retain some familiar intensity and usually frequency; adapt to event/history | E3; exact duration/reduction is individualized. |

Additional invariants:

- Never infer readiness from completion percentage alone. Include recovery, symptoms, session intent and why work
  was missed.
- Never add missed hard work to the next week automatically.
- Never increase total volume and hard-session volume/density simultaneously by default.
- Treat a 5% or 10% bound as a configurable conservative policy, not an injury-prevention fact (E4–E5).
- Treat threshold as an individually anchored intensity domain, not a universal pace or lactate value (E11).
- Double-threshold is never a default. It requires advanced history, two well-controlled familiar sessions,
  reliable internal-load feedback and explicit coach/athlete selection; otherwise offer a single threshold session.
- Masters status changes priors, not dignity or ambition: preserve intensity/strength exposure when tolerated, but
  begin with more recovery flexibility and use observed recovery to set spacing (E8). Age alone cannot trigger a
  fixed reduction.
- AI may phrase, ask and explain. The versioned rule engine selects/limits options; AI cannot invent a progression,
  override a gate or use restricted evidence.

### Uncertainty and disagreement

Every recommendation returns: rule version, evidence used and its provenance/date, missing fields, confidence,
winning rule, alternatives, coach conflict, and whether a constant is empirical, practice-derived or provisional.
When methods conflict, Trainer should say what changes (for example, threshold density versus polarized emphasis),
which athlete/event assumptions favor each, and choose the lower-novelty option until a human selects otherwise.
It must not average incompatible workouts into a hybrid.

## Synthetic examples

### A: 5K runner building specificity

Invented athlete A has eight consistent weeks, mostly easy running, one controlled threshold session and relaxed
strides. Recovery is stable; no symptoms are reported. Six weeks before a 5K, Trainer changes one lever: a familiar
set of controlled repetitions becomes slightly longer while pace and recovery stay unchanged. After two comparable
successful exposures, it introduces a small amount of 5K-rhythm work with generous recovery. If the first exposure
is completed but reported much harder than intended, the next week repeats or reduces it; completion alone does not
progress it.

### B: speed-adapted 800 m runner

Invented athlete B has high maximal sprint speed relative to aerobic speed. Trainer maintains short, full-recovery
speed exposures while prioritizing aerobic/threshold development, then progresses from short relaxed race-rhythm
fractions toward greater accumulated specific work by lengthening reps **or** reducing recovery. A low-dose speed
session stays present; the plan does not simply add more sprinting because the profile says "speed-adapted."

### C: masters half-marathon runner after interruption

Invented athlete C, age 61, misses ten days with a respiratory illness. Age does not create an automatic pace cut.
The illness gate does: Trainer resumes familiar easy work, asks for symptoms and perceived recovery, and withholds
threshold progression. Stable responses across several sessions permit a return to the prior threshold dose. Extra
recovery days are available, but observed response determines whether they remain. Missed mileage is not repaid.

### D: coach conflict and missing data

Invented athlete D's stored block proposes threshold work, while the coach has substituted an easy day after a poor
recovery note. Trainer preserves the coach plan, displays the conflict and offers review. If the only completed-work
source is restricted from AI use, the explanation says evidence is missing; it does not silently use the row or
claim the athlete failed the week.

## Minimal implementation roadmap (Studio #345)

1. **Provenance contract:** extend the reusable guidance result with `rule_id`, `rule_version`, evidence class,
   source/date, missing inputs and provisional-constant labels. Keep source-rights filtering upstream and fail closed.
2. **Progression engine:** add pure functions for gate precedence, one-lever progression, event/profile stimulus
   slots and block entry/exit evidence. Replace universal broken-threshold output and calendar-only transitions.
3. **Adaptive weekly review:** collect structured reason-for-missed-work, intended-versus-perceived effort,
   recovery/symptom trend and coach instruction. Completion remains one input. Produce maintain/modify/progress/review
   without mutating the plan.
4. **Conversation adapter:** let AI ask only for missing inputs and explain deterministic alternatives in casual
   language. It receives only allowed, minimized evidence and cannot write a different decision.
5. **Review and audit:** preserve private coach threads; record recommendation, explanation, acceptance/correction
   and later outcome. Use corrections to evaluate rules, not to train on private data.

### Required synthetic tests

- Each higher-priority gate defeats a nominal progression case.
- Logistical non-completion differs from poor tolerance; neither causes catch-up loading.
- Exactly one progression lever changes; unknown/missing input holds familiar work.
- 800/mile, 5K, half-marathon and marathon choose different stimulus slots and specificity destinations.
- Speed- and endurance-adapted profiles select different emphases without changing safety gates.
- Masters age alone changes no dose; observed recovery can add spacing or regression.
- Taper lowers volume while retaining a familiar intensity signal; bounds vary by event/history.
- Fixed 5%/10%/90% constants are returned as provisional policy, never empirical evidence.
- Double-threshold is unavailable without advanced-history, control and explicit-selection prerequisites.
- Conflicting coach instruction returns review and cannot mutate either plan.
- Restricted and unknown sources are excluded row by row; missing data lowers confidence.
- AI explanation cannot alter the serialized rule decision and cites only evidence the rule result supplies.

## Acceptance and non-goals

The implementation is ready for a pilot when every decision can be reproduced from versioned inputs, every claim
shown to the athlete maps to this registry or is labelled practice/inference/provisional, and synthetic matrices
cover the rules above. Coach review evaluates whether the options are sensible; it does not silently bless every
constant as science.

This report does **not** prescribe a personal plan, validate Dieter's current metrics, diagnose injury, copy a
published schedule, choose one coaching brand, expose restricted Strava data, add infrastructure, or change a page.
Any visual design choice remains a separate decision. Production work belongs to #345 after Curtis reviews this
specification.

## Structured phases

1. `inventory` — inventory #251/#296 and PRs #705/#707.
2. `evidence` — independently check the minimal evidence registry and its limitations.
3. `specification` — define progression, decision rules, examples, roadmap and tests.
4. `review` — Curtis reviews the research/specification before #345 implements it.
