# Academy redesign (Studio #412)

Extend Academy in place. Keep the learning and assessment rules in
[the Academy plan](academy_plan.md). A chapter presents one skill and its latest
accepted quest. There is no second curriculum or separate progress score.

## 1. Links and existing records (foundation)

- Serve /academy, /academy/{campaign_id}, /academy/{campaign_id}/chapter/{skill_id}
  and /academy/{campaign_id}/review/{evidence_id}. Update manifest, connector,
  breadcrumbs, forms and redirects together. Keep old /apps/academy links,
  including quest, hint and simulation queries. Register old and new depth and
  evidence POST paths on the same handlers so each submission is written once.
- Check signed-in ownership, campaign membership, prerequisites and an accepted
  quest on chapter reads and evidence writes. The current evidence handler takes
  a skill ID without checking its campaign. Keep review scoped to the same owner
  and campaign. Reject mismatched IDs before writing anything.
- In AcademyStore on first use after restore, inspect SQLite table_info and add
  missing columns individually with defaults. Campaigns gain track, summary and
  storyline_json, skills gain chapter_order and story_beat, quests gain
  structured_json. Use empty text, empty JSON objects and zero order for old rows.
  Save through db._commit(). Never rewrite old lessons or assessments.
- Allow optional presentation fields through existing Academy creation and
  proposal paths. Validate types and lengths. Keep new teaching content on the
  proposed quest version until its independent review succeeds. Ignore malformed
  optional sections on read and fall back to accepted text.

Test a populated old database twice, both link families and POSTs, locked and
unreviewed skills, foreign users and mismatched campaign IDs. Verify unchanged
evidence, XP, rewards and reviewer identities.

## 2. Catalog and mission map (catalog)

Put Continue Learning above track filters and grouped cards. Use the saved
track first, then a deterministic topic match from titles and goals, with Other
for unknowns. Include AI Security & Safety, Machine Learning & Neuroscience
and Systems & Hardware. All shows every group. Each card shows the track,
chapter count, mastered count and progress bar, summed skill XP and approximate
reading minutes from accepted word counts. Show an empty state at zero chapters.

The mission brief uses the summary and storyline, falling back to the campaign
title and ordered goals. Number chapters in prerequisite order with chapter
order and ID as tie breakers. Connect each to the actual prerequisite goal or
show it as a separate starting point. Explain unmet prerequisites and pending
review. Never unlock a cycle or missing prerequisite by changing display order.
Show the saved survey, working or deep selection after a reload.

Start or Resume opens an available accepted chapter below its mastery target.
Use existing evidence recency to prioritize active campaigns, then stable ID
order. Show review links for pending submissions and a completed state when
all targets are met. Skip unavailable destinations. Test branching prerequisites,
empty and completed maps, depth persistence, filtering and resume selection.

### Decision for Continue Learning

Should reopening a chapter return to its first slide or the last slide read?
Recommend starting at the chapter boundary using existing records. Lessons are
short and this adds no reading history. Exact cross-device resume would save
one latest chapter, quest version and slide position per learner and campaign.
If chosen, validate access on every save and reset stale positions when the
accepted quest changes. Neither option saves practice answers or awards XP.

## 3. Lesson player and evidence (player)

In apps/academy/presentation.py build a plain-data view from the accepted
quest. Support terms, slides, scenarios, code, checks with answer explanations
and ordered hints. For legacy text, preserve paragraph order, group sentences
around one idea and keep lists and fenced commands intact. Show matched terms
before the first slide using a reviewed plain-language glossary plus quest
definitions. Match whole terms and prefer the specific definition.

Use explicit examples or the existing simulation for What Can Actually Happen.
For example, a reviewed trace can show the input, the observed result and the
consequence, then ask which observation explains the result. When no authored
check exists, ask the learner to match a term to its definition or predict
an outcome and reveal the relevant accepted passage for comparison. Do not
invent a correct answer or a safety instruction. Build progressive hints from
the skill goal and relevant lesson excerpts. Keep sources visible.

Render escaped HTML with shared components. Enhance with local academy.js
and shared dieter.css tokens. Another app can attach the same slide controls
to an ordered list using data attributes. Keep all sections readable without
JavaScript. Provide Previous, Next, slide count, progress, scoped arrow keys,
copy for code, a collapsible mobile outline, a simulation toggle and announced
practice feedback. Preserve typed evidence across interactions. Respect focus
in form fields, visible focus rings, reduced motion, both themes and a 65ch
reading width. Load no third-party scripts.

Show the submitted answer, pending or assessed status, rubric results,
misconceptions and suggested review date when present. Preserve hint count
and evidence type. Only the independent assessment path can change mastery,
XP or rewards. A quick check never submits evidence.

## Release checks

Use synthetic fixtures for short, long, code-heavy and incomplete lessons,
unsafe markup, malformed JSON and pending and assessed evidence. Run the new
Academy tests, test_studio_204_academy.py, test_studio_205_academy_rewards.py
and test_design_rules.py. Exercise keyboard navigation, copying, practice,
hints and simulation at phone and desktop widths in both themes. Check campaigns
1, 2 and 3 in a signed-in preview without submitting live evidence. Verify old
bookmarks and new links after deployment and check recent Studio errors. Record
any unavailable signed-in checks. Rolling back the views leaves additive fields
unused and all original records readable.
