# Academy pedagogy guide (Studio #417)

Anyone (an AI agent or a person) writing or curating an Academy quest sorts the topic into these six slots, in
`structured` on `academy_quest_propose`. Every slot is optional, and Academy builds a sensible fallback from the
reviewed lesson when one is missing; it never invents facts, grades answers, or changes mastery or XP.

| Slot | Research | Field | Rule |
| --- | --- | --- | --- |
| Epitome zoom-out card | Reigeluth, Elaboration Theory | `epitome` {model, stakes, link} | One-sentence mental model, the real stakes, a link from the prior chapter |
| Pre-training glossary chips | Mayer, Pre-training and Signaling | `terms` | 3 to 5 plain-English definitions, shown before slide 1 (Academy shows at most 5) |
| Segmented concept slides | Mayer, Segmenting and Coherence | `slides` | One idea per card, 70 words or fewer, no fluff (longer slides are split at sentence ends) |
| Dual-coded visual block | Paivio, Dual Coding; Mayer, Spatial Contiguity | `visual` {kind, steps, caption} | A flow, timeline or before/after diagram of 2 to 6 short labels, drawn inline as SVG beside the explanation |
| Contrastive worked example | Sweller, Worked-Example Effect | `contrast` {breaks, stops} | Side by side: "What actually breaks" and "What stops it" |
| Low-stakes retrieval check and 3-tier hints | Roediger and Karpicke, Testing Effect | `check`, `hints` | Instant-feedback check before the evidence form; hints from gentlest to most direct |

## What Academy does for you

- No `visual`: Academy uses the reviewed scenario, a time trace such as `t=0 …; t=1 …`, or a short list.
  Otherwise it compares the two sides of a worked example or the simulation and the chapter goal.
- No `contrast`: with a `scenario`, "what breaks" is what was observed and what it cost, and "what stops it" is the chapter goal.
  Older lessons can also supply two consecutive lines labelled "What actually breaks:" and "What stops it:".
  Without either, Academy pairs the example with the goal without claiming a specific fix.
- A long list splits between items. A sentence or single item over 70 words splits between words. Fenced code stays intact.
- With no authored check or matching glossary term, learners recall the main idea and reveal the opening passage.
  Missing hints are filled from the goal, a prompt and reviewed lesson excerpts.
- No `epitome`: the chapter goal is the mental model and the scenario's cost is the stakes; the page also says what the chapter builds on.
- All diagram labels are escaped; there are no scripts, images or external files.

## What does not change

Independent review before learners see a quest, evidence review, mastery levels and XP are untouched (tests in
`tests/test_studio_204_academy.py` and `tests/test_studio_205_academy_rewards.py`).
